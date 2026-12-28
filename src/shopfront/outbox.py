"""Sends the queued messages, one at a time per chat and never faster than Telegram allows.

`sendMessage` has no idempotency key. When the answer is lost, nobody can tell whether the message
arrived, so each message says beforehand what to do then: `stop` (a status that appears twice is
worse than one the buyer can read in the shop) or `repeat` (a new order that nobody saw is worse).
A request that certainly never left this computer, or that Telegram refused, is not a doubt.
"""

import asyncio
import logging
from typing import Any
from uuid import uuid4

import aiohttp
from aiogram import Bot
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    ReplyParameters,
    WebAppInfo,
)

from shopfront import notices
from shopfront.config import Settings
from shopfront.db import Conn, Pool, Row
from shopfront.texts import staff_text

log = logging.getLogger(__name__)

LEASE_SECONDS = 90
SEND_TIMEOUT = 30
# How long a message that is being sent may hold up the end of the program.
LAST_WORDS = 15
# About three days: 5 s, 10 s ... and then every five minutes.
MAX_REPEATS = 900
WORRY_AFTER = 5
# Nobody on the staff side takes a message: try everybody again after this.
PARKED_SECONDS = 600

# A message may leave only if everything said before it in the same chat has been settled, and the
# last one left long enough ago: Telegram allows one a second in a chat and 20 a minute in a group.
CLAIM = """
    update outbox set state = 'sending', attempts = attempts + 1, lease_token = $1,
        lease_until = now() + make_interval(secs => $2)
    where id = (
        select o.id from outbox o
        where o.state = 'waiting' and o.not_before <= now()
          and not exists (
            select 1 from outbox earlier
            where earlier.id < o.id and earlier.state in ('waiting', 'sending')
              and earlier.audience = o.audience and not earlier.parked
              and earlier.user_id is not distinct from o.user_id)
          and not exists (
            select 1 from outbox recent
            where recent.sent_at > now() - make_interval(secs =>
                case when o.audience = 'staff' then $4::float8 else $3::float8 end)
              and recent.audience = o.audience
              and recent.user_id is not distinct from o.user_id)
        order by o.id for update skip locked limit 1)
    returning *
"""


class Outbox:
    def __init__(self, pool: Pool, bot: Bot, settings: Settings) -> None:
        self._pool = pool
        self._bot = bot
        self._settings = settings
        self._pause_until = 0.0
        self._flooded: tuple[int, float] | None = None
        self.chat_pause = 1.0
        self.staff_pause = 3.0

    async def run_once(self) -> bool:
        """Handle one message. False: nothing is ready. A message that is on its way when the
        program is told to stop is finished first: otherwise every update of the bot could leave
        one of them in doubt."""
        work = asyncio.create_task(self._next())
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            await asyncio.wait({work}, timeout=LAST_WORDS)
            work.cancel()
            raise

    async def _next(self) -> bool:
        if asyncio.get_running_loop().time() < self._pause_until:
            return False
        await self._recover()
        token = uuid4()
        async with self._pool.acquire() as conn:
            message = await conn.fetchrow(
                CLAIM, token, float(LEASE_SECONDS), self.chat_pause, self.staff_pause
            )
        if message is None:
            return False

        async with self._pool.acquire() as conn, conn.transaction():
            chat_id = await self._where_to(conn, message)
            if chat_id is None or not await self._still_true(conn, message):
                await _finish(conn, message, "skipped")
                return True
        await self._send(message, chat_id)
        return True

    async def _recover(self) -> None:
        """A process that died while sending leaves a doubt, exactly like a lost answer."""
        async with self._pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                "select * from outbox where state = 'sending' and lease_until < now()"
                " for update skip locked"
            )
            for row in rows:
                await self._doubt(conn, row, "the sender stopped half way")

    async def _still_true(self, conn: Conn, message: Row) -> bool:
        """Some messages depend on things that may change while they wait in the queue: a manager
        may lose the role, a buyer may empty the cart or change their mind about reminders."""
        guard = message["guard"] or {}
        if "author" in guard:
            return guard["author"] in self._settings.owner_ids or bool(
                await conn.fetchval("select 1 from staff where user_id = $1", guard["author"])
            )
        if "cart_version" in guard:
            return bool(
                await conn.fetchval(
                    """
                    select exists (
                        select 1 from carts c join buyers b on b.id = c.buyer_id
                        where c.buyer_id = $1 and c.version = $2
                          and b.reminders_since is not null and b.blocked_at is null)
                    """,
                    message["user_id"],
                    guard["cart_version"],
                )
            )
        return True

    async def _where_to(
        self, conn: Conn, message: Row, refused: list[int] | None = None
    ) -> int | None:
        if message["audience"] == "staff":
            bound = await conn.fetchval("select chat_id from staff_chat")
            # Without a staff chat, or when it takes no messages, the owners get them in private.
            chats = [*([bound] if bound is not None else []), *sorted(self._settings.owner_ids)]
            refused = message["refused"] if refused is None else refused
            return next((chat for chat in chats if chat not in refused), None)
        return int(message["user_id"])

    async def _send(self, message: Row, chat_id: int) -> None:  # noqa: PLR0912  # one per answer
        payload = message["payload"]
        body = payload["text"]
        if message["error"]:
            body = staff_text(self._settings.staff_language, "repeat") + body
        reply_to = payload.get("reply_to")
        try:
            sent = await self._bot.send_message(
                chat_id,
                body,
                parse_mode="HTML",
                reply_markup=self._keyboard(payload["buttons"], private=chat_id > 0),
                reply_parameters=ReplyParameters(
                    message_id=reply_to, allow_sending_without_reply=True
                )
                if reply_to
                else None,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
                request_timeout=SEND_TIMEOUT,
            )
        except TelegramRetryAfter as error:
            self._slow_down(chat_id, error.retry_after)
            await self._again(message, error.retry_after)
        except TelegramMigrateToChat as error:
            await self._migrated(message, chat_id, error.migrate_to_chat_id)
        except TelegramForbiddenError as error:
            await self._forbidden(message, chat_id, str(error))
        except TelegramNetworkError as error:
            if _never_left(error):
                await self._again(message, min(60, 2 ** message["attempts"]))
            else:
                await self._in_doubt(message, "no answer from Telegram")
        except (TelegramServerError, ClientDecodeError):
            await self._in_doubt(message, "Telegram failed while answering")
        except TelegramUnauthorizedError:
            log.critical("Telegram does not accept the bot token")
            await self._again(message, 60)
        except TelegramAPIError as error:
            log.error("message %s was refused: %s", message["id"], error.message)
            async with self._pool.acquire() as conn, conn.transaction():
                if message["audience"] == "staff":
                    await self._try_another(conn, message, chat_id, error.message)
                else:
                    await _finish(conn, message, "failed", error=error.message)
                    await self._tell_author(conn, message, "reply_failed")
        else:
            await self._sent(message, chat_id, sent.message_id)

    async def _sent(self, message: Row, chat_id: int, message_id: int) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await _finish(conn, message, "sent", chat_id=chat_id, message_id=message_id)
            if message["audience"] != "staff":
                await conn.execute("update buyers set can_message = true where id = $1", chat_id)
                return
            if message["order_id"]:
                await conn.execute(
                    "insert into staff_messages values ($1, $2, $3) on conflict do nothing",
                    chat_id,
                    message_id,
                    message["order_id"],
                )
            current = await self._where_to(conn, message)
        if current != chat_id:
            # The staff chat was changed while this message was on its way. The old chat must not
            # keep a buyer's order.
            try:
                await self._bot.delete_message(chat_id, message_id)
            except TelegramAPIError as error:
                log.error("could not remove message %s from the old chat: %s", message["id"], error)
            async with self._pool.acquire() as conn, conn.transaction():
                await conn.execute(
                    "delete from staff_messages where chat_id = $1 and message_id = $2",
                    chat_id,
                    message_id,
                )
                await conn.execute(
                    "update outbox set state = 'waiting', message_id = null, error = null,"
                    " attempts = 0 where id = $1",
                    message["id"],
                )

    def _slow_down(self, chat_id: int, seconds: float) -> None:
        """One busy chat waits alone. Two of them at once mean that the whole bot is too fast."""
        now = asyncio.get_running_loop().time()
        if self._flooded and self._flooded[0] != chat_id and self._flooded[1] > now:
            self._pause_until = now + seconds
        self._flooded = (chat_id, now + max(seconds, 1))

    async def _try_another(self, conn: Conn, message: Row, chat_id: int, why: str) -> None:
        """A message for the staff has to reach somebody: the staff chat, or else one of the owners.
        If nobody takes it, it stays, and the ones behind it may go first."""
        refused = [*message["refused"], chat_id]
        parked = await self._where_to(conn, message, refused) is None
        if parked:
            log.error("nobody on the staff side takes message %s: %s", message["id"], why)
        await conn.execute(
            "update outbox set state = 'waiting', lease_token = null, attempts = 0,"
            " refused = $3, parked = $4, not_before = now() + make_interval(secs => $5)"
            " where id = $1 and lease_token = $2",
            message["id"],
            message["lease_token"],
            [] if parked else refused,
            parked,
            float(PARKED_SECONDS if parked else 0),
        )

    async def _again(self, message: Row, seconds: float) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "update outbox set state = 'waiting', lease_token = null, attempts = attempts - 1,"
                " not_before = now() + make_interval(secs => $3)"
                " where id = $1 and lease_token = $2",
                message["id"],
                message["lease_token"],
                float(seconds),
            )

    async def _in_doubt(self, message: Row, why: str) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await self._doubt(conn, message, why)

    async def _doubt(self, conn: Conn, message: Row, why: str) -> None:
        if message["on_doubt"] == "repeat" and message["attempts"] < MAX_REPEATS:
            await conn.execute(
                "update outbox set state = 'waiting', lease_token = null, error = $3,"
                " not_before = now() + make_interval(secs => least(300, 5 * attempts))"
                " where id = $1 and lease_token = $2",
                message["id"],
                message["lease_token"],
                why,
            )
            if message["attempts"] == WORRY_AFTER:
                log.error("message %s still has no answer: %s", message["id"], why)
            return
        log.error("nobody knows whether message %s arrived: %s", message["id"], why)
        await _finish(conn, message, "doubtful", error=why)
        await self._tell_author(conn, message, "reply_unknown")

    async def _forbidden(self, message: Row, chat_id: int, why: str) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            if message["audience"] == "user":
                await _finish(conn, message, "failed", error=why)
                await conn.execute("update buyers set can_message = false where id = $1", chat_id)
                await self._tell_author(conn, message, "reply_failed")
            else:
                # Thrown out of the staff chat: the next messages need not even try it.
                await conn.execute("delete from staff_chat where chat_id = $1", chat_id)
                await self._try_another(conn, message, chat_id, why)

    async def _migrated(self, message: Row, old: int, new: int) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            # Only if the chat is still the bound one: the owner may have chosen another meanwhile.
            await conn.execute("update staff_chat set chat_id = $2 where chat_id = $1", old, new)
        await self._again(message, 0)

    async def _tell_author(self, conn: Conn, message: Row, key: str) -> None:
        """A manager who wrote to a buyer has to know when the message did not arrive."""
        author = message["payload"].get("author_message")
        if not author:
            return
        number = await conn.fetchval("select number from orders where id = $1", message["order_id"])
        await notices.queue(
            conn,
            f"undelivered:{message['id']}",
            staff_text(self._settings.staff_language, key, number=number),
            user_id=None,
            order_id=message["order_id"],
            reply_to=author,
        )

    def _keyboard(self, rows: list[Any], *, private: bool) -> InlineKeyboardMarkup | None:
        if not rows:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[[self._button(button, private=private) for button in r] for r in rows]
        )

    def _button(self, button: dict[str, str], *, private: bool) -> InlineKeyboardButton:
        if "data" in button:
            return InlineKeyboardButton(text=button["text"], callback_data=button["data"])
        if "app" in button and private:
            # Telegram puts its own data after the "#", so our screen goes into the query.
            address = f"{self._settings.app_url}?screen={button['app']}"
            return InlineKeyboardButton(text=button["text"], web_app=WebAppInfo(url=address))
        return InlineKeyboardButton(text=button["text"], url=button["url"])


async def _finish(
    conn: Conn,
    message: Row,
    state: str,
    *,
    chat_id: int | None = None,
    message_id: int | None = None,
    error: str | None = None,
) -> None:
    await conn.execute(
        "update outbox set state = $3, chat_id = $4, message_id = $5, error = $6,"
        " lease_token = null, lease_until = null,"
        " sent_at = case when $3 = 'sent' then now() end where id = $1 and lease_token = $2",
        message["id"],
        message["lease_token"],
        state,
        chat_id,
        message_id,
        error,
    )


def _never_left(error: TelegramNetworkError) -> bool:
    # aiogram keeps the cause here and not in `__cause__`, because its text can hold the token.
    return isinstance(error.original, aiohttp.ClientConnectorError)
