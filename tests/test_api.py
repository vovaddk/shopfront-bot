"""The door: who gets in, and what they can see there."""

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode

import pytest
from pydantic import ValidationError

from shopfront.identity import NotAllowed, read_init_data
from standins.shop import Goods
from standins.telegram import Person, Telegram
from tests.conftest import CONTACT, World, settings_for

MARKO = Person(1001, "Марко")
IRYNA = Person(1002, "Ірина", "en")
TOKEN = "42:TEST-stand-in"


def signed(**options: Any) -> str:
    return Telegram().init_data(MARKO, **options)


def test_real_init_data_is_accepted() -> None:
    user = read_init_data(signed(), TOKEN, max_age=60)
    assert (user.id, user.first_name, user.language, user.can_message) == (
        1001,
        "Марко",
        "uk",
        False,
    )


def test_known_signature() -> None:
    """Computed by hand with `openssl dgst`, not with the code under test."""
    raw = (
        "auth_date=1700000000&query_id=AAE&user=%7B%22id%22%3A7%2C%22first_name%22%3A%22A%22%7D"
        "&hash=3a301c8cd3865b5b7bb61c6bbc87130286df296c26f4f1826a3ef92f56401045"
    )
    assert read_init_data(raw, "1:abc", max_age=60, now=1700000010).id == 7


def _changed(**fields: str) -> str:
    return urlencode(dict(parse_qsl(signed())) | fields)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "hash=",
        "hash=%D1%8F&auth_date=1",
        "no equals sign",
        "x" * 9000,
        signed(age=61),
        signed(age=-120),
        signed(user='{"id":0}'),
        signed(user='["id"]'),
        signed(user="{"),
        signed(user='{"id":5,"is_bot":true}'),
        signed(auth_date="soon"),
        _changed(user='{"id":900,"first_name":"Owner"}'),
        _changed(auth_date=str(int(time.time()) + 1)),
        signed() + "&user=%7B%22id%22%3A900%7D",
    ],
    ids=lambda raw: raw[:24] or "empty",
)
def test_bad_init_data(raw: str) -> None:
    with pytest.raises(NotAllowed):
        read_init_data(raw, TOKEN, max_age=60)


def test_init_data_for_another_bot() -> None:
    with pytest.raises(NotAllowed):
        read_init_data(signed(), "43:other", max_age=60)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/categories"),
        ("GET", "/products"),
        ("GET", "/products/12"),
        ("GET", "/cart"),
        ("PUT", "/cart/12"),
        ("PUT", "/preferences"),
        ("POST", "/quote"),
        ("POST", "/orders"),
        ("GET", "/orders"),
        ("GET", "/orders/00000000-0000-0000-0000-000000000000"),
        ("POST", "/orders/00000000-0000-0000-0000-000000000000/cancel"),
    ],
)
async def test_every_address_needs_a_session(world: World, method: str, path: str) -> None:
    bodies: dict[str, dict[str, Any]] = {
        "/cart/12": {"quantity": 1},
        "/quote": {"contact": CONTACT},
        "/orders": {"quote_id": "00000000-0000-0000-0000-000000000000", "payment": "cod"},
    }
    body = bodies.get(path, {})
    for headers in ({}, {"Authorization": "Bearer guess"}, {"Authorization": "tma x"}):
        answer = await world.http.request(method, f"/api{path}", json=body, headers=headers)
        assert answer.status_code == 401, (path, answer.text)


def test_that_list_is_complete(world_paths: set[tuple[str, str]]) -> None:
    listed = {
        (m, p.replace("12", "{}").replace("00000000-0000-0000-0000-000000000000", "{}"))
        for m, p in test_every_address_needs_a_session.pytestmark[0].args[1]  # type: ignore[attr-defined]
    }
    assert world_paths - listed == {("POST", "/session")}


@pytest.fixture
def world_paths() -> set[tuple[str, str]]:
    import re
    from pathlib import Path

    source = Path("src/shopfront/api.py").read_text(encoding="utf-8")
    return {
        (method.upper(), re.sub(r"\{\w+\}", "{}", path))
        for method, path in re.findall(r'@api\.(\w+)\("([^"]+)"\)', source)
    }


async def test_someone_elses_order_looks_like_no_order(world: World) -> None:
    order = await world.order(MARKO)
    theirs = await world.call(IRYNA, "GET", f"/orders/{order['id']}")
    missing = await world.call(IRYNA, "GET", "/orders/00000000-0000-0000-0000-000000000000")
    assert (theirs.status_code, theirs.json()) == (missing.status_code, missing.json())
    assert (await world.call(IRYNA, "POST", f"/orders/{order['id']}/cancel")).status_code == 404
    assert (await world.call(IRYNA, "GET", "/orders")).json() == {"items": []}


async def test_someone_elses_quote(world: World) -> None:
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    await world.put(IRYNA, 12)
    answer = await world.call(IRYNA, "POST", "/orders", quote_id=quote["id"], payment="cod")
    assert answer.status_code == 404
    order = await world.order(MARKO)
    used = await world.sql("select quote_id from orders where id = $1", order["id"])
    stolen = await world.call(IRYNA, "POST", "/orders", quote_id=str(used), payment="cod")
    assert stolen.status_code == 404


async def test_price_from_the_browser_is_not_even_accepted(world: World) -> None:
    answer = await world.call(MARKO, "PUT", "/cart/12", quantity=1, price_minor=1)
    assert answer.status_code == 422
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    answer = await world.call(
        MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod", total_minor=1
    )
    assert answer.status_code == 422


async def test_problem_with_a_field_does_not_echo_it(world: World) -> None:
    contact = CONTACT | {"phone": "call me 0500000000 maybe"}
    answer = await world.call(MARKO, "POST", "/quote", contact=contact)
    assert answer.json() == {"code": "invalid", "fields": ["contact.phone"]}


async def test_app_opened_before_the_shop_has_answered(world: World) -> None:
    known = await world.sql("select value from settings where key = 'shop'")
    await world.sql("delete from settings where key = 'shop'")
    body = {"init_data": world.telegram.init_data(MARKO)}
    answer = await world.http.post("/api/session", json=body)
    assert (answer.status_code, answer.json()) == (503, {"code": "not_ready"})
    assert await world.sql("select count(*) from sessions") == 0
    answer = await world.http.post("/api/session", json={"init_data": "hash=1"})
    assert answer.status_code == 401
    await world.service.catalog.scan()
    assert await world.sql("select value from settings where key = 'shop'") == known
    await world.enter(MARKO)


async def test_expired_session(world: World) -> None:
    await world.enter(MARKO)
    await world.sql("update sessions set expires_at = now()")
    assert (await world.call(MARKO, "GET", "/cart")).status_code == 401


async def test_personal_data_is_erased_when_the_shop_has_the_order(world: World) -> None:
    await world.order(MARKO)
    assert await world.sql("select request from orders") is None
    dump = json.dumps(
        [
            await world.rows(f"select row_to_json(t)::text as j from {table} t")  # noqa: S608
            for table in ("orders", "quotes", "outbox", "inbox", "journal")
        ],
        ensure_ascii=False,
    )
    assert "Гай" not in dump
    assert "+380" not in dump


# ------------------------------------------------------------------ webhooks


async def test_telegram_webhook_needs_the_secret(world: World) -> None:
    update = {"update_id": 5}
    for headers in ({}, {"X-Telegram-Bot-Api-Secret-Token": "wrong"}):
        answer = await world.http.post("/hooks/telegram", json=update, headers=headers)
        assert answer.status_code == 401
    assert await world.sql("select count(*) from inbox") == 0


async def test_shop_webhook_needs_the_signature(world: World) -> None:
    assert await world.shop.send_webhook("product", {"id": 12}, secret="wrong") == 401
    assert (await world.http.post("/hooks/shop", content=b'{"id":12}')).status_code == 401
    assert await world.sql("select count(*) from refresh") == 0
    assert await world.shop.send_webhook("product", {"id": 12}) == 200
    assert await world.sql("select count(*) from refresh") == 1


async def test_first_ping_of_a_new_webhook(world: World) -> None:
    answer = await world.http.post("/hooks/shop", content=b"webhook_id=5")
    assert answer.status_code == 200
    assert await world.sql("select count(*) from refresh") == 0


async def test_order_of_the_website_is_ignored(world: World) -> None:
    for payload in ({"id": 7}, {"id": 7, "shopfront_key": "x"}):
        assert await world.shop.send_webhook("order", payload) == 200
    assert await world.sql("select count(*) from refresh") == 0


async def test_huge_body_for_the_mini_app(world: World) -> None:
    answer = await world.http.post("/api/session", json={"init_data": "x" * 2_000_000})
    assert answer.status_code == 413


async def test_huge_body(world: World) -> None:
    answer = await world.http.post("/hooks/shop", content=b"x" * 1_100_000)
    assert answer.status_code == 413


# ------------------------------------------------------------------ the catalogue


async def names(world: World, query: str = "") -> list[str]:
    found = await world.call(MARKO, "GET", f"/products{query}")
    return [item["name"] for item in found.json()["items"]]


async def test_webhook_updates_a_price(world: World) -> None:
    world.shop.goods[12].price = "199.50"
    await world.shop.send_webhook("product", {"id": 12})
    await world.settle()
    offer = (await world.call(MARKO, "GET", "/products/12")).json()["offers"][0]
    assert offer["price_minor"] == 19950


async def test_scan_catches_what_the_webhooks_missed(world: World) -> None:
    del world.shop.goods[12]
    world.shop.add(Goods(30, "Плед", "900.00"))
    order = await world.order(MARKO, 21)
    await world.shop.set_status(order["id"], "completed", notify=False)
    await world.service.catalog.scan()
    await world.settle()
    assert await names(world) == ["Термос", "Шапка", "Плед"]
    assert (await world.look(MARKO, order["id"]))["stage"] == "completed"


async def test_scan_that_met_a_webhook_is_repeated_soon(world: World) -> None:
    """At the start both begin at once. A skipped scan would leave the shop empty for hours."""
    gate = world.shop.faults.pause_before("catalog")
    await world.sql("insert into refresh (kind, ref) values ('product', '12')")
    reading = asyncio.create_task(world.service.catalog.refresh_product())
    await gate.reached()
    assert await world.service.scan() is True
    gate.open()
    await reading
    assert await world.service.scan() is False


async def test_scan_that_breaks_half_way_deletes_nothing(world: World) -> None:
    for number in range(100, 160):
        world.shop.add(Goods(number, f"Товар {number}", "10.00"))
    await world.service.catalog.scan()
    before = await world.sql("select count(*) from products")
    world.shop.goods = {k: v for k, v in world.shop.goods.items() if k > 12}
    gate = world.shop.faults.pause_before("status")
    import asyncio

    scanning = asyncio.create_task(world.service.catalog.scan())
    await gate.reached()
    gate.open()
    page = world.shop.faults.pause_after("catalog")
    await page.reached()
    world.shop.faults.fail("catalog", "500")
    page.open()
    from shopfront.shop import NoAnswer

    with pytest.raises(NoAnswer):
        await scanning
    assert await world.sql("select count(*) from products") == before


async def test_product_published_while_the_scan_runs(world: World) -> None:
    """The list was read before it appeared, and its webhook was handled before the end."""
    gate = world.shop.faults.pause_after("catalog")
    scan = asyncio.create_task(world.service.catalog.scan())
    await gate.reached()
    world.shop.add(Goods(77, "Новинка", "50.00"))
    await world.shop.send_webhook("product", {"id": 77})
    gate.open()
    await scan
    await world.settle()
    assert (await world.call(MARKO, "GET", "/products/77")).status_code == 200


async def test_shop_without_the_plugin_does_not_empty_the_catalogue(world: World) -> None:
    """WordPress answers 404 for an unknown route. That is not "the product is gone"."""
    world.service.shop._base += "/nowhere"  # type: ignore[attr-defined]
    await world.shop.send_webhook("product", {"id": 12})
    await world.settle()
    assert "Кружка" in await names(world)


async def test_search_and_categories(world: World) -> None:
    assert await names(world, "?q=ШАП") == ["Шапка"]
    assert await names(world, "?q=%25") == []
    assert await names(world, "?q=_") == []
    assert await names(world, "?category=1") == ["Термос", "Кружка", "Шапка"]
    assert await names(world, "?category=2") == []


async def test_goods_of_a_subcategory_are_found_through_its_parent(world: World) -> None:
    await world.sql("insert into categories values (5, 0, 'Кухня', 0), (6, 5, 'Горнятка', 0)")
    await world.sql("insert into categories values (7, 0, 'Порожня', 0)")
    await world.sql("update products set category_ids = '{6}' where id = 12")
    names = [one["name"] for one in (await world.call(MARKO, "GET", "/categories")).json()]
    assert {"Кухня", "Горнятка"} <= set(names)
    assert "Порожня" not in names
    for category in (5, 6):
        found = (await world.call(MARKO, "GET", f"/products?category={category}")).json()["items"]
        assert [item["id"] for item in found] == [12]


async def test_order_for_nothing(world: World, caplog: pytest.LogCaptureFixture) -> None:
    world.shop.add(Goods(78, "Листівка", "0.00"))
    world.shop.shipping = [("local_pickup:2", "Самовивіз", "0.00")]
    await world.service.catalog.scan()
    await world.put(MARKO, 78)
    answer = await world.call(MARKO, "POST", "/quote", contact=CONTACT)
    assert (answer.status_code, answer.json()["code"]) == (409, "nothing_to_pay")
    assert CONTACT["phone"] not in caplog.text


async def test_unexpected_error_says_nothing_personal(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await world.put(MARKO, 12)

    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"row contains {CONTACT['phone']}")

    monkeypatch.setattr(world.service.orders, "quote", broken)
    answer = await world.call(MARKO, "POST", "/quote", contact=CONTACT)
    assert (answer.status_code, answer.json()) == (500, {"code": "broken"})
    assert "RuntimeError" in caplog.text
    assert CONTACT["phone"] not in caplog.text


async def test_buyer_who_asks_for_prices_without_a_pause(world: World) -> None:
    await world.put(MARKO, 12)
    answers = [await world.call(MARKO, "POST", "/quote", contact=CONTACT) for _ in range(21)]
    assert [answer.status_code for answer in answers] == [200] * 20 + [429]


async def test_buyer_who_collects_unpaid_orders(world: World) -> None:
    for _ in range(3):
        await world.order(MARKO, payment="card")
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    body = {"quote_id": quote["id"]}
    refused = await world.call(MARKO, "POST", "/orders", **body, payment="card")
    assert refused.json()["code"] == "too_many_orders"
    assert (await world.call(MARKO, "POST", "/orders", **body, payment="cod")).status_code == 200


async def test_pages(world: World) -> None:
    for number in range(100, 130):
        world.shop.add(Goods(number, f"Товар {number}", "10.00"))
    await world.service.catalog.scan()
    first = (await world.call(MARKO, "GET", "/products")).json()
    second = (await world.call(MARKO, "GET", f"/products?offset={first['next_offset']}")).json()
    assert (len(first["items"]), len(second["items"]), second["next_offset"]) == (24, 9, None)


async def test_quote_explains_what_is_missing(world: World) -> None:
    await world.put(MARKO, 12, 5)
    await world.put(MARKO, 21)
    world.shop.goods[12].stock = 2
    del world.shop.goods[21]
    quote = await world.quote(MARKO)
    assert quote["id"] is None, "nothing to confirm"
    assert [(c["kind"], c["available"]) for c in quote["changes"]] == [
        ("less_stock", 2),
        ("gone", 0),
    ]


async def test_webhooks_switched_off_by_woocommerce(world: World) -> None:
    await world.service.scan()
    world.shop.webhooks_ok = False
    await world.service.scan()
    await world.service.scan()
    await world.settle()
    assert len(world.about(900, "більше не надсилає сповіщень")) == 1


# ------------------------------------------------------------------ secrets


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"shop_url": "http://shop.example"}, "https"),
        ({"shop_url": "https://user:pass@shop.example"}, "plain address"),
        ({"public_url": "ftp://bot.example"}, "https"),
        ({"telegram_secret": "short"}, "24"),
        ({"telegram_secret": "with a space, twenty four letters"}, "letters"),
        ({"webhook_secret": "telegram-secret-for-tests"}, "differ"),
        ({"owner_ids": ""}, "1 item"),
    ],
)
def test_settings_that_are_refused(change: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        settings_for(
            "postgresql://x/y", "http://127.0.0.1:1", **({"shop_url": "https://s.example"} | change)
        )


async def test_secrets_stay_out_of_the_log(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    world.shop.faults.fail("place", "lost", "lost", "500")
    world.shop.faults.fail("quote", "500")
    world.telegram.faults.fail("sendMessage", "lost", "500", "down")
    await world.put(MARKO, 12)
    await world.call(MARKO, "POST", "/quote", contact=CONTACT)
    await world.order(MARKO)
    for _ in range(4):
        await world.skip_waiting()
        await world.settle()
    assert "ask again" in caplog.text
    for secret in (TOKEN, "cs_test", "shop-secret", "telegram-secret", "1:TEST", "+380", "Гай"):
        assert secret not in caplog.text, secret
        assert secret not in repr(world.service.settings)


async def test_oauth_only_for_local_http(world: World) -> None:
    from shopfront.shop import HttpShop, oauth_parameters

    signed_query = oauth_parameters("GET", "http://127.0.0.1/x", {"a": "б в"}, "ck_1", "cs_1")
    assert "cs_1" not in json.dumps(signed_query)
    assert HttpShop("https://shop.example", "a", "b")._https


# ------------------------------------------------------------------ the Mini App's files


async def test_pages_cannot_leave_their_folder(
    world: World, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "dist" / "assets").mkdir(parents=True)
    (tmp_path / "dist" / "index.html").write_text("<p>app")
    (tmp_path / "dist" / "assets" / "a.js").write_text("1")
    (tmp_path / "secret.txt").write_text("secret")
    monkeypatch.setenv("SHOPFRONT_APP_DIR", str(tmp_path / "dist"))
    import httpx

    transport = httpx.ASGITransport(app=world.service.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bot") as http:
        page = await http.get("/app/")
        assert page.text == "<p>app"
        assert "frame-ancestors https://web.telegram.org" in page.headers["content-security-policy"]
        assert "immutable" in (await http.get("/app/assets/a.js")).headers["cache-control"]
        for path in ("/app/..%2fsecret.txt", "/app/%2e%2e/secret.txt", "/app/..%5csecret.txt"):
            assert "secret" not in (await http.get(path)).text


async def test_one_impossible_product_does_not_stop_the_others(world: World) -> None:
    world.shop.add(Goods(13, "Безмежні свічки", "10.00", stock=9_999_999_999))
    world.shop.add(Goods(14, "Зіпсована назва\x00", "10.00", stock=1))
    world.shop.add(Goods(15, "Рушник", "10.00", stock=1))
    await world.service.scan()
    found = {row["id"] for row in await world.rows("select id from products")}
    assert {13, 15} <= found
    assert 14 not in found
    # The same through a webhook, with another product waiting behind it.
    world.shop.goods[15].price = "11.00"
    await world.shop.send_webhook("product", {"id": 14})
    await world.shop.send_webhook("product", {"id": 15})
    await world.settle()
    assert await world.sql("select price_minor from offers where id = 15") == 1100
