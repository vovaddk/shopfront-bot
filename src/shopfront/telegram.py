"""What the bot does with updates from Telegram.

Handlers write to the database and queue messages; they do not call `sendMessage` themselves. An
update that Telegram repeats, or that is handled again after a crash, therefore changes nothing.
"""

import logging
import secrets
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramAPIError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    TelegramObject,
    User,
)

from shopfront import notices
from shopfront.config import Settings
from shopfront.db import Conn, Pool, Row
from shopfront.identity import fingerprint, pick_language
from shopfront.money import show
from shopfront.orders import FINAL, OPEN, CannotInvoice, Orders
from shopfront.shop import NoAnswer
from shopfront.texts import TEXTS, staff_text, text

log = logging.getLogger(__name__)

MAX_RELAY = 3000
RELAYS_PER_HOUR = 20
MAX_WAITING = 20

private = Router(name="private")
private.message.filter(F.chat.type == ChatType.PRIVATE)
staff = Router(name="staff")
payments = Router(name="payments")


class TelegramInvoices:
    """Makes payment links. A link made twice does no harm: both carry the same order id, and the
    order accepts one payment."""

    def __init__(self, bot: Bot, settings: Settings) -> None:
        self._bot = bot
        self._settings = settings

    async def link(self, order: Row) -> str:
        assert self._settings.provider_token is not None
        number = order["number"]
        try:
            return await self._bot.create_invoice_link(
                title=f"№{number}"[:32],
                description=notices.lines_text(order["lines"], 5)[:255],
                payload=str(order["id"]),
                currency=order["currency"],
                # One line with the total: the shop has already worked out taxes and discounts.
                prices=[LabeledPrice(label=f"№{number}", amount=order["total_minor"])],
                provider_token=self._settings.provider_token.get_secret_value(),
                request_timeout=15,
            )
        except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter, ClientDecodeError):
            raise NoAnswer("no invoice link yet") from None
        except TelegramUnauthorizedError:
            raise NoAnswer("Telegram does not accept the bot token") from None
        except TelegramAPIError as error:
            raise CannotInvoice(error.message) from None


# -------------------------------------------------------------------- payments


@payments.pre_checkout_query()
async def before_payment(query: PreCheckoutQuery, orders: Orders, pool: Pool) -> None:
    refusal = await orders.confirm_checkout(
        query_id=query.id,
        order_ref=query.invoice_payload,
        payer_id=query.from_user.id,
        amount=query.total_amount,
        currency=query.currency,
    )
    if refusal is None:
        await query.answer(ok=True, request_timeout=4)
        return
    async with pool.acquire() as conn:
        language = await _language(conn, query.from_user)
    message = TEXTS[language][f"pay_{refusal}"]
    await query.answer(ok=False, error_message=message, request_timeout=4)


@payments.message(F.successful_payment)
async def after_payment(message: Message, orders: Orders) -> None:
    payment = message.successful_payment
    assert payment is not None
    await orders.record_payment(
        charge_id=payment.telegram_payment_charge_id,
        provider_charge_id=payment.provider_payment_charge_id,
        order_ref=payment.invoice_payload,
        payer_id=message.from_user.id if message.from_user else message.chat.id,
        amount=payment.total_amount,
        currency=payment.currency,
    )


# -------------------------------------------------------------------- the buyer's private chat


async def not_too_many(
    handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
    event: TelegramObject,
    data: dict[str, Any],
) -> Any:
    """Somebody who writes faster than the bot may answer is not answered at all for a while.
    Payments do not come this way."""
    user = getattr(event, "from_user", None)
    if user is not None:
        async with data["pool"].acquire() as conn:
            waiting = await conn.fetchval(
                "select count(*) from outbox where user_id = $1 and state = 'waiting'", user.id
            )
        if waiting >= MAX_WAITING:
            log.warning("too many messages from one person, ignoring some")
            return None
    return await handler(event, data)


private.message.outer_middleware(not_too_many)


@private.message(CommandStart(deep_link=True, magic=F.args.startswith("staff_")))
async def join_staff(
    message: Message, command: CommandObject, pool: Pool, settings: Settings, update_key: str
) -> None:
    assert message.from_user is not None and command.args is not None
    user = message.from_user
    language = settings.staff_language
    async with pool.acquire() as conn, conn.transaction():
        # Deleting the invitation and adding the person is one step: it cannot be used twice.
        inviter = await conn.fetchval(
            "delete from staff_invites where token_hash = $1 and expires_at > now()"
            " returning created_by",
            fingerprint(command.args.removeprefix("staff_")),
        )
        if inviter is None:
            answer = staff_text(language, "bad_invite")
        else:
            await conn.execute(
                "insert into staff (user_id, name, added_by) values ($1, $2, $3)"
                " on conflict (user_id) do update set name = excluded.name",
                user.id,
                user.full_name[:64],
                inviter,
            )
            await _write_down(conn, user.id, "staff_joined")
            await notices.queue(
                conn,
                f"{update_key}:joined",
                staff_text(language, "joined", name=user.full_name[:64]),
                user_id=None,
            )
            answer = staff_text(language, "welcome")
        await notices.queue(conn, f"{update_key}:answer", answer, user_id=user.id)


@private.message(CommandStart())
async def start(message: Message, pool: Pool, update_key: str) -> None:
    user = message.from_user
    assert user is not None
    async with pool.acquire() as conn, conn.transaction():
        language = await _remember(conn, user)
        shop = await conn.fetchval("select value ->> 'name' from settings where key = 'shop'")
        await notices.queue(
            conn,
            f"{update_key}:answer",
            text(language, "start", shop=shop or "Shop"),
            user_id=user.id,
            buttons=[[{"text": text(language, "open_shop"), "app": "catalog"}]],
        )


@private.message(Command("help", "terms", "privacy", "paysupport"))
async def explain(
    message: Message, command: CommandObject, pool: Pool, settings: Settings, update_key: str
) -> None:
    assert message.from_user is not None
    key = "terms" if command.command == "paysupport" else command.command
    async with pool.acquire() as conn, conn.transaction():
        language = await _language(conn, message.from_user)
        shop = await conn.fetchval("select value ->> 'name' from settings where key = 'shop'")
        body = text(language, key, shop=shop or "Shop", url=settings.shop_url)
        await notices.queue(conn, f"{update_key}:answer", body, user_id=message.from_user.id)


@private.message(Command("orders"))
async def list_orders(message: Message, pool: Pool, update_key: str) -> None:
    assert message.from_user is not None
    async with pool.acquire() as conn, conn.transaction():
        language = await _language(conn, message.from_user)
        rows = await conn.fetch(
            "select * from orders where buyer_id = $1 and state = 'placed'"
            " order by created_at desc limit 5",
            message.from_user.id,
        )
        buttons = [
            [
                {
                    "text": f"№{row['number']}, "
                    + show(row["total_minor"], row["currency"], language),
                    "app": f"orders/{row['id']}",
                }
            ]
            for row in rows
        ]
        body = text(language, "orders_title" if rows else "orders_none")
        await notices.queue(
            conn, f"{update_key}:answer", body, user_id=message.from_user.id, buttons=buttons
        )


@private.message(Command("forget"))
async def ask_to_forget(message: Message, pool: Pool, update_key: str) -> None:
    assert message.from_user is not None
    async with pool.acquire() as conn, conn.transaction():
        language = await _language(conn, message.from_user)
        await notices.queue(
            conn,
            f"{update_key}:answer",
            text(language, "forget_ask"),
            user_id=message.from_user.id,
            buttons=[[{"text": text(language, "forget_yes"), "data": "forget"}]],
        )


@private.callback_query(F.data == "forget")
async def forget(query: CallbackQuery, pool: Pool, update_key: str) -> None:
    buyer_id = query.from_user.id
    async with pool.acquire() as conn, conn.transaction():
        language = await _language(conn, query.from_user)
        # New orders lock the buyer too, so none can appear between this check and the deletion.
        await conn.execute("select 1 from buyers where id = $1 for update", buyer_id)
        unfinished = await conn.fetchval(
            """
            select exists (select 1 from orders o where buyer_id = $1 and (state = 'placing'
                or (state = 'placed' and shop_status = any($2::text[]))
                or exists (select 1 from payments p where p.order_id = o.id
                           and p.verdict in ('accepted', 'late') and p.recorded_in_shop is null)))
            """,
            buyer_id,
            list(OPEN),
        )
        if not unfinished:
            await conn.execute(
                "delete from outbox where user_id = $1 and state <> 'sending'", buyer_id
            )
            await conn.execute(
                'update outbox set payload = \'{"text": "", "buttons": []}\''
                " where audience = 'staff' and state not in ('waiting', 'sending')"
                " and order_id in (select id from orders where buyer_id = $1)",
                buyer_id,
            )
            blocked = await conn.fetchval(
                "delete from buyers where id = $1 returning blocked_at", buyer_id
            )
            if blocked:  # forgetting the data must not open the shop again
                await conn.execute(
                    "insert into buyers (id, blocked_at) values ($1, $2)", buyer_id, blocked
                )
        key = "forget_open" if unfinished else "forget_done"
        await notices.queue(conn, f"{update_key}:answer", text(language, key), user_id=buyer_id)
    await _acknowledge(query)


@private.callback_query(F.data == "reminders_off")
async def stop_reminders(query: CallbackQuery, pool: Pool) -> None:
    async with pool.acquire() as conn:
        language = await _language(conn, query.from_user)
        await conn.execute(
            "update buyers set reminders_since = null where id = $1", query.from_user.id
        )
    await _acknowledge(query, text(language, "reminder_stopped"))


@private.my_chat_member(F.chat.type == ChatType.PRIVATE)
async def buyer_blocked_bot(event: ChatMemberUpdated, pool: Pool) -> None:
    can = event.new_chat_member.status == ChatMemberStatus.MEMBER
    async with pool.acquire() as conn:
        await conn.execute(
            "update buyers set can_message = $2 where id = $1", event.from_user.id, can
        )


# -------------------------------------------------------------------- owner and managers


@staff.message(Command("bind", "unbind"))
async def bind(
    message: Message, command: CommandObject, pool: Pool, settings: Settings, update_key: str
) -> None:
    language = settings.staff_language
    user = message.from_user
    if user is None or message.sender_chat or user.id not in settings.owner_ids:
        return  # strangers and anonymous admins get no answer at all
    async with pool.acquire() as conn, conn.transaction():
        if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
            await notices.queue(
                conn,
                f"{update_key}:answer",
                staff_text(language, "bind_group"),
                user_id=user.id,
            )
            return
        if command.command == "bind":
            await conn.execute(
                """
                insert into staff_chat (chat_id, title, bound_by) values ($1, $2, $3)
                on conflict (only_row) do update set chat_id = excluded.chat_id,
                    title = excluded.title, bound_by = excluded.bound_by
                """,
                message.chat.id,
                (message.chat.title or "")[:128],
                user.id,
            )
            await _write_down(conn, user.id, "staff_chat_bound", chat=message.chat.id)
            await notices.queue(
                conn, f"{update_key}:answer", staff_text(language, "bound"), user_id=None
            )
        else:
            gone = await conn.fetchval(
                "delete from staff_chat where chat_id = $1 returning true", message.chat.id
            )
            if gone:
                await _write_down(conn, user.id, "staff_chat_unbound", chat=message.chat.id)
                await notices.queue(
                    conn,
                    f"{update_key}:answer",
                    staff_text(language, "unbound"),
                    user_id=message.chat.id,
                )


@private.message(Command("invite"))
async def invite(
    message: Message, bot: Bot, pool: Pool, settings: Settings, update_key: str
) -> None:
    user = message.from_user
    if user is None or user.id not in settings.owner_ids:
        return
    me = await bot.me()
    token = secrets.token_urlsafe(24)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "insert into staff_invites values ($1, $2, now() + interval '24 hours')",
            fingerprint(token),
            user.id,
        )
        await _write_down(conn, user.id, "staff_invited")
        body = staff_text(
            settings.staff_language,
            "invite",
            url=f"https://t.me/{me.username}?start=staff_{token}",
        )
        await notices.queue(conn, f"{update_key}:answer", body, user_id=user.id)


@private.message(Command("staff"))
async def list_staff(message: Message, pool: Pool, settings: Settings, update_key: str) -> None:
    user = message.from_user
    if user is None or user.id not in settings.owner_ids:
        return
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch("select user_id, name from staff order by created_at limit 50")
        await notices.queue(
            conn,
            f"{update_key}:answer",
            staff_text(settings.staff_language, "staff_list" if rows else "staff_none"),
            user_id=user.id,
            buttons=[
                [{"text": row["name"] or str(row["user_id"]), "data": f"fire:{row['user_id']}"}]
                for row in rows
            ],
        )


@staff.callback_query(F.data.startswith("fire:"))
async def fire(query: CallbackQuery, pool: Pool, settings: Settings, update_key: str) -> None:
    if query.from_user.id not in settings.owner_ids or query.data is None:
        await _acknowledge(query, staff_text(settings.staff_language, "owner_only"))
        return
    user_id = int(query.data.removeprefix("fire:"))
    async with pool.acquire() as conn, conn.transaction():
        name = await conn.fetchval("delete from staff where user_id = $1 returning name", user_id)
        if name is not None:
            await _write_down(conn, query.from_user.id, "staff_removed", user=user_id)
            await notices.queue(
                conn,
                f"{update_key}:answer",
                staff_text(settings.staff_language, "removed", name=name or user_id),
                user_id=query.from_user.id,
            )
    await _acknowledge(query)


@staff.callback_query(F.data.startswith("take:"))
async def take(query: CallbackQuery, pool: Pool, settings: Settings, update_key: str) -> None:
    language = settings.staff_language
    order_id = UUID((query.data or "").removeprefix("take:"))
    async with pool.acquire() as conn, conn.transaction():
        name = await _staff_name(conn, query.from_user, settings)
        order = await conn.fetchrow("select * from orders where id = $1 for update", order_id)
        if name is None or order is None:
            answer = staff_text(language, "no_rights")
        elif order["claimed_by"]:
            answer = staff_text(language, "taken_already")
        elif order["shop_status"] in FINAL:
            answer = staff_text(language, "closed")
        elif order["cancel_reason"]:
            answer = staff_text(language, "cancelling")
        else:
            await conn.execute(
                "update orders set claimed_by = $2 where id = $1", order_id, query.from_user.id
            )
            await _write_down(conn, query.from_user.id, "order_taken", order_id=order_id)
            answer = staff_text(language, "taken", number=order["number"], name=name)
            await notices.queue(
                conn, f"order:{order_id}:taken", answer, user_id=None, order_id=order_id
            )
    await _acknowledge(query, answer)


@staff.message(F.reply_to_message, F.text, ~F.text.startswith("/"))
async def reply(message: Message, pool: Pool, settings: Settings, update_key: str) -> None:
    """A reply to a message about an order: from a manager to the buyer, or the other way round."""
    user = message.from_user
    asked = message.reply_to_message
    if user is None or message.sender_chat or asked is None or message.text is None:
        return
    async with pool.acquire() as conn, conn.transaction():
        order = await conn.fetchrow(
            """
            select o.* from staff_messages m join orders o on o.id = m.order_id
            where m.chat_id = $1 and m.message_id = $2
              and (m.chat_id = (select chat_id from staff_chat) or m.chat_id = any($3::bigint[]))
            """,
            message.chat.id,
            asked.message_id,
            list(settings.owner_ids),  # their private chats get what the staff chat did not take
        )
        if order is not None:
            await _to_buyer(conn, message, order, settings, update_key)
        elif message.chat.type == ChatType.PRIVATE:
            await _to_shop(conn, message, asked.message_id, settings, update_key)


async def _to_buyer(
    conn: Conn, message: Message, order: Row, settings: Settings, update_key: str
) -> None:
    assert message.from_user is not None and message.text is not None
    # The lock makes "take the rights away" and "send this" happen one after the other.
    name = await _staff_name(conn, message.from_user, settings)
    language = settings.staff_language
    problem = None
    if name is None:
        problem = "no_rights"
    elif order["buyer_id"] is None:
        problem = "reply_failed"
    if problem:
        await notices.queue(
            conn,
            f"{update_key}:answer",
            staff_text(language, problem, number=order["number"]),
            user_id=None,
            reply_to=message.message_id,
        )
        return
    shop = await conn.fetchval("select value ->> 'name' from settings where key = 'shop'")
    await notices.queue(
        conn,
        f"{update_key}:relay",
        text(
            order["language"],
            "from_shop",
            shop=shop or "Shop",
            number=order["number"],
            text=message.text[:MAX_RELAY],
        ),
        user_id=order["buyer_id"],
        order_id=order["id"],
        author_message=message.message_id,
        guard={"author": message.from_user.id},
    )
    await _write_down(conn, message.from_user.id, "wrote_to_buyer", order_id=order["id"])


async def _to_shop(
    conn: Conn, message: Message, asked: int, settings: Settings, update_key: str
) -> None:
    assert message.from_user is not None and message.text is not None
    language = await _language(conn, message.from_user)
    order = await conn.fetchrow(
        """
        select o.* from outbox m join orders o on o.id = m.order_id
        where m.audience = 'user' and m.chat_id = $1 and m.message_id = $2 and o.buyer_id = $1
        """,
        message.chat.id,
        asked,
    )
    if order is None:
        await notices.queue(
            conn, f"{update_key}:answer", text(language, "to_shop_which"), user_id=message.chat.id
        )
        return
    blocked = await conn.fetchval("select blocked_at from buyers where id = $1", message.chat.id)
    recent = await conn.fetchval(
        """
        select count(*) from outbox m join orders o on o.id = m.order_id
        where o.buyer_id = $1 and m.audience = 'staff' and m.dedupe_key like '%:relay'
          and m.created_at > now() - interval '1 hour'
        """,
        message.chat.id,
    )
    if blocked or recent >= RELAYS_PER_HOUR:
        key = "to_shop_closed" if blocked else "to_shop_later"
        await notices.queue(
            conn, f"{update_key}:answer", text(language, key), user_id=message.chat.id
        )
        return
    await notices.queue(
        conn,
        f"{update_key}:relay",
        staff_text(
            settings.staff_language,
            "buyer_says",
            number=order["number"],
            buyer=message.from_user.first_name[:64],
            text=message.text[:MAX_RELAY],
        ),
        user_id=None,
        order_id=order["id"],
        repeat_if_unsure=True,
    )
    await notices.queue(
        conn, f"{update_key}:answer", text(language, "to_shop_sent"), user_id=message.chat.id
    )


@private.message()
async def anything_else(message: Message, pool: Pool, update_key: str) -> None:
    assert message.from_user is not None
    async with pool.acquire() as conn, conn.transaction():
        language = await _language(conn, message.from_user)
        key = "to_shop_which" if message.text else "text_only"
        await notices.queue(
            conn, f"{update_key}:answer", text(language, key), user_id=message.from_user.id
        )


# -------------------------------------------------------------------- helpers


async def _staff_name(conn: Conn, user: User, settings: Settings) -> str | None:
    """The person's name if they work here. Keeps the row locked, so rights cannot vanish while
    they are being used."""
    if user.id in settings.owner_ids:
        return user.full_name[:64]
    name = await conn.fetchval("select name from staff where user_id = $1 for share", user.id)
    return None if name is None else str(name)


async def _remember(conn: Conn, user: User) -> str:
    row = await conn.fetchval(
        """
        insert into buyers (id, first_name, language, can_message) values ($1, $2, $3, true)
        on conflict (id) do update set first_name = excluded.first_name, can_message = true
        returning language
        """,
        user.id,
        user.first_name[:64],
        pick_language(user.language_code),
    )
    return str(row)


async def _language(conn: Conn, user: User) -> str:
    known = await conn.fetchval("select language from buyers where id = $1", user.id)
    return str(known) if known else pick_language(user.language_code)


async def _write_down(
    conn: Conn, actor: int, action: str, *, order_id: UUID | None = None, **details: int
) -> None:
    await conn.execute(
        "insert into journal (actor, action, order_id, details) values ($1, $2, $3, $4)",
        actor,
        action,
        order_id,
        details,
    )


async def _acknowledge(query: CallbackQuery, answer: str | None = None) -> None:
    """Stops the spinner on the button. The work is already done, so a failure is not a problem."""
    try:
        await query.answer(answer, show_alert=bool(answer), request_timeout=5)
    except (TelegramAPIError, aiohttp.ClientError) as error:
        log.info("could not answer a button: %s", type(error).__name__)


dispatcher = Dispatcher(disable_fsm=True)
# The order matters: `private` ends with a handler for everything nobody else wanted.
dispatcher.include_routers(payments, staff, private)
