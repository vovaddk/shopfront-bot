"""Updates from Telegram are stored first and handled second.

Telegram gets its 200 as soon as the update is safe in the database, so a slow shop or a crash
cannot lose it. Telegram repeats updates; the primary key drops the copies.
"""

import asyncio
import logging
from typing import Any
from weakref import WeakValueDictionary

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import Update

from shopfront.config import Settings
from shopfront.db import Pool
from shopfront.logs import where
from shopfront.orders import Orders
from shopfront.telegram import dispatcher

log = logging.getLogger(__name__)

LEASE_SECONDS = 60
MAX_ATTEMPTS = 6
KINDS = ["message", "callback_query", "pre_checkout_query", "my_chat_member"]


class Inbox:
    def __init__(self, pool: Pool, bot: Bot, orders: Orders, settings: Settings) -> None:
        self._pool = pool
        self._bot = bot
        self._running: set[asyncio.Task[None]] = set()
        self._turns: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._tools = {"pool": pool, "orders": orders, "settings": settings}

    async def accept(self, payload: dict[str, Any]) -> None:
        """Store an update and start on it at once: a payment has ten seconds to be confirmed."""
        update_id = payload["update_id"]
        async with self._pool.acquire() as conn:
            fresh = await conn.fetchval(
                "insert into inbox (update_id, payload) values ($1, $2)"
                " on conflict do nothing returning update_id",
                update_id,
                payload,
            )
        if fresh is not None:
            task = asyncio.create_task(self._handle_in_turn(update_id, payload))
            self._running.add(task)
            task.add_done_callback(self._running.discard)

    async def _handle_in_turn(self, update_id: int, payload: dict[str, Any]) -> None:
        """What one chat says is handled in the order it was said. Payments do not queue."""
        chat = payload.get("message", {}).get("chat", {}).get("id")
        if chat is None or "successful_payment" in payload["message"]:
            await self._handle(update_id)
            return
        turn = self._turns.setdefault(chat, asyncio.Lock())
        async with turn:
            await self._handle(update_id)

    async def settle(self) -> None:
        """Wait for the updates that are being handled now."""
        while self._running:
            await asyncio.gather(*self._running)

    async def run_once(self) -> bool:
        """Pick up updates left behind by a crash or waiting for another try."""
        async with self._pool.acquire() as conn:
            update_id = await conn.fetchval(
                "select update_id from inbox where done_at is null"
                " and coalesce(lease_until, received_at + interval '5 seconds') < now()"
                " order by update_id limit 1"
            )
        if update_id is None:
            return False
        await self._handle(update_id)
        return True

    async def _handle(self, update_id: int) -> None:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "update inbox set attempts = attempts + 1,"
                " lease_until = now() + make_interval(secs => $2)"
                " where update_id = $1 and done_at is null"
                " and (lease_until is null or lease_until < now())"
                " returning payload, attempts",
                update_id,
                float(LEASE_SECONDS),
            )
        if row is None:
            return
        try:
            update = Update.model_validate(row["payload"], context={"bot": self._bot})
            await dispatcher.feed_update(
                self._bot, update, update_key=f"upd:{update_id}", **self._tools
            )
        except Exception as error:
            # Money that has moved is never given up on.
            money = "successful_payment" in (row["payload"].get("message") or {})
            last = row["attempts"] >= MAX_ATTEMPTS and not money
            wait = error.retry_after if isinstance(error, TelegramRetryAfter) else 2
            if isinstance(error, TelegramAPIError):
                log.warning("update %s: %s", update_id, type(error).__name__)
            else:
                log.error("update %s, attempt %s: %s", update_id, row["attempts"], where(error))
            async with self._pool.acquire() as conn:
                await conn.execute(
                    "update inbox set failed = $2, done_at = case when $2 then now() end,"
                    " lease_until = now() + make_interval(secs => $3) where update_id = $1",
                    update_id,
                    last,
                    float(min(300, wait * row["attempts"])),
                )
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                "update inbox set done_at = now(), payload = null, lease_until = null"
                " where update_id = $1",
                update_id,
            )
