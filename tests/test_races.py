"""What if something changes while we wait for Telegram or the shop?

Every test stops a stand-in at the exact moment, changes the world, and lets it go on. Nothing
here depends on luck or on sleeping.
"""

import asyncio
from uuid import UUID

import httpx
import pytest

from standins.shop import Goods
from standins.telegram import Person
from tests.conftest import OWNER, STAFF_CHAT, World

MARKO = Person(1001, "Марко")
IRYNA = Person(1002, "Ірина", "en")
MANAGER = Person(901, "Павло")


async def hire(world: World, person: Person = MANAGER) -> None:
    await world.sql(
        "insert into staff (user_id, name, added_by) values ($1, $2, $3)",
        person.id,
        person.first_name,
        OWNER.id,
    )


async def card_order(world: World, person: Person = MARKO, offer: int = 12) -> dict[str, str]:
    order = await world.order(person, offer, payment="card")
    assert order["stage"] == "to_pay", order
    return order


def invoice(world: World, order: dict[str, str]) -> dict[str, object]:
    return world.telegram.invoices[order["invoice_url"].rpartition("/")[2]]


# ------------------------------------------------------------------ placing


async def test_two_taps_at_the_same_moment_make_one_order(world: World) -> None:
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    gate = world.shop.faults.pause_after("place")

    def tap() -> asyncio.Task[httpx.Response]:
        return asyncio.create_task(
            world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod")
        )

    first = tap()
    await gate.reached()
    second = await tap()  # the first is still waiting for the shop
    gate.open()
    answers = [(await first).json(), second.json()]
    assert answers[0]["id"] == answers[1]["id"]
    assert answers[1]["stage"] == "placing"
    assert len(world.shop.orders) == 1


async def test_two_phones_with_two_quotes_for_one_cart(world: World) -> None:
    await world.put(MARKO, 12)
    one, two = await world.quote(MARKO), await world.quote(MARKO)
    gate = world.shop.faults.pause_before("place")
    first = asyncio.create_task(
        world.call(MARKO, "POST", "/orders", quote_id=one["id"], payment="cod")
    )
    await gate.reached()
    second = await world.call(MARKO, "POST", "/orders", quote_id=two["id"], payment="cod")
    assert (second.status_code, second.json()["code"]) == (409, "still_placing")
    gate.open()
    await first
    third = await world.call(MARKO, "POST", "/orders", quote_id=two["id"], payment="cod")
    assert third.json()["code"] == "no_quote", "the order took the cart and its quotes"
    assert len(world.shop.orders) == 1


async def test_things_added_while_the_order_is_on_its_way_stay_in_the_cart(world: World) -> None:
    await world.put(MARKO, 12, 1)
    quote = await world.quote(MARKO)
    gate = world.shop.faults.pause_after("place")
    placing = asyncio.create_task(
        world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod")
    )
    await gate.reached()
    await world.put(MARKO, 12, 3)
    await world.put(MARKO, 21, 1)
    gate.open()
    await placing
    left = (await world.call(MARKO, "GET", "/cart")).json()["items"]
    assert [(item["offer_id"], item["quantity"]) for item in left] == [(12, 2), (21, 1)]


async def test_last_item_goes_to_one_of_two_buyers(world: World) -> None:
    quotes = {}
    for person in (MARKO, IRYNA):
        await world.put(person, 11)
        quotes[person.id] = await world.quote(person)
    answers = await asyncio.gather(
        *(
            world.call(p, "POST", "/orders", quote_id=quotes[p.id]["id"], payment="cod")
            for p in (MARKO, IRYNA)
        )
    )
    assert sorted(a.json()["stage"] for a in answers) == ["processing", "rejected"]
    assert world.shop.goods[11].stock == 0
    loser = next(a.json() for a in answers if a.json()["stage"] == "rejected")
    assert loser["rejection"]["code"] == "shopfront_out_of_stock"


async def test_price_changed_between_the_confirmation_and_the_order(world: World) -> None:
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    world.shop.goods[12].price = "299.00"
    order = (await world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod")).json()
    assert order["stage"] == "rejected"
    assert order["rejection"]["code"] == "shopfront_price_changed"
    assert world.shop.orders == {}
    # The cart is intact and the new quote says what has changed.
    again = await world.quote(MARKO)
    assert again["changes"] == [
        {"offer_id": 12, "name": "Кружка", "kind": "price", "was": 25000, "now": 29900}
    ]


async def test_buyer_blocked_while_the_shop_quotes(world: World) -> None:
    await world.put(MARKO, 12)
    gate = world.shop.faults.pause_after("quote")
    quoting = asyncio.create_task(world.quote(MARKO))
    await gate.reached()
    await world.sql("update buyers set blocked_at = now() where id = $1", MARKO.id)
    gate.open()
    with pytest.raises(AssertionError, match="not_allowed"):
        await quoting
    assert await world.sql("select count(*) from quotes") == 0


async def test_session_closed_before_the_order(world: World) -> None:
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    await world.sql("delete from sessions")
    answer = await world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod")
    assert answer.status_code == 401
    assert world.shop.orders == {}


async def test_blocking_waits_for_an_order_that_has_already_begun(world: World) -> None:
    """The order locks the buyer. A block that comes a moment later must come after it."""
    await world.put(MARKO, 12)
    pool = world.service.pool
    from shopfront.identity import NotAllowed, whose_session

    token = world.tokens[MARKO.id]
    async with pool.acquire() as ordering, pool.acquire() as blocking:
        turn = ordering.transaction()
        await turn.start()
        await whose_session(ordering, token, hold=True)
        block = asyncio.create_task(
            blocking.execute("update buyers set blocked_at = now() where id = $1", MARKO.id)
        )
        while not await ordering.fetchval(
            "select exists (select 1 from pg_locks where not granted and pid = $1)",
            blocking.get_server_pid(),
        ):
            await asyncio.sleep(0.01)
        assert not block.done()
        await turn.commit()
        await block
    async with pool.acquire() as conn, conn.transaction():
        with pytest.raises(NotAllowed):
            await whose_session(conn, token, hold=True)


# ------------------------------------------------------------------ cancelling


async def test_buyer_cancels_before_the_shop_has_answered(world: World) -> None:
    await world.put(MARKO, 11)
    quote = await world.quote(MARKO)
    gate = world.shop.faults.pause_after("place")
    placing = asyncio.create_task(
        world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="card")
    )
    await gate.reached()
    order_id = str(await world.sql("select id from orders"))
    answer = await world.call(MARKO, "POST", f"/orders/{order_id}/cancel")
    assert answer.status_code == 200
    gate.open()
    assert (await placing).json()["stage"] == "cancelled"
    assert world.shop.orders[order_id]["status"] == "cancelled"
    assert world.telegram.invoices == {}, "no payment link for an order nobody wants"


async def test_manager_takes_the_order_while_the_buyer_cancels(world: World) -> None:
    await hire(world)
    await world.bind_staff_chat()
    order = await world.order(MARKO)
    await world.settle()
    card = world.about(STAFF_CHAT, "Нове замовлення")[0]

    gate = world.shop.faults.pause_before("cancel")
    cancelling = asyncio.create_task(world.call(MARKO, "POST", f"/orders/{order['id']}/cancel"))
    await gate.reached()
    await world.telegram.press(MANAGER, card)
    await world.service.inbox.settle()
    assert world.telegram.alerts[-1] == "Покупець уже скасовує це замовлення."
    gate.open()
    assert (await cancelling).json()["stage"] == "cancelled"
    assert await world.sql("select claimed_by from orders") is None


async def test_buyer_cannot_cancel_an_order_a_manager_has_taken(world: World) -> None:
    await hire(world)
    await world.bind_staff_chat()
    order = await world.order(MARKO)
    await world.settle()
    await world.telegram.press(MANAGER, world.about(STAFF_CHAT, "Нове замовлення")[0])
    await world.settle()
    answer = await world.call(MARKO, "POST", f"/orders/{order['id']}/cancel")
    assert answer.json()["code"] == "already_taken"
    assert world.shop.orders[order["id"]]["status"] == "processing"


async def test_two_managers_take_the_same_order(world: World) -> None:
    other = Person(902, "Леся")
    await hire(world)
    await hire(world, other)
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    card = world.about(STAFF_CHAT, "Нове замовлення")[0]
    await asyncio.gather(world.telegram.press(MANAGER, card), world.telegram.press(other, card))
    await world.settle()
    assert len(world.about(STAFF_CHAT, "бере в роботу")) == 1
    assert "Це замовлення вже взяли." in world.telegram.alerts


async def test_shop_completes_the_order_while_the_cancel_is_on_its_way(world: World) -> None:
    order = await world.order(MARKO)
    await world.settle()
    gate = world.shop.faults.pause_before("cancel")
    cancelling = asyncio.create_task(world.call(MARKO, "POST", f"/orders/{order['id']}/cancel"))
    await gate.reached()
    await world.shop.set_status(order["id"], "completed", notify=False)
    gate.open()
    await cancelling
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "completed"
    assert len(world.about(MARKO.id, "вже не можна скасувати")) == 1


# ------------------------------------------------------------------ paying


async def test_card_payment(world: World) -> None:
    await world.bind_staff_chat()
    order = await card_order(world)
    paid = await world.telegram.pay(MARKO, order["invoice_url"])
    assert paid.approved
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"
    kept = world.shop.orders[order["id"]]
    assert (kept["paid"], kept["transaction"]) == (True, f"provider-{paid.charge_id}")
    texts = [message.text for message in world.telegram.to(MARKO.id)]
    assert len(texts) == 2, texts  # "please pay" and "paid", without a third one about processing
    assert "отримано" in texts[1]
    assert len(world.about(STAFF_CHAT, "Оплачено карткою")) == 1


async def test_nothing_is_paid_on_the_word_of_the_browser(world: World) -> None:
    """The Mini App hears `paid` from Telegram's client, but cannot tell the server so."""
    order = await card_order(world)
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "to_pay"
    paths = {route.path for route in world.service.app.routes if hasattr(route, "path")}
    assert not [path for path in paths if "paid" in path]


async def test_same_payment_reported_twice(world: World) -> None:
    order = await card_order(world)
    asked = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    update = await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)
    await world.telegram.deliver(update)  # the same update_id
    await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)  # a new one
    await world.settle()
    assert await world.sql("select count(*) from payments") == 1
    assert len(world.about(MARKO.id, "отримано")) == 1


async def test_cancelled_while_the_shop_confirms_the_hold(world: World) -> None:
    """The buyer has two phones: one pays, the other one cancels."""
    order = await card_order(world)
    gate = world.shop.faults.pause_after("hold")
    asking = asyncio.create_task(world.telegram.ask_to_pay(MARKO, invoice(world, order)))
    await gate.reached()
    answer = await world.call(MARKO, "POST", f"/orders/{order['id']}/cancel")
    assert answer.json()["code"] == "payment_in_progress"
    gate.open()
    assert (await asking).approved


async def test_shop_cancels_after_the_hold_but_before_our_yes(world: World) -> None:
    order = await card_order(world)
    gate = world.shop.faults.pause_after("hold")
    asking = asyncio.create_task(world.telegram.ask_to_pay(MARKO, invoice(world, order)))
    await gate.reached()
    await world.shop.set_status(order["id"], "cancelled")
    while await world.service.catalog.refresh_order():
        pass
    gate.open()
    asked = await asking
    assert not asked.approved
    assert "Гроші не списано" in asked.error


async def test_buyer_blocked_while_the_shop_confirms_the_hold(world: World) -> None:
    order = await card_order(world)
    gate = world.shop.faults.pause_after("hold")
    asking = asyncio.create_task(world.telegram.ask_to_pay(MARKO, invoice(world, order)))
    await gate.reached()
    await world.sql("update buyers set blocked_at = now()")
    gate.open()
    assert not (await asking).approved


async def test_two_payments_at_once(world: World) -> None:
    order = await card_order(world)
    gate = world.shop.faults.pause_after("hold")
    first = asyncio.create_task(world.telegram.ask_to_pay(MARKO, invoice(world, order)))
    await gate.reached()
    second = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    assert not second.approved
    assert "вже триває" in second.error
    gate.open()
    assert (await first).approved


async def test_order_paid_twice_is_reported_not_hidden(world: World) -> None:
    """The first try hangs at the bank, the buyer pays again a minute later, and both go through."""
    await world.bind_staff_chat()
    order = await card_order(world)
    first = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    await world.sql("update orders set checkout_at = now() - interval '2 minutes'")
    second = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    assert first.approved
    assert second.approved
    for asked in (first, second):
        await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)
    await world.settle()
    verdicts = await world.rows("select verdict from payments order by id")
    assert [row["verdict"] for row in verdicts] == ["accepted", "duplicate"]
    assert len(world.about(STAFF_CHAT, "Зайва оплата")) == 1
    assert world.shop.orders[order["id"]]["transaction"] == f"provider-{first.charge_id}"


async def test_shop_cancels_between_our_yes_and_the_money(world: World) -> None:
    await world.bind_staff_chat()
    order = await card_order(world)
    asked = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    assert asked.approved
    await world.shop.set_status(order["id"], "cancelled", notify=False)  # we do not know yet
    await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "attention"
    assert len(world.about(STAFF_CHAT, "Оплата скасованого замовлення")) == 1
    assert len(world.about(MARKO.id, "не може її прийняти")) == 1
    assert world.shop.orders[order["id"]]["notes"] == ["paid after it was closed"]
    assert await world.sql("select count(*) from payments") == 1


async def test_money_arrives_while_the_unpaid_order_is_being_cancelled(world: World) -> None:
    """The clock has run out and the shop is cancelling. At that very moment the money arrives."""
    await world.bind_staff_chat()
    order = await card_order(world)
    asked = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    await world.sql(
        "update orders set pay_until = now() - interval '1 hour',"
        " checkout_at = now() - interval '1 hour'"
    )
    gate = world.shop.faults.pause_after("cancel")
    expiring = asyncio.create_task(world.service.advance_orders())
    await gate.reached()
    await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)
    await world.service.inbox.settle()
    gate.open()
    await expiring
    await world.settle()
    assert world.shop.orders[order["id"]]["status"] == "cancelled"
    assert (await world.look(MARKO, order["id"]))["stage"] == "attention"
    assert len(world.about(STAFF_CHAT, "Оплата скасованого замовлення")) == 1


async def test_money_wins_when_the_cancel_never_reached_the_shop(world: World) -> None:
    order = await card_order(world)
    asked = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    await world.sql(
        "update orders set pay_until = now() - interval '1 hour',"
        " checkout_at = now() - interval '1 hour'"
    )
    world.shop.faults.fail("cancel", "down")
    gate = world.shop.faults.pause_before("cancel")
    expiring = asyncio.create_task(world.service.advance_orders())
    await gate.reached()
    await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)
    await world.service.inbox.settle()
    gate.open()
    await expiring
    await world.skip_waiting()
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"
    assert world.shop.orders[order["id"]]["paid"] is True


async def test_unpaid_order_expires_and_gives_the_goods_back(world: World) -> None:
    order = await card_order(world, offer=11)
    await world.settle()
    assert (await world.call(IRYNA, "GET", "/products/11")).json()["offers"][0]["in_stock"]
    quote_before = await _availability(world)
    await world.sql("update orders set pay_until = now() - interval '1 minute'")
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "cancelled"
    assert (quote_before, await _availability(world)) == (0, 1)


async def test_payment_on_its_way_keeps_the_order_alive(world: World) -> None:
    order = await card_order(world)
    await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    await world.sql("update orders set pay_until = now() - interval '1 minute'")
    await world.settle()
    assert world.shop.orders[order["id"]]["status"] == "pending"


async def test_our_yes_is_repeated_even_if_the_shop_is_gone(world: World) -> None:
    """Telegram heard "yes", we did not hear that it did, and the update is handled again. Saying
    "no" now would free the order while the money is on its way."""
    order = await card_order(world)
    world.telegram.faults.fail("answerPreCheckoutQuery", "lost")
    asked = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    assert asked.approved
    world.shop.faults.fail("hold", "500", "500", "500")
    await world.service.inbox.settle()
    await world.skip_waiting()
    assert await world.service.inbox.run_once()
    assert await world.sql("select checkout_at is not null from orders")
    refused = await world.call(MARKO, "POST", f"/orders/{order['id']}/cancel")
    assert refused.json()["code"] == "payment_in_progress"
    await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)
    world.shop.faults = type(world.shop.faults)()
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"


async def test_refused_second_try_does_not_forget_the_first_yes(world: World) -> None:
    order = await card_order(world)
    assert (await world.telegram.ask_to_pay(MARKO, invoice(world, order))).approved
    await world.sql("update orders set checkout_at = now() - interval '2 minutes'")
    world.shop.faults.fail("hold", "500")
    assert not (await world.telegram.ask_to_pay(MARKO, invoice(world, order))).approved
    # The time is up, but the money of the first try may still be on its way.
    await world.sql("update orders set pay_until = now() - interval '1 minute'")
    await world.settle()
    assert world.shop.orders[order["id"]]["status"] == "pending"


async def test_shop_silent_while_the_buyer_pays(world: World) -> None:
    order = await card_order(world)
    world.shop.faults.fail("hold", "500")
    asked = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    assert not asked.approved
    assert "не відповідає" in asked.error
    # The refusal frees the order at once: the next try does not have to wait a minute.
    assert (await world.telegram.ask_to_pay(MARKO, invoice(world, order))).approved


async def test_shop_down_when_the_money_arrives(world: World) -> None:
    order = await card_order(world)
    world.shop.faults.fail("paid", "lost", "500")
    assert (await world.telegram.pay(MARKO, order["invoice_url"])).approved
    await world.service.inbox.settle()
    for _ in range(3):
        await world.skip_waiting()
        await world.settle()
    assert world.shop.orders[order["id"]]["revision"] == 2, "marked as paid once"
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"


@pytest.mark.parametrize("change", ["payer", "amount", "currency"])
async def test_someone_elses_or_altered_invoice(world: World, change: str) -> None:
    order = await card_order(world)
    altered = dict(invoice(world, order))
    if change == "amount":
        altered["prices"] = [{"label": "x", "amount": 5000}]
    if change == "currency":
        altered["currency"] = "USD"
    asked = await world.telegram.ask_to_pay(IRYNA if change == "payer" else MARKO, altered)
    assert not asked.approved
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "to_pay"


async def test_amount_telegram_does_not_accept(world: World) -> None:
    """Telegram has a minimum of about one dollar. The goods must not stay on hold."""
    world.shop.goods[12].price = "1.00"
    world.shop.shipping = [("local_pickup:2", "Самовивіз", "0.00")]
    order = await world.order(MARKO, payment="card")
    assert order["stage"] == "cancelled"


# ------------------------------------------------------------------ status messages


async def test_late_answer_cannot_undo_a_newer_status(world: World) -> None:
    order = await world.order(MARKO)
    await world.settle()
    gate = world.shop.faults.pause_after("order")
    key = UUID(order["id"])
    await world.shop.set_status(order["id"], "on-hold", notify=False)
    slow = asyncio.create_task(world.service.orders.refresh(key))
    await gate.reached()
    await world.shop.set_status(order["id"], "completed", notify=False)
    await world.service.orders.refresh(key)
    gate.open()
    await slow
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "completed"
    assert world.about(MARKO.id, "призупинено") == []


async def test_webhook_that_arrives_while_we_read(world: World) -> None:
    order = await world.order(MARKO)
    await world.settle()
    await world.shop.set_status(order["id"], "on-hold")
    gate = world.shop.faults.pause_after("order")
    reading = asyncio.create_task(world.service.catalog.refresh_order())
    await gate.reached()
    await world.shop.set_status(order["id"], "completed")
    gate.open()
    await reading
    assert await world.sql("select count(*) from refresh") == 1, "the second hint must survive"
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "completed"


async def _availability(world: World) -> int:
    await world.put(IRYNA, 11)
    return int((await world.quote(IRYNA))["lines"][0]["available"])


# ------------------------------------------------------------------ after the money


async def test_problem_is_over_when_a_manager_puts_the_order_back(world: World) -> None:
    """The money came for an order the shop had cancelled. The manager decides to send the goods."""
    order = await card_order(world)
    asked = await world.telegram.ask_to_pay(MARKO, invoice(world, order))
    await world.shop.set_status(order["id"], "cancelled")
    await world.telegram.report_payment(MARKO, invoice(world, order), asked.charge_id)
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "attention"
    await world.shop.set_status(order["id"], "processing", notify=False)
    await world.service.catalog.scan()  # no webhook: found by the regular check
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"


async def test_staff_hears_about_an_order_the_shop_does_not_confirm(world: World) -> None:
    world.shop.faults.fail("place", *("down",) * 5)
    order = await world.order(MARKO)
    await world.service.watch_stuck()
    assert await world.sql("select count(*) from outbox") == 0, "it is too early to worry"
    await world.sql("update orders set created_at = now() - interval '11 minutes'")
    await world.service.watch_stuck()
    await world.service.watch_stuck()
    await world.settle()
    assert len(world.about(OWNER.id, "не підтверджує")) == 1
    for _ in range(5):
        await world.skip_waiting()
        await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"


async def test_second_process_finishes_the_order_and_the_first_one_wakes_up(world: World) -> None:
    """The first process held the order for longer than its lease. Its late answer is ignored."""
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    gate = world.shop.faults.pause_after("place")
    first = asyncio.create_task(
        world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod")
    )
    await gate.reached()
    await world.sql("update orders set work_until = now() - interval '1 second'")
    await world.skip_waiting()
    await world.settle()
    assert len(world.about(MARKO.id, "прийнято")) == 1
    gate.open()
    assert (await first).json()["stage"] == "processing"
    await world.settle()
    assert len(world.about(MARKO.id, "прийнято")) == 1
    assert len(world.shop.orders) == 1


async def test_order_that_telegram_cannot_charge_for_is_explained(world: World) -> None:
    await world.bind_staff_chat()
    world.shop.add(Goods(31, "Ґудзик", "10.00", 5))
    world.shop.shipping = [("local_pickup:2", "Самовивіз", "0.00")]
    await world.service.catalog.scan()
    order = await world.order(MARKO, 31, payment="card")
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "cancelled"
    assert len(world.about(MARKO.id, "Гроші не списано")) == 1
    assert len(world.about(STAFF_CHAT, "не може прийняти за нього оплату")) == 1
