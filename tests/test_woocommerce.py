"""What only a real WooCommerce can show: two processes at once, a process that dies half way,
rights of the key, taxes, webhooks."""

import asyncio
import base64
import urllib.error
import urllib.request
from typing import Any
from uuid import uuid4

import pytest

from shopfront.shop import NoAnswer, Refused, oauth_parameters
from standins.telegram import Person
from tests.conftest import World, open_world
from tests.labs import RealLab, payment, request_for

pytestmark = pytest.mark.woocommerce
MARKO = Person(1001, "Марко")


async def outcome(work: Any) -> str:
    try:
        return str((await work).status)
    except Refused as error:
        return error.code


# ------------------------------------------------------------------ two processes at once


async def test_two_buyers_and_one_last_piece(real: RealLab) -> None:
    async with real.second_door() as other:
        for _ in range(5):
            offer = await real.make("100.00", 1)
            before = await real.count_orders()
            request = await request_for(real, (offer, 1))
            results = await asyncio.gather(
                outcome(real.client.place(uuid4(), request)),
                outcome(other.place(uuid4(), request)),
            )
            assert sorted(results) == ["processing", "shopfront_out_of_stock"]
            assert await real.stock(offer) == 0
            assert await real.count_orders() == before + 1, "the refused order left no trace"


async def test_order_waits_for_the_one_that_holds_the_last_piece(real: RealLab) -> None:
    """The first order holds the goods, but its transaction is still open. The second one has to
    wait, and when it may go on, a new MariaDB undoes its transaction, because the data has changed
    since."""
    offer = await real.make("100.00", 1)
    request = await request_for(real, (offer, 1), payment="card")
    # WooCommerce writes this note right after the hold.
    paused = real.site.fault("woocommerce_order_note_added", "pause")
    async with real.second_door() as other:
        first = asyncio.create_task(outcome(real.client.place(uuid4(), request)))
        await appears(paused)
        second = asyncio.create_task(outcome(other.place(uuid4(), request)))
        await asyncio.sleep(1)
        assert not second.done()
        paused.unlink()
        assert await first == "pending"
        assert await second == "shopfront_out_of_stock"
    assert await real.do("orphans") == {"left": []}


async def test_order_that_was_overtaken_before_its_hold(real: RealLab) -> None:
    """The first order is written, but holds nothing yet. Whether the second one waits for it or
    overtakes it depends on the table the database starts with. Only one may get the last piece."""
    offer = await real.make("100.00", 1)
    before = await real.count_orders()
    request = await request_for(real, (offer, 1), payment="card")
    paused = real.site.fault("woocommerce_checkout_update_order_meta", "pause")
    async with real.second_door() as other:
        first = asyncio.create_task(outcome(real.client.place(uuid4(), request)))
        await appears(paused)
        second = asyncio.create_task(outcome(other.place(uuid4(), request)))
        await asyncio.wait({second}, timeout=1)
        paused.unlink()
        assert sorted([await first, await second]) == ["pending", "shopfront_out_of_stock"]
    assert await real.count_orders() == before + 1
    assert await real.do("orphans") == {"left": []}


@pytest.mark.parametrize(
    "hook",
    [
        "woocommerce_checkout_create_order",  # only the key is written
        "woocommerce_new_order",  # the order is written, its lines are not
        "woocommerce_checkout_update_order_meta",  # everything but the hold on the goods
    ],
)
async def test_database_undoes_the_transaction_half_way(real: RealLab, hook: str) -> None:
    offer = await real.make("100.00", 1)
    before = await real.count_orders()
    request = await request_for(real, (offer, 1), payment="card")
    undone = real.site.fault(hook, "undo")
    key = uuid4()
    order = await real.client.place(key, request)
    assert undone.exists()
    assert (order.status, order.revision) == ("pending", 1)
    assert await real.client.place(key, request) == order
    assert await real.count_orders() == before + 1
    assert await outcome(real.client.place(uuid4(), request)) == "shopfront_out_of_stock"
    assert await real.do("orphans") == {"left": []}


async def test_connection_breaks_and_a_repeat_overtakes(real: RealLab) -> None:
    """Losing the connection undoes the transaction and drops the lock. The repeat makes the order,
    and then the first request wakes up in the middle of its own."""
    offer = await real.make("100.00", 5)
    before = await real.count_orders()
    request = await request_for(real, (offer, 1))
    key = uuid4()
    paused = real.site.fault("woocommerce_checkout_update_order_meta", "lose")
    async with real.second_door() as other:
        first = asyncio.create_task(real.client.place(key, request))
        await appears(paused)
        order = await other.place(key, request)
        paused.unlink()
        with pytest.raises(NoAnswer):
            await first
    assert await real.client.place(key, request) == order
    assert await real.count_orders() == before + 1
    assert await real.stock(offer) == 4
    assert await real.do("orphans") == {"left": []}


async def test_accepted_order_keeps_the_last_piece_until_it_is_taken(real: RealLab) -> None:
    offer = await real.make("100.00", 1)
    request = await request_for(real, (offer, 1))
    paused = real.site.fault("woocommerce_order_status_processing", "pause", 1)
    async with real.second_door() as other:
        first = asyncio.create_task(outcome(real.client.place(uuid4(), request)))
        await appears(paused)
        assert await outcome(other.place(uuid4(), request)) == "shopfront_out_of_stock"
        paused.unlink()
        assert await first == "processing"
    assert await real.stock(offer) == 0


async def test_status_that_could_not_be_saved(real: RealLab) -> None:
    offer = await real.make("100.00", 5)
    request = await request_for(real, (offer, 1))
    key = uuid4()
    real.site.fault("woocommerce_cod_process_payment_order_status", "unsaved")
    with pytest.raises(NoAnswer):
        await real.client.place(key, request)
    order = await real.client.place(key, request)
    assert (order.status, order.revision) == ("processing", 2)
    assert await real.stock(offer) == 4


@pytest.mark.parametrize("way", ["cod", "card"])
async def test_cancellation_that_could_not_be_saved(real: RealLab, way: str) -> None:
    """WooCommerce gives the goods back even if the order itself was not saved as cancelled."""
    offer = await real.make("100.00", 5)
    key = uuid4()
    await real.client.place(key, await request_for(real, (offer, 1), payment=way))
    real.site.fault("woocommerce_before_order_object_save", "unsaved", 1)
    with pytest.raises(NoAnswer):
        await real.client.cancel(key, "buyer")
    assert (await real.client.cancel(key, "buyer")).status == "cancelled"
    assert await real.stock(offer) == 5


async def test_same_key_twice_at_once(real: RealLab) -> None:
    offer = await real.make("100.00", 5)
    before = await real.count_orders()
    request = await request_for(real, (offer, 1))
    key = uuid4()
    async with real.second_door() as other:
        first, second = await asyncio.gather(
            real.client.place(key, request), other.place(key, request)
        )
    assert first == second
    assert await real.count_orders() == before + 1
    assert await real.stock(offer) == 4


async def test_payment_and_cancellation_at_once(real: RealLab) -> None:
    for _ in range(3):
        offer = await real.make("100.00", 1)
        key = uuid4()
        order = await real.client.place(key, await request_for(real, (offer, 1), payment="card"))
        async with real.second_door() as other:
            results = await asyncio.gather(
                outcome(real.client.paid(key, payment(order))),
                outcome(other.cancel(key, "expired")),
            )
        final = await real.client.order(key)
        assert (final.status, *results) in [
            ("processing", "processing", "shopfront_not_cancellable"),
            ("cancelled", "shopfront_not_payable", "cancelled"),
        ]
        assert await real.stock(offer) == (0 if final.paid else 1)


# ------------------------------------------------------------------ a process that dies


@pytest.mark.parametrize(
    ("hook", "priority"),
    [
        ("woocommerce_checkout_update_order_meta", 1),  # inside the transaction
        ("woocommerce_cod_process_payment_order_status", 1),  # saved, not accepted yet
        ("woocommerce_order_status_pending_to_processing", 1),  # accepted, nothing else done
        ("woocommerce_order_status_processing", 1),  # before the goods are taken
        ("woocommerce_reduce_order_stock", 1),  # taken, but not marked as taken
        ("woocommerce_order_status_changed", 1),  # before the change is counted
        ("woocommerce_order_status_changed", 99),
    ],
)
async def test_process_dies_while_placing(real: RealLab, hook: str, priority: int) -> None:
    offer = await real.make("100.00", 5)
    before = await real.count_orders()
    request = await request_for(real, (offer, 2))
    key = uuid4()
    died = real.site.fault(hook, "die", priority)
    with pytest.raises(NoAnswer):
        await real.client.place(key, request)
    assert died.exists()
    order = await real.client.place(key, request)
    assert (order.status, order.revision, order.paid) == ("processing", 2, False)
    assert await real.stock(offer) == 3
    assert await real.count_orders() == before + 1
    # Nothing is held any more: somebody else can have all the rest.
    rest = await real.client.place(uuid4(), await request_for(real, (offer, 3)))
    assert rest.status == "processing"


@pytest.mark.parametrize(
    "hook",
    ["woocommerce_pre_payment_complete", "woocommerce_order_status_processing",
     "woocommerce_payment_complete"],
)  # fmt: skip
async def test_process_dies_while_the_payment_is_recorded(real: RealLab, hook: str) -> None:
    offer = await real.make("100.00", 5)
    key = uuid4()
    order = await real.client.place(key, await request_for(real, (offer, 1), payment="card"))
    real.site.fault(hook, "die")
    with pytest.raises(NoAnswer):
        await real.client.paid(key, payment(order))
    other = payment(order, "tx-2")
    assert await outcome(real.client.paid(key, other)) == "shopfront_already_paid"
    paid = await real.client.paid(key, payment(order))
    assert (paid.status, paid.revision, paid.paid) == ("processing", 2, True)
    assert await real.stock(offer) == 4


async def test_process_dies_while_cancelling(real: RealLab) -> None:
    offer = await real.make("100.00", 5)
    key = uuid4()
    await real.client.place(key, await request_for(real, (offer, 2)))
    real.site.fault("woocommerce_order_status_cancelled", "die")
    with pytest.raises(NoAnswer):
        await real.client.cancel(key, "buyer")
    assert (await real.client.cancel(key, "buyer")).status == "cancelled"
    assert await real.stock(offer) == 5


# ------------------------------------------------------------------ what an order looks like


async def test_order_for_the_manager(real: RealLab) -> None:
    offer = await real.make("100.00", 5, name="Кружка <b>синя</b> & біла")
    order = await real.client.place(uuid4(), await request_for(real, (offer, 2)))
    found = await real.order(order)
    assert found["name"] == "Марко Гай"
    assert (found["phone"], found["city"]) == ("+380 50 000 00 00", "Львів")
    assert (found["shipping"], found["note"]) == ("Нова пошта", "Подзвоніть")
    assert (found["method"], found["customer"], found["paid"]) == ("cod", 0, False)
    assert found["items"][0][1:] == [2, "200"]
    product = await real.client.product(offer)
    assert product is not None
    assert product.name == "Кружка синя & біла"


async def test_unexpected_money_is_told_once(real: RealLab) -> None:
    offer = await real.make("100.00", 5)
    key = uuid4()
    order = await real.client.place(key, await request_for(real, (offer, 1), payment="card"))
    await real.client.cancel(key, "expired")
    for _ in range(3):
        await outcome(real.client.paid(key, payment(order)))
    found = await real.order(order)
    assert len([note for note in found["notes"] if "did not expect" in note]) == 1
    assert found["title"] == "Card in Telegram"


async def test_unpaid_order_of_the_site_holds_its_goods(real: RealLab) -> None:
    offer = await real.make("100.00", 3)
    await real.do("site_order", offer=offer, quantity=2)
    product = await real.client.product(offer)
    assert product is not None
    assert product.offers[0].stock_left == 1


async def test_deleted_order(real: RealLab) -> None:
    offer = await real.make("100.00", 3)
    key = uuid4()
    request = await request_for(real, (offer, 1))
    order = await real.client.place(key, request)
    await real.do("delete_order", id=order.id)
    assert await outcome(real.client.order(key)) == "shopfront_no_order"
    assert await outcome(real.client.place(key, request)) == "shopfront_no_order"


async def test_order_in_the_trash(real: RealLab) -> None:
    offer = await real.make("100.00", 3)
    key = uuid4()
    order = await real.client.place(key, await request_for(real, (offer, 1)))
    await real.do("trash_order", id=order.id)
    seen = await real.client.order(key)
    assert (seen.status, seen.revision > order.revision) == ("trash", True)


async def test_taxes(real: RealLab) -> None:
    offer = await real.make("100.00", 5)
    await real.do("option", name="woocommerce_calc_taxes", value="yes")
    rate = (await real.do("tax", rate="20"))["id"]
    try:
        product = await real.client.product(offer)
        assert product is not None
        assert product.offers[0].price == "120.00", "the buyer sees what they will pay"
        request = await request_for(real, (offer, 2))
        assert request["expected_total"] == "320.00"
        order = await real.client.place(uuid4(), request)
        assert order.total == "320.00"
        assert float((await real.order(order))["tax"]) == 40
    finally:
        await real.do("untax", id=rate)
        await real.do("option", name="woocommerce_calc_taxes", value="no")


@pytest.mark.parametrize(("decimals", "price"), [("0", "250"), ("2", "250.5"), ("4", "250.5")])
async def test_shop_that_writes_prices_its_own_way(
    real: RealLab, clean_database: str, telegram: Any, decimals: str, price: str
) -> None:
    """The bot counts in kopiykas whatever the shop shows."""
    mug = await real.make(price, 5)
    await real.do("option", name="woocommerce_price_num_decimals", value=decimals)
    try:
        async with open_world(clean_database, telegram, real.same_access) as world:
            assert (await world.order(MARKO, mug))["stage"] == "processing"
            order = await world.order(MARKO, mug, payment="card")
            await buys(world, order)
            assert (await world.look(MARKO, order["id"]))["stage"] == "processing"
    finally:
        await real.do("option", name="woocommerce_price_num_decimals", value="2")


# ------------------------------------------------------------------ what is for sale


async def test_variations(real: RealLab) -> None:
    made = await real.do(
        "product",
        props={"name": "Шапка"},
        attributes={"Розмір": ["S", "L"], "Color": ["Red", "Blue"]},
        variants=[
            {
                "options": {"Розмір": "S", "Color": "Red"},
                "regular_price": "420",
                "sale_price": "400",
            },
            {"options": {"Розмір": "L", "Color": "Red"}, "regular_price": "450"},
            {"options": {"Розмір": "L", "Color": ""}, "regular_price": "450"},  # any colour
        ],
    )
    product = await real.client.product(made["id"])
    assert product is not None
    assert [offer.id for offer in product.offers] == made["offers"][:2]
    small, large = product.offers
    assert (small.price, small.regular_price, small.label) == ("400.00", "420.00", "S, Red")
    size, colour = product.attributes
    assert (size.name, [option["name"] for option in size.options]) == ("Розмір", ["S", "L"])
    assert [option["value"] for option in colour.options] == ["Red"], "nothing is blue"
    assert large.options == {size.key: "L", colour.key: "Red"}
    order = await real.client.place(uuid4(), await request_for(real, (large.id, 1)))
    assert order.total == "530.00"
    open_colour = await request_for(real, (made["offers"][2], 1))
    assert await outcome(real.client.place(uuid4(), open_colour)) == "shopfront_out_of_stock"


async def test_variations_that_share_one_pile(real: RealLab) -> None:
    made = await real.do(
        "product",
        props={"name": "Нитка", "manage_stock": True, "stock_quantity": 3},
        attributes={"Color": ["Red", "Blue"]},
        variants=[
            {"options": {"Color": "Red"}, "regular_price": "10"},
            {"options": {"Color": "Blue"}, "regular_price": "10"},
        ],
    )
    red, blue = made["offers"]
    request = await request_for(real, (red, 2), (blue, 2))
    assert await outcome(real.client.place(uuid4(), request)) == "shopfront_out_of_stock"
    await real.client.place(uuid4(), await request_for(real, (red, 2), (blue, 1)))
    assert await real.stock(made["id"]) == 0


@pytest.mark.parametrize(
    "props",
    [
        {"virtual": True},  # Telegram takes cards only for physical goods
        {"downloadable": True},
        {"status": "draft"},
        {"status": "private"},
        {"catalog_visibility": "hidden"},
        {"post_password": "secret"},
        {"regular_price": ""},
    ],
)
async def test_not_for_sale(real: RealLab, props: dict[str, Any]) -> None:
    offer = await real.make("100.00", 5, **props)
    assert await real.client.product(offer) is None
    request = await request_for(real, (offer, 1))
    assert await outcome(real.client.place(uuid4(), request)) == "shopfront_out_of_stock"


async def test_one_per_order(real: RealLab) -> None:
    offer = await real.make("100.00", 5, sold_individually=True)
    request = await request_for(real, (offer, 2))
    assert await outcome(real.client.place(uuid4(), request)) == "shopfront_out_of_stock"


# ------------------------------------------------------------------ the key


async def test_key_opens_nothing_else(real: RealLab) -> None:
    access = real.site.access

    def look(path: str, key: str, secret: str, *, https: bool = False) -> int:
        url = f"{real.site.urls[0]}/wp-json{path}"
        headers = {"Accept": "application/json"}
        if https:
            pair = base64.b64encode(f"{key}:{secret}".encode()).decode()
            headers |= {"X-Forwarded-Proto": "https", "Authorization": f"Basic {pair}"}
        elif key:
            from urllib.parse import urlencode

            url += "?" + urlencode(oauth_parameters("GET", url, {}, key, secret))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers)) as answer:
                return int(answer.status)
        except urllib.error.HTTPError as error:
            return error.code

    key, secret = access["key"], access["secret"]
    ours = "/wc-shopfront/v1/status"
    assert look(ours, key, secret) == 200
    assert look(ours, key, secret, https=True) == 200
    assert look(ours, key, "cs_wrong") == 401
    assert look(ours, "", "") == 401
    for path in ("orders", "customers", "products", "webhooks", "settings", "reports", "coupons"):
        assert look(f"/wc/v3/{path}", key, secret) in (401, 403), path
        assert look(f"/wc/v3/{path}", key, secret, https=True) in (401, 403), path


async def test_bad_requests_do_nothing(real: RealLab) -> None:
    offer = await real.make("100.00", 5)
    before = await real.count_orders()
    good = await request_for(real, (offer, 1))
    changes: list[dict[str, Any]] = [
        {"lines": []},
        {"lines": [{"offer_id": offer, "quantity": -1, "unit": "100.00"}]},
        {"payment": "free"},
        {"hold_minutes": 0},
        {"contact": "x"},
        {"contact": {"first_name": ["x"]}},
    ]
    for change in changes:
        with pytest.raises(NoAnswer, match="http 400"):
            await real.client.place(uuid4(), good | change)
    assert await outcome(real.client.place(uuid4(), good | {"shipping_id": "flat_rate:99"})) == (
        "shopfront_no_shipping"
    )
    assert await real.count_orders() == before


# ------------------------------------------------------------------ the whole way


async def drain(world: World, real: RealLab) -> None:
    await real.do("run_queue")
    await world.settle()


async def test_whole_way_with_webhooks(real: RealLab, clean_database: str, telegram: Any) -> None:
    mug = await real.make("250.00", 2, name="Кружка з їжаком")
    await real.do("forget_queue")
    async with open_world(clean_database, telegram, real.new_access) as world:
        await world.service.scan()
        found = (await world.call(MARKO, "GET", "/products?q=їжаком")).json()["items"]
        assert [item["name"] for item in found] == ["Кружка з їжаком"]

        # The process that placed the order dies before it can answer.
        real.site.fault("woocommerce_order_status_processing", "die")
        order = await world.order(MARKO, mug)
        assert order["stage"] == "placing"
        await world.skip_waiting()
        await world.settle()
        assert (await world.look(MARKO, order["id"]))["stage"] == "processing"
        assert await real.stock(mug) == 1

        # A manager works in the admin, and WooCommerce tells the bot about it.
        number = await world.sql("select shop_order_id from orders")
        await real.do("set_status", id=number, status="completed")
        await real.do("change", id=mug, props={"regular_price": "275"})
        await drain(world, real)
        assert len(world.about(MARKO.id, "виконано")) == 1
        product = (await world.call(MARKO, "GET", f"/products/{mug}")).json()
        assert (product["offers"][0]["price_minor"], product["offers"][0]["stock_left"]) == (
            27500,
            1,
        )

        # An order of the site is none of the bot's business.
        before = await world.sql("select count(*) from refresh")
        await real.do("site_order", offer=mug, quantity=1)
        await real.do("run_queue")
        rows = await world.rows("select kind from refresh")
        assert [row for row in rows if row["kind"] == "order"] == []
        assert before == 0
        await world.settle()

        # The product goes to the trash.
        await real.do("delete", id=mug, force=False)
        await drain(world, real)
        assert (await world.call(MARKO, "GET", f"/products/{mug}")).status_code == 404

        # The bot is away. WooCommerce gives up, the owner is told, and nothing is lost.
        world.shop_is_silent = True
        for price in range(300, 307):
            other = await real.make(str(price), 1)
            await real.do("run_queue")
        world.shop_is_silent = False
        assert not (await world.service.shop.status()).webhooks_ok
        await world.service.scan()
        await world.settle()
        assert len(world.about(900, "більше не надсилає сповіщень")) == 1
        assert (await world.call(MARKO, "GET", f"/products/{other}")).status_code == 200
        await real.do("webhooks_on")
        assert (await world.service.shop.status()).webhooks_ok


async def test_goods_deleted_for_good(real: RealLab, clean_database: str, telegram: Any) -> None:
    made = await real.do(
        "product",
        props={"name": "Шарф"},
        attributes={"Size": ["S", "L"]},
        variants=[{"options": {"Size": size}, "regular_price": "90"} for size in "SL"],
    )
    await real.do("forget_queue")
    path = f"/products/{made['id']}"
    async with open_world(clean_database, telegram, real.new_access) as world:
        assert len((await world.call(MARKO, "GET", path)).json()["offers"]) == 2
        await real.do("delete", id=made["offers"][0])
        await drain(world, real)
        assert len((await world.call(MARKO, "GET", path)).json()["offers"]) == 1
        await real.do("delete", id=made["id"])
        await drain(world, real)
        assert (await world.call(MARKO, "GET", path)).status_code == 404


async def test_card_from_the_buyer_to_the_shop(
    real: RealLab, clean_database: str, telegram: Any
) -> None:
    mug = await real.make("250.00", 1, name="Чайник")
    async with open_world(clean_database, telegram, real.same_access) as world:
        order = await world.order(MARKO, mug, payment="card")
        await buys(world, order)
        assert (await world.look(MARKO, order["id"]))["stage"] == "processing"
        found = (await real.orders())[0]
        assert (found["paid"], found["status"]) == (True, "processing")
        assert found["tx"]
        assert await real.stock(mug) == 0


async def test_last_removal_leaves_nothing(real: RealLab) -> None:
    """Runs last: the plugin is gone afterwards."""
    left = (await real.do("uninstall"))["left"]
    assert left in ([], {})
    with pytest.raises(NoAnswer):
        await real.client.status()


async def buys(world: World, order: dict[str, Any]) -> None:
    paying = asyncio.create_task(world.telegram.pay(MARKO, order["invoice_url"]))
    while not paying.done():
        await world.service.inbox.settle()
        await asyncio.sleep(0.02)
    await paying
    await world.settle()


async def appears(file: Any) -> None:
    async with asyncio.timeout(20):
        while not file.exists():
            await asyncio.sleep(0.02)
