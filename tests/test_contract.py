"""The promises of the bridge, checked against the stand-in and against a real WooCommerce."""

from uuid import uuid4

import pytest

from shopfront.shop import Refused
from tests.labs import Lab, payment, request_for


async def refusal(work: object) -> str:
    with pytest.raises(Refused) as caught:
        await work  # type: ignore[misc]
    return caught.value.code


async def test_status(lab: Lab) -> None:
    status = await lab.client.status()
    assert (status.name, status.currency, status.accepts_cod) == ("Комора", "UAH", True)


async def test_catalogue_in_pages(lab: Lab) -> None:
    made = [await lab.make("10.00", 5) for _ in range(3)]
    seen, after = [], 0
    while True:
        page = await lab.client.catalog(after, 2)
        seen += [product.id for product in page.products]
        if page.next_after is None:
            break
        after = page.next_after
    assert seen == sorted(set(seen))
    assert set(made) <= set(seen)


async def test_one_product(lab: Lab) -> None:
    offer = await lab.make("250.00", 3)
    product = await lab.client.product(offer)
    assert product is not None
    found = product.offers[0]
    assert (found.id, found.price, found.in_stock, found.stock_left) == (offer, "250.00", True, 3)
    assert found.options == {}
    await lab.remove(offer)
    assert await lab.client.product(offer) is None


async def test_quote(lab: Lab) -> None:
    plenty, few, none, gone = [await lab.make("100.50", stock) for stock in (None, 2, 0, 5)]
    await lab.remove(gone)
    lines = [{"offer_id": offer, "quantity": 3} for offer in (plenty, few, none, gone)]
    contact = {
        "first_name": "A", "last_name": "B", "phone": "+380500000000",
        "city": "Львів", "address": "7", "note": "",
    }  # fmt: skip
    quote = await lab.client.quote({"lines": lines, "contact": contact, "shipping_id": None})
    assert [(line.problem, line.available) for line in quote.lines] == [
        (None, None),
        ("less_stock", 2),
        ("out_of_stock", 0),
        ("gone", 0),
    ]
    assert (quote.lines[0].unit, quote.lines[0].total) == ("100.50", "301.50")
    assert [(rate.label, rate.total) for rate in quote.shipping] == [
        ("Нова пошта", "80.00"),
        ("Самовивіз", "0.00"),
    ]


async def test_chosen_delivery_changes_the_total(lab: Lab) -> None:
    offer = await lab.make("100.00", 5)
    request = await request_for(lab, (offer, 2))
    assert request["expected_total"] == "280.00"
    ask = {key: request[key] for key in ("lines", "contact")}
    first = await lab.client.quote(ask | {"shipping_id": None})
    pickup = first.shipping[1].id
    quote = await lab.client.quote(ask | {"shipping_id": pickup})
    assert (quote.shipping_id, quote.items_total, quote.total) == (pickup, "200.00", "200.00")


async def test_cash_order_takes_the_goods_at_once(lab: Lab) -> None:
    offer = await lab.make("100.00", 5)
    before = await lab.count_orders()
    request = await request_for(lab, (offer, 2))
    key = uuid4()
    order = await lab.client.place(key, request)
    assert (order.key, order.status, order.revision) == (key, "processing", 2)
    assert (order.total, order.currency, order.paid) == ("280.00", "UAH", False)
    assert await lab.stock(offer) == 3

    again = await lab.client.place(key, dict(reversed(request.items())))
    assert again == order
    assert await lab.client.order(key) == order
    assert await lab.count_orders() == before + 1
    assert await lab.stock(offer) == 3


async def test_unpaid_card_order_holds_the_last_piece(lab: Lab) -> None:
    offer = await lab.make("100.00", 1)
    request = await request_for(lab, (offer, 1), payment="card")
    first, second = uuid4(), uuid4()
    order = await lab.client.place(first, request)
    assert (order.status, order.revision) == ("pending", 1)
    assert await lab.stock(offer) == 1, "held, but not sold yet"
    assert await refusal(lab.client.place(second, request)) == "shopfront_out_of_stock"
    assert await refusal(lab.client.order(second)) == "shopfront_no_order"

    await lab.client.cancel(first, "expired")
    assert (await lab.client.place(second, request)).status == "pending"


async def test_changed_price_is_refused(lab: Lab) -> None:
    offer = await lab.make("100.00", 5)
    before = await lab.count_orders()
    request = await request_for(lab, (offer, 1))
    await lab.reprice(offer, "120.00")
    assert await refusal(lab.client.place(uuid4(), request)) == "shopfront_price_changed"
    assert await lab.count_orders() == before


async def test_key_belongs_to_one_request(lab: Lab) -> None:
    offer = await lab.make("100.00", 5)
    key = uuid4()
    await lab.client.place(key, await request_for(lab, (offer, 1)))
    other = await request_for(lab, (offer, 2))
    assert await refusal(lab.client.place(key, other)) == "shopfront_key_reused"


async def test_payment(lab: Lab) -> None:
    offer = await lab.make("100.00", 2)
    key = uuid4()
    order = await lab.client.place(key, await request_for(lab, (offer, 1), payment="card"))
    for _ in range(3):
        assert (await lab.client.hold(key, 5)).status == "pending"
    wrong = payment(order, amount="1.00")
    assert await refusal(lab.client.paid(key, wrong)) == "shopfront_wrong_amount"

    paid = await lab.client.paid(key, payment(order))
    assert (paid.status, paid.revision, paid.paid) == ("processing", 2, True)
    assert await lab.client.paid(key, payment(order)) == paid
    assert await lab.stock(offer) == 1
    assert await refusal(lab.client.paid(key, payment(order, "tx-2"))) == "shopfront_already_paid"
    assert await refusal(lab.client.hold(key, 5)) == "shopfront_not_payable"
    assert await refusal(lab.client.cancel(key, "buyer")) == "shopfront_not_cancellable"


async def test_payment_for_a_cancelled_order(lab: Lab) -> None:
    offer = await lab.make("100.00", 1)
    key = uuid4()
    order = await lab.client.place(key, await request_for(lab, (offer, 1), payment="card"))
    await lab.client.cancel(key, "expired")
    for _ in range(2):
        assert await refusal(lab.client.paid(key, payment(order))) == "shopfront_not_payable"
    assert (await lab.client.order(key)).status == "cancelled"


async def test_cancelled_cash_order_returns_the_goods_once(lab: Lab) -> None:
    offer = await lab.make("100.00", 5)
    key = uuid4()
    await lab.client.place(key, await request_for(lab, (offer, 2)))
    cancelled = await lab.client.cancel(key, "buyer")
    assert (cancelled.status, cancelled.revision) == ("cancelled", 3)
    assert await lab.client.cancel(key, "buyer") == cancelled
    assert await lab.stock(offer) == 5


async def test_revision_grows_with_every_change(lab: Lab) -> None:
    offer = await lab.make("100.00", 5)
    key = uuid4()
    order = await lab.client.place(key, await request_for(lab, (offer, 1)))
    seen = [(order.status, order.revision)]
    for status in ("on-hold", "processing", "completed"):
        await lab.set_status(order, status)
        found = await lab.client.order(key)
        seen.append((found.status, found.revision))
    assert seen == [("processing", 2), ("on-hold", 3), ("processing", 4), ("completed", 5)]
    assert await refusal(lab.client.cancel(key, "buyer")) == "shopfront_not_cancellable"


async def test_deleted_product_cannot_be_paid_for(lab: Lab) -> None:
    offer = await lab.make("100.00", 5)
    key = uuid4()
    await lab.client.place(key, await request_for(lab, (offer, 1), payment="card"))
    await lab.remove(offer)
    assert await refusal(lab.client.hold(key, 5)) == "shopfront_out_of_stock"


@pytest.mark.parametrize("action", ["order", "hold", "paid", "cancel"])
async def test_unknown_order(lab: Lab, action: str) -> None:
    key = uuid4()
    work = {
        "order": lambda: lab.client.order(key),
        "hold": lambda: lab.client.hold(key, 5),
        "paid": lambda: lab.client.paid(
            key,
            {"transaction_id": "x", "telegram_charge_id": "x", "amount": "1", "currency": "UAH"},
        ),
        "cancel": lambda: lab.client.cancel(key, "buyer"),
    }
    assert await refusal(work[action]()) == "shopfront_no_order"
