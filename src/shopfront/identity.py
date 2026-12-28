"""Who is asking: Telegram's signed `initData`, and the sessions made from it."""

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qsl

from shopfront.db import Conn, Pool, Row

type Language = Literal["uk", "en"]

MAX_INIT_DATA = 8192
CLOCK_SKEW = 30


class NotAllowed(Exception):
    """The caller is unknown, or no longer welcome."""


@dataclass(frozen=True, slots=True)
class TelegramUser:
    id: int
    first_name: str
    language: Language
    can_message: bool


@dataclass(frozen=True, slots=True)
class Buyer:
    id: int
    first_name: str
    language: Language
    can_message: bool
    reminders: bool


def pick_language(code: str | None) -> Language:
    """Ukrainian for Ukrainian clients and for clients that say nothing; English for the rest."""
    return "uk" if not code or code.lower().split("-")[0] == "uk" else "en"


def read_init_data(raw: str, token: str, *, max_age: int, now: float | None = None) -> TelegramUser:
    """Check `Telegram.WebApp.initData` as core.telegram.org/bots/webapps describes.

    aiogram has a helper for the signature, but it ignores `auth_date` and keeps the last of two
    fields with the same name. Both matter here, so the whole check is in one place.
    """
    if len(raw) > MAX_INIT_DATA:
        raise NotAllowed("init data is too long")
    try:
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True)
    except ValueError:
        raise NotAllowed("init data is not a query string") from None
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise NotAllowed("a field is repeated")
    given = fields.pop("hash", "")
    text = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    key = hmac.digest(b"WebAppData", token.encode(), "sha256")
    expected = hmac.digest(key, text.encode(), "sha256").hex()
    if not hmac.compare_digest(expected.encode(), given.lower().encode()):
        raise NotAllowed("wrong signature")

    try:
        signed_at = int(fields["auth_date"])
        user = json.loads(fields["user"])
        user_id = user["id"]
    except (KeyError, ValueError, TypeError):
        raise NotAllowed("init data has no user") from None
    age = (time.time() if now is None else now) - signed_at
    if not -CLOCK_SKEW <= age <= max_age:
        raise NotAllowed("init data is too old")
    if not isinstance(user_id, int) or user_id <= 0 or user.get("is_bot"):
        raise NotAllowed("not a person")
    return TelegramUser(
        id=user_id,
        first_name=str(user.get("first_name", ""))[:64],
        language=pick_language(user.get("language_code")),
        can_message=user.get("allows_write_to_pm") is True,
    )


def fingerprint(token: str) -> bytes:
    """Tokens are stored as hashes: a copy of the database opens nothing."""
    return hashlib.sha256(token.encode()).digest()


async def open_session(pool: Pool, user: TelegramUser, *, hours: int) -> tuple[str, Buyer]:
    token = secrets.token_urlsafe(32)
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            insert into buyers (id, first_name, language, can_message) values ($1, $2, $3, $4)
            on conflict (id) do update set
                first_name = excluded.first_name,
                can_message = buyers.can_message or excluded.can_message
            returning *
            """,
            user.id,
            user.first_name,
            user.language,
            user.can_message,
        )
        assert row is not None
        if row["blocked_at"]:
            raise NotAllowed("this buyer is blocked")
        await conn.execute(
            "insert into sessions (token_hash, buyer_id, expires_at)"
            " values ($1, $2, now() + make_interval(hours => $3))",
            fingerprint(token),
            user.id,
            hours,
        )
    return token, _buyer(row)


async def whose_session(conn: Conn, token: str, *, hold: bool = False) -> Buyer:
    """Find the buyer of a session.

    With `hold`, the buyer and the session stay locked until the transaction ends. Blocking a buyer
    or closing the session then happens either before the change the buyer asked for, which fails,
    or after it. There is no moment in between. The buyer is locked first, as everywhere else:
    in the other order this and `/forget` could wait for each other.
    """
    lock = "for share" if hold else ""
    row = await conn.fetchrow(
        f"""
        select * from buyers where blocked_at is null
          and id = (select buyer_id from sessions where token_hash = $1) {lock}
        """,  # noqa: S608
        fingerprint(token),
    )
    alive = row and await conn.fetchval(
        f"select 1 from sessions where token_hash = $1 and expires_at > now() {lock}",  # noqa: S608
        fingerprint(token),
    )
    if row is None or not alive:
        raise NotAllowed("no such session")
    return _buyer(row)


def _buyer(row: Row) -> Buyer:
    return Buyer(
        id=row["id"],
        first_name=row["first_name"],
        language=row["language"],
        can_message=row["can_message"],
        reminders=row["reminders_since"] is not None,
    )
