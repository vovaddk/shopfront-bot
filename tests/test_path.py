"""The one path everything else grows from: product, cart, order, lost answer, status."""

from standins.telegram import Person
from tests.conftest import World

MARKO = Person(1001, "Марко")


async def test_from_product_to_status(world: World) -> None:
    found = (await world.call(MARKO, "GET", "/products?q=термос")).json()["items"]
    assert [item["name"] for item in found] == ["Термос"]

    await world.put(MARKO, 11)
    quote = await world.quote(MARKO)
    assert (quote["items_minor"], quote["total_minor"], quote["changes"]) == (64000, 72000, [])

    # The shop creates the order, but its answer never arrives. Twice, because aiohttp itself
    # repeats a PUT once when a kept-alive connection breaks.
    world.shop.faults.fail("place", "lost", "lost")
    placed = await world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod")
    order = placed.json()
    assert order["stage"] == "placing"
    assert len(world.shop.orders) == 1

    await world.skip_waiting()
    await world.settle()
    order = await world.look(MARKO, order["id"])
    assert order["stage"] == "processing"
    assert len(world.shop.orders) == 1, "the repeat must find the same order"
    assert world.shop.goods[11].stock == 0
    assert (await world.call(MARKO, "GET", "/cart")).json()["items"] == []

    chat = world.telegram.to(MARKO.id)
    assert len(chat) == 1
    assert order["number"] in chat[0].text
    assert "720\u00a0₴" in chat[0].text

    await world.shop.set_status(order["id"], "completed")
    payload = {"id": 1, "shopfront_key": order["id"]}
    for _ in range(3):  # WooCommerce may tell us more than once
        assert await world.shop.send_webhook("order", payload) == 200
    await world.settle()
    assert len(world.about(MARKO.id, "виконано")) == 1
    assert (await world.look(MARKO, order["id"]))["stage"] == "completed"
