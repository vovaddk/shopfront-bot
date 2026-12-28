"""Queues messages in the same transaction as the change they talk about.

The `dedupe_key` names the event, not the attempt, so handling the event twice cannot queue the
message twice.
"""

from typing import Any
from uuid import UUID

from shopfront.config import Settings
from shopfront.db import Conn, Row
from shopfront.money import show
from shopfront.texts import TEXTS, staff_text, text

type Buttons = list[list[dict[str, str]]]


async def queue(
    conn: Conn,
    key: str,
    body: str,
    *,
    user_id: int | None,
    buttons: Buttons | None = None,
    order_id: UUID | None = None,
    guard: dict[str, Any] | None = None,
    reply_to: int | None = None,
    author_message: int | None = None,
    repeat_if_unsure: bool = False,
) -> None:
    """Without `user_id` the message goes to the staff chat, whichever it is at sending time.

    `author_message` is the staff message this one was written in: its author is told when the
    buyer could not be reached.
    """
    await conn.execute(
        """
        insert into outbox (dedupe_key, audience, user_id, order_id, payload, guard, on_doubt)
        values ($1, $2, $3, $4, $5, $6, $7) on conflict (dedupe_key) do nothing
        """,
        key,
        "staff" if user_id is None else "user",
        user_id,
        order_id,
        {
            "text": body,
            "buttons": buttons or [],
            "reply_to": reply_to,
            "author_message": author_message,
        },
        guard,
        "repeat" if repeat_if_unsure else "stop",
    )


def lines_text(lines: list[dict[str, Any]], limit: int = 15) -> str:
    shown = [f"{line['name']} × {line['quantity']}" for line in lines[:limit]]
    if len(lines) > limit:
        shown.append(f"… +{len(lines) - limit}")
    return "\n".join(shown)


async def _to_buyer(conn: Conn, order: Row, event: str, body: str, *first: dict[str, str]) -> None:
    if order["buyer_id"] is None:
        return
    open_order = {"text": text(order["language"], "open_order"), "app": f"orders/{order['id']}"}
    await queue(
        conn,
        f"order:{order['id']}:{event}",
        body,
        user_id=order["buyer_id"],
        order_id=order["id"],
        buttons=[*([button] for button in first), [open_order]],
    )


async def accepted(conn: Conn, order: Row) -> None:
    body = text(
        order["language"],
        "order_accepted",
        number=order["number"],
        total=_total(order),
        lines=lines_text(order["lines"]),
    )
    await _to_buyer(conn, order, "accepted", body)


async def please_pay(conn: Conn, order: Row, url: str) -> None:
    left = await conn.fetchval(
        "select greatest(1, ceil(extract(epoch from $1::timestamptz - now()) / 60))::int",
        order["pay_until"],
    )
    body = text(
        order["language"],
        "order_please_pay",
        number=order["number"],
        total=_total(order),
        lines=lines_text(order["lines"]),
        minutes=left,
    )
    pay = {"text": text(order["language"], "pay", total=_total(order)), "url": url}
    await _to_buyer(conn, order, "please_pay", body, pay)


async def paid(conn: Conn, order: Row) -> None:
    body = text(order["language"], "order_paid", number=order["number"], total=_total(order))
    await _to_buyer(conn, order, "paid", body)


async def status_changed(conn: Conn, order: Row, status: str, revision: int) -> None:
    label = f"status_{status}"
    if label not in TEXTS[order["language"]]:
        return  # a status added by another plugin: we do not know what it means for the buyer
    if status == "processing" and order["paid_at"] and order["shop_status"] == "pending":
        return  # "we received your payment" has already said this
    if status == "cancelled" and order["cancel_reason"] == "unpayable":
        body = text(order["language"], "order_unpayable", number=order["number"])
        await _to_buyer(conn, order, f"status:{revision}", body)
        return
    body = text(
        order["language"],
        "order_status",
        number=order["number"],
        status=TEXTS[order["language"]][label],
    )
    await _to_buyer(conn, order, f"status:{revision}", body)


async def not_cancelled(conn: Conn, order: Row) -> None:
    body = text(order["language"], "order_not_cancelled", number=order["number"])
    await _to_buyer(conn, order, "not_cancelled", body)


async def money_without_order(conn: Conn, order: Row, payment_id: int) -> None:
    body = text(
        order["language"], "order_money_problem", number=order["number"], total=_total(order)
    )
    await _to_buyer(conn, order, f"money:{payment_id}", body)


async def staff_new_order(conn: Conn, order: Row, settings: Settings) -> None:
    language = settings.staff_language
    buyer = await conn.fetchval("select first_name from buyers where id = $1", order["buyer_id"])
    body = staff_text(
        language,
        "new_order",
        number=order["number"],
        payment=staff_text(language, order["payment"]),
        total=show(order["total_minor"], order["currency"], language),
        lines=lines_text(order["lines"]),
        buyer=buyer or "—",
    )
    edit = f"{settings.shop_url}/wp-admin/admin.php?page=wc-orders&action=edit"
    await queue(
        conn,
        f"staff:order:{order['id']}",
        body,
        user_id=None,
        order_id=order["id"],
        buttons=[
            [{"text": staff_text(language, "take"), "data": f"take:{order['id']}"}],
            [{"text": staff_text(language, "open"), "url": f"{edit}&id={order['shop_order_id']}"}],
        ],
        repeat_if_unsure=True,  # a new order that nobody saw is worse than one seen twice
    )


async def staff_payment_problem(
    conn: Conn, payment_id: int, order: Row | None, verdict: str, amount: int, currency: str
) -> None:
    language = await staff_language(conn)
    body = staff_text(
        language,
        f"problem_{verdict}",
        total=show(amount, currency, language),
        number=order["number"] if order else "",
        payment=payment_id,
    )
    await queue(
        conn,
        f"staff:payment:{payment_id}",
        body,
        user_id=None,
        order_id=order["id"] if order else None,
        repeat_if_unsure=True,
    )


async def staff_deleted(conn: Conn, order: Row) -> None:
    body = staff_text(await staff_language(conn), "deleted", number=order["number"])
    await queue(
        conn,
        f"staff:deleted:{order['id']}",
        body,
        user_id=None,
        order_id=order["id"],
        repeat_if_unsure=True,
    )


async def staff_unpayable(conn: Conn, order: Row, why: str) -> None:
    body = staff_text(await staff_language(conn), "unpayable", number=order["number"], why=why)
    await queue(
        conn,
        f"staff:unpayable:{order['id']}",
        body,
        user_id=None,
        order_id=order["id"],
        repeat_if_unsure=True,
    )


async def staff_stuck(conn: Conn) -> None:
    """The bot repeats a request for as long as it takes, but a person may have to help: the key
    was changed, the plugin is switched off, the site is down."""
    stuck = await conn.fetch(
        """
        select id, number from orders o
        where ((state = 'placing' and created_at < now() - interval '10 minutes')
            or exists (select 1 from payments p where p.order_id = o.id
                       and p.verdict in ('accepted', 'late') and p.recorded_in_shop is null
                       and p.received_at < now() - interval '10 minutes'))
          and not exists (select 1 from outbox where dedupe_key = 'staff:stuck:' || o.id)
        limit 20
        """
    )
    language = await staff_language(conn)
    for order in stuck:
        key = "stuck_payment" if order["number"] else "stuck_order"
        await queue(
            conn,
            f"staff:stuck:{order['id']}",
            staff_text(language, key, number=order["number"], order=str(order["id"])[:8]),
            user_id=None,
            order_id=order["id"],
            repeat_if_unsure=True,
        )


async def staff_language(conn: Conn) -> str:
    found = await conn.fetchval("select value from settings where key = 'staff_language'")
    return found if found in ("uk", "en") else "uk"


def _total(order: Row) -> str:
    return show(order["total_minor"], order["currency"], order["language"])
