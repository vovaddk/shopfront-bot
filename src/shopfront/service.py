"""Puts the parts together and keeps the background work going."""

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, MenuButtonWebApp, WebAppInfo
from fastapi import FastAPI

from shopfront import db, notices, reminders
from shopfront.api import build
from shopfront.catalog import Catalog
from shopfront.config import Settings
from shopfront.db import Pool
from shopfront.inbox import KINDS, Inbox
from shopfront.logs import where
from shopfront.orders import Orders
from shopfront.outbox import Outbox
from shopfront.shop import HttpShop, NoAnswer, Refused, Shop
from shopfront.telegram import TelegramInvoices
from shopfront.texts import staff_text

log = logging.getLogger(__name__)

COMMANDS = {
    "uk": {
        "start": "Відкрити магазин",
        "orders": "Мої замовлення",
        "terms": "Умови",
        "privacy": "Які дані ми зберігаємо",
        "forget": "Видалити мої дані",
        "help": "Допомога",
    },
    "en": {
        "start": "Open the shop",
        "orders": "My orders",
        "terms": "Terms",
        "privacy": "What we store",
        "forget": "Delete my data",
        "help": "Help",
    },
}


def app_dir() -> Path:
    return Path(os.environ.get("SHOPFRONT_APP_DIR", "miniapp/dist"))


@dataclass(slots=True)
class Service:
    settings: Settings
    pool: Pool
    bot: Bot
    shop: Shop
    orders: Orders
    inbox: Inbox
    outbox: Outbox
    catalog: Catalog

    @property
    def app(self) -> FastAPI:
        return build(self.pool, self.orders, self.inbox, self.settings, app_dir())

    async def set_up_telegram(self) -> None:
        for language, commands in COMMANDS.items():
            listed = [BotCommand(command=k, description=v) for k, v in commands.items()]
            await self.bot.set_my_commands(
                listed, language_code=language if language == "uk" else None
            )
        await self.bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Shop", web_app=WebAppInfo(url=self.settings.app_url))
        )
        if self.settings.telegram_mode == "webhook":
            await self.bot.set_webhook(
                f"{self.settings.public_url}/hooks/telegram",
                secret_token=self.settings.telegram_secret.get_secret_value(),
                allowed_updates=KINDS,
            )
        else:
            await self.bot.delete_webhook()

    async def scan(self) -> bool:
        """True: somebody else was writing the catalogue, so try again soon."""
        total = await self.catalog.scan()
        if total is None:
            return True
        log.info("the catalogue has %s products", total)
        await self._watch_webhooks()
        return False

    async def _watch_webhooks(self) -> None:
        """WooCommerce switches a webhook off after repeated failures, without telling anybody."""
        async with self.pool.acquire() as conn, conn.transaction():
            shop = await conn.fetchval("select value from settings where key = 'shop'")
            before = await conn.fetchval("select value from settings where key = 'webhooks_ok'")
            now = bool(shop and shop["webhooks_ok"])
            await conn.execute(
                "insert into settings values ('webhooks_ok', $1)"
                " on conflict (key) do update set value = excluded.value",
                now,
            )
            if before is True and not now:
                number = await conn.fetchval("select max(id) from outbox")
                await notices.queue(
                    conn,
                    f"webhooks_off:{number}",
                    staff_text(self.settings.staff_language, "webhooks_off"),
                    user_id=None,
                    repeat_if_unsure=True,
                )

    async def advance_orders(self) -> bool:
        due = await self.orders.due()
        for order_id in due:
            await self.orders.advance(order_id)
        return bool(due)

    async def watch_stuck(self) -> None:
        async with self.pool.acquire() as conn, conn.transaction():
            await notices.staff_stuck(conn)

    async def clean_up(self) -> None:
        async with self.pool.acquire() as conn:
            for statement in (
                "delete from sessions where expires_at < now()",
                "delete from quotes where expires_at < now()",
                "delete from staff_invites where expires_at < now()",
                "delete from inbox where done_at < now() - interval '7 days'",
                'update outbox set payload = \'{"text": "", "buttons": []}\''
                " where created_at < now() - interval '30 days' and payload ->> 'text' <> ''"
                " and state not in ('waiting', 'sending')",
                # The last words to somebody who asked to be forgotten.
                "delete from outbox o where audience = 'user' and created_at < now() - interval"
                " '1 day' and state not in ('waiting', 'sending')"
                " and not exists (select 1 from buyers where id = o.user_id)",
            ):
                await conn.execute(statement)

    async def poll(self) -> None:
        """Ask Telegram for updates. For a computer without a public address."""
        offset = None
        while True:
            try:
                updates = await self.bot.get_updates(
                    offset=offset, timeout=25, allowed_updates=KINDS, request_timeout=35
                )
            except TelegramAPIError as error:
                log.warning("getUpdates: %s", type(error).__name__)
                await asyncio.sleep(3)
                continue
            for update in updates:
                await self.inbox.accept(update.model_dump(mode="json", exclude_unset=True))
                offset = update.update_id + 1

    async def run(self) -> None:
        """All background work, until cancelled."""
        settings = self.settings
        async with self.pool.acquire() as conn:
            await conn.execute(
                "insert into settings values ('staff_language', $1)"
                " on conflict (key) do update set value = excluded.value",
                settings.staff_language,
            )
        async with asyncio.TaskGroup() as group:
            group.create_task(_forever("telegram set-up", self.set_up_telegram, once=True))
            group.create_task(_forever("messages", self.outbox.run_once, idle=0.3, busy=0.04))
            group.create_task(_forever("updates", self.inbox.run_once, idle=1))
            group.create_task(_forever("orders", self.advance_orders, idle=1))
            group.create_task(_forever("order hints", self.catalog.refresh_order, idle=1))
            group.create_task(_forever("product hints", self.catalog.refresh_product, idle=1))
            group.create_task(
                _forever("catalogue", self.scan, idle=settings.scan_minutes * 60, busy=2)
            )
            group.create_task(_forever("reminders", self._remind, idle=600))
            group.create_task(_forever("stuck orders", self.watch_stuck, idle=60))
            group.create_task(_forever("cleaning", self.clean_up, idle=3600))
            if settings.telegram_mode == "polling":
                group.create_task(_forever("polling", self.poll, idle=1))

    async def _remind(self) -> bool:
        return bool(await reminders.remind(self.pool, self.settings))


async def _forever(
    name: str,
    work: Callable[[], Awaitable[bool | None]],
    *,
    idle: float = 1,
    busy: float = 0,
    once: bool = False,
) -> None:
    failures = 0
    while True:
        try:
            more = await work()
            failures = 0
        except (NoAnswer, Refused, TelegramAPIError, OSError) as error:
            failures += 1
            log.warning("%s: %s: %s", name, type(error).__name__, error)
            more = False
        except Exception as error:
            failures += 1
            log.error("%s: %s", name, where(error))
            more = False
        if failures:
            await asyncio.sleep(min(60, 2**failures))
        elif once:
            return
        else:
            await asyncio.sleep(busy if more else idle)


def make_bot(settings: Settings) -> Bot:
    session = AiohttpSession(api=TelegramAPIServer.from_base(settings.telegram_api))
    return Bot(settings.bot_token.get_secret_value(), session=session)


@contextlib.asynccontextmanager
async def assemble(settings: Settings) -> AsyncIterator[Service]:
    pool = await db.connect(settings.database_url.get_secret_value())
    bot = make_bot(settings)
    http_shop = HttpShop(
        settings.shop_url,
        settings.shop_key.get_secret_value(),
        settings.shop_secret.get_secret_value(),
    )
    try:
        await db.migrate(pool)
        async with http_shop as shop:
            orders = Orders(pool, shop, TelegramInvoices(bot, settings), settings)
            yield Service(
                settings=settings,
                pool=pool,
                bot=bot,
                shop=shop,
                orders=orders,
                inbox=Inbox(pool, bot, orders, settings),
                outbox=Outbox(pool, bot, settings),
                catalog=Catalog(pool, shop, orders),
            )
    finally:
        await bot.session.close()
        await pool.close()
