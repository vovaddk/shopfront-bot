"""From a cart to an order in the shop, and everything that can happen to it afterwards.

Three rules hold this file together:

1. An intention is saved before the outside world hears about it. The order has its id, which is
   also its idempotency key, before the first request to the shop.
2. All calls that change an order in the shop are made by `advance`, one at a time per order. After
   every answer it reads the row again, because the buyer, a manager or a payment may have changed
   it while we were waiting.
3. No transaction stays open during a call to the shop or to Telegram.
"""

import logging
import time
from collections import deque
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from shopfront import carts, notices
from shopfront.config import Settings
from shopfront.db import Conn, Pool, Row
from shopfront.identity import whose_session
from shopfront.logs import where
from shopfront.money import to_decimal, to_minor
from shopfront.shop import NoAnswer, OrderView, QuoteLine, Refused, Shop, ShopQuote

log = logging.getLogger(__name__)

type Payment = Literal["card", "cod"]

LEASE_SECONDS = 60
# After a buyer presses "Pay", a second payment and a cancellation have to wait this long.
CHECKOUT_SECONDS = 60
# An unpaid order is not cancelled by the clock while a payment may still be on its way.
CHECKOUT_GRACE_SECONDS = 600
FINAL = ("completed", "cancelled", "refunded", "deleted")
# The buyer has to hear about these, so `/forget` waits for them.
OPEN = ("pending", "on-hold", "processing")
# One buyer must not keep the shop busy or the shelves empty for everybody else.
QUOTES_PER_MINUTE = 20
MAX_UNPAID = 3
MAX_OPEN_PER_DAY = 10

# The row, plus the questions that need the clock or the payments table.
ORDER = f"""
    select o.*,
        (select p.id from payments p
          where p.order_id = o.id and p.verdict in ('accepted', 'late')
            and p.recorded_in_shop is null
          order by p.id limit 1) as payment_due,
        (o.state = 'placed' and o.payment = 'card' and o.shop_status = 'pending'
            and o.paid_at is null and o.cancel_reason is null and o.pay_until < now()
            and (o.checkout_at is null
                 or o.checkout_at < now() - interval '{CHECKOUT_GRACE_SECONDS} seconds')
        ) as expired,
        (o.checkout_at is not null
            and o.checkout_at > now() - interval '{CHECKOUT_SECONDS} seconds') as in_checkout
    from orders o
"""  # noqa: S608  # only constants are put in


class OrderError(Exception):
    """A "no" with a reason the Mini App can explain."""

    def __init__(self, code: str, **details: Any) -> None:
        super().__init__(code)
        self.code = code
        self.details = details


class LeaseLost(Exception):
    pass


class Contact(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    first_name: str = Field(min_length=1, max_length=60)
    last_name: str = Field(min_length=1, max_length=60)
    phone: str = Field(pattern=r"^\+?[0-9][0-9 ()-]{7,18}[0-9]$")
    city: str = Field(min_length=2, max_length=80)
    address: str = Field(min_length=3, max_length=160)
    note: str = Field(default="", max_length=400)


class CannotInvoice(Exception):
    """Telegram refuses to make an invoice for this order."""


class Invoices(Protocol):
    async def link(self, order: Row) -> str:
        """Create a payment link. Raises CannotInvoice, or NoAnswer when it may work later."""
        ...


class Orders:
    def __init__(self, pool: Pool, shop: Shop, invoices: Invoices, settings: Settings) -> None:
        self._pool = pool
        self._shop = shop
        self._invoices = invoices
        self._settings = settings
        self._asked: dict[int, deque[float]] = {}

    # ---------------------------------------------------------------- what the buyer asks for

    async def quote(
        self, session: str, contact: Contact, shipping_id: str | None
    ) -> dict[str, Any]:
        """Ask the shop for today's prices and stock. Nothing from the browser is used but ids."""
        async with self._pool.acquire() as conn, conn.transaction():
            buyer = await whose_session(conn, session)
            version = await carts.lock(conn, buyer.id)
            wanted = await carts.items(conn, buyer.id)
        if not wanted:
            raise OrderError("cart_empty")
        self._not_too_often(buyer.id)

        try:
            found = await self._shop.quote(
                {
                    "lines": [
                        {"offer_id": item["offer_id"], "quantity": item["quantity"]}
                        for item in wanted
                    ],
                    "contact": contact.model_dump(),
                    "shipping_id": shipping_id,
                }
            )
            priced = _price(found)
        except NoAnswer:
            raise OrderError("shop_silent") from None

        if priced["total_minor"] <= 0:
            raise OrderError("nothing_to_pay")
        lines = priced["lines"]
        seen = {item["offer_id"]: item for item in wanted}
        changes = [change for line in lines if (change := _change(line, seen[line["offer_id"]]))]
        blocked = any(line["problem"] for line in lines) or not priced["shipping"]
        answer = {
            "id": None,
            "lines": lines,
            "changes": changes,
            "shipping": priced["rates"],
            "shipping_id": found.shipping_id,
            "items_minor": priced["items_minor"],
            "total_minor": priced["total_minor"],
            "currency": found.currency,
        }
        if blocked:
            return answer

        quote_id = uuid4()
        async with self._pool.acquire() as conn, conn.transaction():
            buyer = await whose_session(conn, session, hold=True)
            await conn.execute(
                """
                insert into quotes (id, buyer_id, cart_version, contact, shipping_id, lines,
                                    shipping, total_minor, currency, expires_at)
                values ($1, $2, $3, $4, $5, $6, $7, $8, $9, now() + make_interval(mins => $10))
                """,
                quote_id,
                buyer.id,
                version,
                contact.model_dump(),
                found.shipping_id,
                lines,
                priced["shipping"],
                priced["total_minor"],
                found.currency,
                self._settings.quote_minutes,
            )
        return answer | {"id": str(quote_id)}

    def _not_too_often(self, buyer_id: int) -> None:
        now = time.monotonic()
        if len(self._asked) > 10_000:
            self._asked = {k: v for k, v in self._asked.items() if v and v[-1] > now - 60}
        times = self._asked.setdefault(buyer_id, deque())
        while times and times[0] <= now - 60:
            times.popleft()
        if len(times) >= QUOTES_PER_MINUTE:
            raise OrderError("too_fast")
        times.append(now)

    async def place(self, session: str, quote_id: UUID, payment: Payment) -> UUID:
        """Turn a confirmed quote into an order. Repeating the call returns the same order."""
        if payment == "card" and not self._settings.takes_cards:
            raise OrderError("no_cards")
        order_id = uuid4()
        async with self._pool.acquire() as conn, conn.transaction():
            buyer = await whose_session(conn, session, hold=True)
            version = await carts.lock(conn, buyer.id)  # two taps wait for each other here
            earlier = await conn.fetchrow(
                "select id from orders where quote_id = $1 and buyer_id = $2", quote_id, buyer.id
            )
            if earlier:
                order_id = earlier["id"]
            else:
                quote = await conn.fetchrow(
                    "select *, expires_at < now() as expired from quotes"
                    " where id = $1 and buyer_id = $2",
                    quote_id,
                    buyer.id,
                )
                if quote is None:
                    raise OrderError("no_quote")
                if quote["expired"] or quote["cart_version"] != version:
                    raise OrderError("quote_outdated")
                unfinished = await conn.fetchval(
                    "select id from orders where buyer_id = $1 and state = 'placing'", buyer.id
                )
                if unfinished:
                    raise OrderError("still_placing", order_id=str(unfinished))
                counts = await conn.fetchrow(
                    """
                    select count(*) filter (where payment = 'card' and shop_status = 'pending'
                                              and paid_at is null),
                           count(*) filter (where created_at > now() - interval '1 day')
                    from orders
                    where buyer_id = $1 and state = 'placed' and shop_status = any($2::text[])
                    """,
                    buyer.id,
                    list(OPEN),
                )
                assert counts is not None
                unpaid, today = counts
                if today >= MAX_OPEN_PER_DAY or (payment == "card" and unpaid >= MAX_UNPAID):
                    raise OrderError("too_many_orders")
                await self._save_intent(conn, order_id, quote, buyer.language, payment)
        await self.advance(order_id)
        return order_id

    async def _save_intent(
        self, conn: Conn, order_id: UUID, quote: Row, language: str, payment: Payment
    ) -> None:
        currency = quote["currency"]
        request = {
            "lines": [
                {
                    "offer_id": line["offer_id"],
                    "quantity": line["quantity"],
                    "unit": to_decimal(line["unit_minor"], currency),
                }
                for line in quote["lines"]
            ],
            "contact": quote["contact"],
            "shipping_id": quote["shipping_id"],
            "expected_total": to_decimal(quote["total_minor"], currency),
            "currency": currency,
            "payment": payment,
            "hold_minutes": self._settings.pay_minutes + CHECKOUT_GRACE_SECONDS // 60,
        }
        await conn.execute(
            """
            insert into orders (id, quote_id, buyer_id, language, payment, request, lines, shipping,
                                total_minor, currency)
            values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            """,
            order_id,
            quote["id"],
            quote["buyer_id"],
            language,
            payment,
            request,
            quote["lines"],
            quote["shipping"],
            quote["total_minor"],
            currency,
        )

    async def cancel(self, session: str, order_id: UUID) -> None:
        """The buyer changes their mind. Works until money is moving or a manager took the order."""
        async with self._pool.acquire() as conn, conn.transaction():
            buyer = await whose_session(conn, session, hold=True)
            order = await _locked(conn, order_id)
            if order is None or order["buyer_id"] != buyer.id:
                raise OrderError("no_order")
            if order["state"] == "rejected" or order["shop_status"] in FINAL:
                raise OrderError("already_closed")
            if order["paid_at"]:
                raise OrderError("already_paid")
            if order["in_checkout"]:
                raise OrderError("payment_in_progress")
            if order["claimed_by"]:
                raise OrderError("already_taken")
            await conn.execute(
                "update orders set cancel_reason = coalesce(cancel_reason, 'buyer'),"
                " work_after = now() where id = $1",
                order_id,
            )
        await self.advance(order_id)

    # ---------------------------------------------------------------- payments

    async def confirm_checkout(
        self, *, query_id: str, order_ref: str, payer_id: int, amount: int, currency: str
    ) -> str | None:
        """Decide about a `pre_checkout_query`. Returns why not, or None to let the money move.

        The order is claimed first, then the shop is asked to keep the goods, then everything is
        checked again: the order may have been cancelled while the shop was thinking.

        Telegram may have heard our "yes" even if we did not hear that it did. So a repeat of the
        same question gets the same answer and does not depend on the shop being there.
        """
        order_id = _uuid(order_ref)
        if order_id is None:
            return "no_order"
        async with self._pool.acquire() as conn, conn.transaction():
            order = await _locked(conn, order_id)
            refusal = await _cannot_pay(conn, order, query_id, payer_id, amount, currency)
            if refusal or order is None:
                return refusal
            if order["checkout_query"] == query_id and order["checkout_yes"]:
                return None
            # The money of an earlier "yes" may still be on its way, and a "no" now must not
            # leave the order without the time it was given.
            before = (
                (order["checkout_query"], order["checkout_at"], True)
                if order["checkout_yes"]
                else (None, None, False)
            )
            await conn.execute(
                "update orders set checkout_query = $2, checkout_at = now(), checkout_yes = false"
                " where id = $1",
                order_id,
                query_id,
            )
        try:
            view = await self._shop.hold(order_id, minutes=CHECKOUT_GRACE_SECONDS // 60)
            refusal = None
        except Refused as error:
            view, refusal = None, "not_payable"
            log.info("order %s: the shop refused to hold it: %s", order_id, error.code)
        except NoAnswer as error:
            view, refusal = None, "shop_silent"
            log.warning("order %s: no answer about the hold: %s", order_id, error)

        async with self._pool.acquire() as conn, conn.transaction():
            order = await _locked(conn, order_id)
            if view and order:
                await self._apply(conn, order, view)
                order = await _locked(conn, order_id)
            refusal = refusal or await _cannot_pay(
                conn, order, query_id, payer_id, amount, currency
            )
            if refusal is None:
                await conn.execute(
                    "update orders set checkout_yes = true where id = $1 and checkout_query = $2",
                    order_id,
                    query_id,
                )
            else:
                await conn.execute(
                    "update orders set checkout_query = $3, checkout_at = $4, checkout_yes = $5"
                    " where id = $1 and checkout_query = $2",
                    order_id,
                    query_id,
                    *before,
                )
        return refusal

    async def record_payment(
        self,
        *,
        charge_id: str,
        provider_charge_id: str,
        order_ref: str,
        payer_id: int,
        amount: int,
        currency: str,
    ) -> None:
        """Telegram says the money has moved. That is a fact, so it is always written down."""
        order_id = _uuid(order_ref)
        async with self._pool.acquire() as conn, conn.transaction():
            order = await _locked(conn, order_id) if order_id else None
            verdict = _verdict(order, amount, currency)
            fresh = await conn.fetchval(
                """
                insert into payments (telegram_charge_id, provider_charge_id, order_id, payer_id,
                                      amount_minor, currency, verdict)
                values ($1, $2, $3, $4, $5, $6, $7)
                on conflict (telegram_charge_id) do nothing returning id
                """,
                charge_id,
                provider_charge_id,
                order["id"] if order else None,
                payer_id,
                amount,
                currency,
                verdict,
            )
            if fresh is None:
                return  # Telegram repeated the update
            if order is None:
                log.error("payment %s is for an unknown order", fresh)
                await notices.staff_payment_problem(conn, fresh, None, verdict, amount, currency)
                return
            if verdict == "accepted":
                # Money wins over a cancellation that the shop has not carried out yet.
                await conn.execute(
                    "update orders set paid_at = now(), cancel_reason = null,"
                    " checkout_query = null, work_after = now(), work_attempts = 0 where id = $1",
                    order["id"],
                )
                await notices.paid(conn, order)
                await notices.staff_new_order(conn, order, self._settings)
            else:
                await self._needs_person(conn, order, verdict)
                await notices.staff_payment_problem(conn, fresh, order, verdict, amount, currency)
                await notices.money_without_order(conn, order, fresh)
        if order:
            await self.advance(order["id"])

    # ---------------------------------------------------------------- the shop's side

    async def due(self, limit: int = 20) -> list[UUID]:
        """Orders with something left to do in the shop."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                select id from ({ORDER}) o
                where (work_until is null or work_until < now()) and work_after <= now()
                  and (state = 'placing' or payment_due is not null or expired
                       or (state = 'placed' and cancel_reason is not null
                           and shop_status <> all($2::text[]))
                       or (state = 'placed' and payment = 'card' and shop_status = 'pending'
                           and invoice_url is null and paid_at is null))
                order by work_after limit $1
                """,  # noqa: S608
                limit,
                list(FINAL),
            )
        return [row["id"] for row in rows]

    async def advance(self, order_id: UUID) -> None:
        """Do the next things this order needs in the shop, until nothing is left."""
        token = uuid4()
        async with self._pool.acquire() as conn:
            claimed = await conn.fetchval(
                "update orders set work_token = $2,"
                " work_until = now() + make_interval(secs => $3)"
                " where id = $1 and (work_until is null or work_until < now()) returning id",
                order_id,
                token,
                float(LEASE_SECONDS),
            )
        if claimed is None:
            return  # somebody is already on it, and will see the new intention
        retry = False
        try:
            while await self._step(order_id, token):
                pass
        except NoAnswer as error:
            retry = True
            log.warning("order %s: the outcome is unknown, will ask again: %s", order_id, error)
        except LeaseLost:
            log.warning("order %s: the lease ran out", order_id)
        except Exception as error:
            # A bug must not spin or take the request down with it: the intention is saved.
            retry = True
            log.error("order %s: could not go on: %s", order_id, where(error))
        finally:
            await self._release(order_id, token, retry=retry)

    async def _release(self, order_id: UUID, token: UUID, *, retry: bool) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                update orders set work_token = null, work_until = null,
                    work_attempts = case when $3 then work_attempts + 1 else 0 end,
                    work_after = case when $3
                        then now() + make_interval(secs => least(300, 2 ^ least(work_attempts, 9)))
                        else now() end
                where id = $1 and work_token = $2
                """,
                order_id,
                token,
                retry,
            )

    async def _step(self, order_id: UUID, token: UUID) -> bool:
        """One call to the outside, chosen from the freshest state. False: nothing to do."""
        async with self._pool.acquire() as conn, conn.transaction():
            order = await self._leased(conn, order_id, token)
            if order["expired"]:
                await conn.execute(
                    "update orders set cancel_reason = 'expired' where id = $1", order_id
                )
                order = await self._leased(conn, order_id, token)
        if order["state"] == "placing":
            await self._place(order, token)
        elif order["state"] == "rejected":
            return False
        elif order["payment_due"]:
            await self._report_payment(order, token)
        elif order["cancel_reason"] and order["shop_status"] not in FINAL:
            await self._cancel(order, token)
        elif (
            order["payment"] == "card"
            and order["shop_status"] == "pending"
            and not order["invoice_url"]
            and not order["paid_at"]
        ):
            await self._invoice(order, token)
        else:
            return False
        return True

    async def _leased(self, conn: Conn, order_id: UUID, token: UUID) -> Row:
        kept = await conn.fetchval(
            "update orders set work_until = now() + make_interval(secs => $3)"
            " where id = $1 and work_token = $2 returning id",
            order_id,
            token,
            float(LEASE_SECONDS),
        )
        order = await _locked(conn, order_id) if kept else None
        if order is None:
            raise LeaseLost
        return order

    async def _place(self, order: Row, token: UUID) -> None:
        try:
            view = await self._shop.place(order["id"], order["request"])
            rejection = None
        except Refused as error:
            view, rejection = None, {"code": error.code, **error.details}
        async with self._pool.acquire() as conn, conn.transaction():
            order = await self._leased(conn, order["id"], token)
            if view is None:
                await conn.execute(
                    "update orders set state = 'rejected', rejection = $2, request = null"
                    " where id = $1",
                    order["id"],
                    rejection,
                )
                return
            same_total = (
                view.currency == order["currency"]
                and to_minor(view.total, view.currency) == order["total_minor"]
            )
            await conn.execute(
                """
                update orders set state = 'placed', request = null, shop_order_id = $2, number = $3,
                    shop_status = $4, shop_revision = $5,
                    pay_until = now() + make_interval(mins => $6),
                    cancel_reason = case when $7 then cancel_reason else 'unpayable' end
                where id = $1
                """,
                order["id"],
                view.id,
                view.number,
                view.status,
                view.revision,
                self._settings.pay_minutes,
                same_total,
            )
            if order["buyer_id"]:
                await carts.take_out(conn, order["buyer_id"], order["lines"])
                # They hold the address too. A repeated tap finds the order by the quote's id.
                await conn.execute("delete from quotes where buyer_id = $1", order["buyer_id"])
            placed = await _locked(conn, order["id"])
            assert placed is not None
            if placed["payment"] == "cod" and not placed["cancel_reason"]:
                await notices.accepted(conn, placed)
                await notices.staff_new_order(conn, placed, self._settings)
            if not same_total:
                await notices.staff_unpayable(conn, placed, "the total is different")

    async def _cancel(self, order: Row, token: UUID) -> None:
        try:
            view = await self._shop.cancel(order["id"], order["cancel_reason"])
        except Refused as error:
            view = None
            log.info("order %s: the shop refused to cancel: %s", order["id"], error.code)
        async with self._pool.acquire() as conn, conn.transaction():
            order = await self._leased(conn, order["id"], token)
            if view:
                await self._apply(conn, order, view)
            if view is None or view.status not in FINAL:
                # Paid or already packed in the meantime. The order lives on.
                await conn.execute(
                    "update orders set cancel_reason = null, pay_until = null where id = $1",
                    order["id"],
                )
                await want_refresh(conn, "order", str(order["id"]))
                if order["cancel_reason"] == "buyer":
                    await notices.not_cancelled(conn, order)

    async def _report_payment(self, order: Row, token: UUID) -> None:
        async with self._pool.acquire() as conn:
            payment = await conn.fetchrow(
                "select * from payments where id = $1", order["payment_due"]
            )
        assert payment is not None
        try:
            view = await self._shop.paid(
                order["id"],
                {
                    "transaction_id": payment["provider_charge_id"],
                    "telegram_charge_id": payment["telegram_charge_id"],
                    "amount": to_decimal(payment["amount_minor"], payment["currency"]),
                    "currency": payment["currency"],
                },
            )
        except Refused as error:
            view = None
            log.error("order %s: paid, but the shop refused it: %s", order["id"], error.code)
        async with self._pool.acquire() as conn, conn.transaction():
            order = await self._leased(conn, order["id"], token)
            await conn.execute(
                "update payments set recorded_in_shop = now() where id = $1", payment["id"]
            )
            if view:
                await self._apply(conn, order, view)
            elif payment["verdict"] == "accepted":
                # The shop cancelled the order between our "yes" and the money.
                await want_refresh(conn, "order", str(order["id"]))
                await self._needs_person(conn, order, "late")
                await notices.staff_payment_problem(
                    conn, payment["id"], order, "late", payment["amount_minor"], payment["currency"]
                )
                await notices.money_without_order(conn, order, payment["id"])

    async def _invoice(self, order: Row, token: UUID) -> None:
        why = ""
        try:
            url = await self._invoices.link(order)
        except CannotInvoice as error:
            url, why = None, str(error)
            log.error("order %s: Telegram refused the invoice: %s", order["id"], error)
        async with self._pool.acquire() as conn, conn.transaction():
            order = await self._leased(conn, order["id"], token)
            if url is None:
                await conn.execute(
                    "update orders set cancel_reason = coalesce(cancel_reason, 'unpayable')"
                    " where id = $1",
                    order["id"],
                )
                await notices.staff_unpayable(conn, order, why)
                return
            await conn.execute("update orders set invoice_url = $2 where id = $1", order["id"], url)
            if not order["cancel_reason"]:
                await notices.please_pay(conn, order, url)

    async def refresh(self, order_id: UUID) -> None:
        """Read the order from the shop, usually because a webhook hinted at a change."""
        try:
            view = await self._shop.order(order_id)
        except Refused:
            view = None
        async with self._pool.acquire() as conn, conn.transaction():
            order = await _locked(conn, order_id)
            if order is None or order["state"] != "placed":
                return
            if view:
                await self._apply(conn, order, view)
            elif order["shop_status"] not in FINAL:
                await conn.execute(
                    "update orders set shop_status = 'deleted' where id = $1", order_id
                )
                await self._needs_person(conn, order, "deleted_in_shop")
                await notices.staff_deleted(conn, order)

    async def _apply(self, conn: Conn, order: Row, view: OrderView) -> None:
        """Take over the shop's state. The revision keeps an old answer from undoing a newer one."""
        if order["state"] != "placed" or view.revision <= order["shop_revision"]:
            return
        await conn.execute(
            """
            update orders set shop_status = $2, shop_revision = $3,
                paid_at = case when $4 then coalesce(paid_at, now()) else paid_at end,
                -- A person has dealt with it: the order goes on, or the money went back.
                attention = case when $2 in ('processing', 'on-hold', 'completed', 'refunded')
                    then null else attention end
            where id = $1
            """,
            order["id"],
            view.status,
            view.revision,
            view.paid,
        )
        if view.status == order["shop_status"]:
            return
        if view.status == "trash":
            if order["shop_status"] not in FINAL:
                await self._needs_person(conn, order, "deleted_in_shop")
                await notices.staff_deleted(conn, order)
        else:
            await notices.status_changed(conn, order, view.status, view.revision)

    async def _needs_person(self, conn: Conn, order: Row, why: str) -> None:
        await conn.execute("update orders set attention = $2 where id = $1", order["id"], why)


async def want_refresh(conn: Conn, kind: Literal["product", "order"], ref: str) -> None:
    await conn.execute(
        """
        insert into refresh (kind, ref) values ($1, $2)
        on conflict (kind, ref) do update
            set generation = refresh.generation + 1, not_before = now(), attempts = 0
        """,
        kind,
        ref,
    )


async def _locked(conn: Conn, order_id: UUID) -> Row | None:
    # Lock first, read second: the computed columns must see what we waited for.
    await conn.execute("select 1 from orders where id = $1 for update", order_id)
    return await conn.fetchrow(f"{ORDER} where o.id = $1", order_id)


async def _cannot_pay(
    conn: Conn, order: Row | None, query_id: str, payer_id: int, amount: int, currency: str
) -> str | None:
    if order is None or order["buyer_id"] is None or order["buyer_id"] != payer_id:
        return "no_order"
    blocked = await conn.fetchval(
        "select blocked_at is not null from buyers where id = $1", payer_id
    )
    if blocked:
        return "no_order"
    if order["paid_at"]:
        return "already_paid"
    if order["state"] != "placed" or order["payment"] != "card" or order["cancel_reason"]:
        return "not_payable"
    if order["shop_status"] != "pending":
        return "not_payable"
    if order["total_minor"] != amount or order["currency"] != currency:
        return "wrong_amount"
    if order["in_checkout"] and order["checkout_query"] != query_id:
        return "payment_in_progress"
    return None


def _verdict(order: Row | None, amount: int, currency: str) -> str:
    if order is None:
        return "unknown_order"
    if order["total_minor"] != amount or order["currency"] != currency:
        return "mismatch"
    if order["paid_at"]:
        return "duplicate"
    if order["state"] != "placed" or order["shop_status"] != "pending":
        return "late"
    return "accepted"


def _uuid(text: str) -> UUID | None:
    try:
        return UUID(text)
    except ValueError:
        return None


def _price(found: ShopQuote) -> dict[str, Any]:
    """Convert the shop's decimals once, at the border."""
    currency = found.currency
    try:
        rates = [
            {"id": rate.id, "label": rate.label, "total_minor": to_minor(rate.total, currency)}
            for rate in found.shipping
        ]
        return {
            "lines": [_line(line, currency) for line in found.lines],
            "rates": rates,
            "shipping": next((rate for rate in rates if rate["id"] == found.shipping_id), None),
            "items_minor": to_minor(found.items_total, currency),
            "total_minor": to_minor(found.total, currency),
        }
    except ValueError as error:
        log.error("the shop sent an amount we cannot use: %s", error)
        raise NoAnswer("unusable amount") from None


def _line(line: QuoteLine, currency: str) -> dict[str, Any]:
    return {
        "offer_id": line.offer_id,
        "name": line.name,
        "quantity": line.quantity,
        "available": line.available,
        "unit_minor": to_minor(line.unit, currency),
        "total_minor": to_minor(line.total, currency),
        "problem": line.problem,
    }


def _change(line: dict[str, Any], item: dict[str, Any]) -> dict[str, Any] | None:
    base = {"offer_id": line["offer_id"], "name": line["name"] or item["name"]}
    if line["problem"]:
        return base | {"kind": line["problem"], "available": line["available"]}
    if line["unit_minor"] != item["seen_minor"]:
        return base | {"kind": "price", "was": item["seen_minor"], "now": line["unit_minor"]}
    return None
