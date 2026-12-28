"""One set of handles for two shops: the stand-in and a real WooCommerce."""

import asyncio
import itertools
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol
from uuid import UUID

from scripts.wordpress import Site
from shopfront.shop import HttpShop, OrderView
from standins.shop import FakeShop, Goods


class Lab(Protocol):
    client: HttpShop

    async def make(self, price: str, stock: int | None) -> int: ...
    async def reprice(self, offer: int, price: str) -> None: ...
    async def remove(self, offer: int) -> None: ...
    async def stock(self, offer: int) -> int | None: ...
    async def set_status(self, order: OrderView, status: str) -> None: ...
    async def count_orders(self) -> int: ...


class FakeLab:
    def __init__(self, shop: FakeShop, client: HttpShop) -> None:
        self._shop, self.client = shop, client
        self._ids = itertools.count(500)

    async def make(self, price: str, stock: int | None) -> int:
        goods = next(self._ids)
        self._shop.add(Goods(goods, f"Товар {goods}", price, stock))
        return goods

    async def reprice(self, offer: int, price: str) -> None:
        self._shop.goods[offer].price = price

    async def remove(self, offer: int) -> None:
        del self._shop.goods[offer]

    async def stock(self, offer: int) -> int | None:
        return self._shop.goods[offer].stock

    async def set_status(self, order: OrderView, status: str) -> None:
        await self._shop.set_status(str(order.key), status, notify=False)

    async def count_orders(self) -> int:
        return len(self._shop.orders)


class RealLab:
    def __init__(self, site: Site, client: HttpShop) -> None:
        self.site, self.client = site, client

    async def do(self, action: str, **values: Any) -> dict[str, Any]:
        # In a thread, because the shop may call the bot back while it works.
        return await asyncio.to_thread(self.site.do, action, **values)

    async def make(self, price: str, stock: int | None, **props: Any) -> int:
        counted = {} if stock is None else {"manage_stock": True, "stock_quantity": stock}
        props = {"name": "Товар", "regular_price": price} | counted | props
        return int((await self.do("product", props=props))["id"])

    async def reprice(self, offer: int, price: str) -> None:
        await self.do("change", id=offer, props={"regular_price": price})

    async def remove(self, offer: int) -> None:
        await self.do("delete", id=offer)

    async def stock(self, offer: int) -> int | None:
        found = (await self.do("stock", id=offer))["stock"]
        return None if found is None else int(found)

    async def set_status(self, order: OrderView, status: str) -> None:
        await self.do("set_status", id=order.id, status=status)

    async def orders(self) -> list[dict[str, Any]]:
        return list((await self.do("orders"))["orders"])

    async def order(self, order: OrderView) -> dict[str, Any]:
        return next(found for found in await self.orders() if found["id"] == order.id)

    async def count_orders(self) -> int:
        return len(await self.orders())

    async def new_access(self, address: str) -> dict[str, str]:
        """Give the bot a new key, and webhooks that go to its address."""
        found = await self.do("connect", address=address)
        self.site.access = {name: str(value) for name, value in found.items()}
        return await self.same_access(address)

    async def same_access(self, _: str) -> dict[str, str]:
        """Settings of a bot that uses the key the tests already have."""
        access = self.site.access
        return {
            "shop_url": self.site.urls[0],
            "shop_key": access["key"],
            "shop_secret": access["secret"],
            "webhook_secret": access["webhook_secret"],
        }

    @asynccontextmanager
    async def second_door(self) -> AsyncIterator[HttpShop]:
        """The same shop in another PHP process, for work at the same moment."""
        access = self.site.access
        async with HttpShop(self.site.urls[1], access["key"], access["secret"]) as client:
            yield client


async def request_for(
    lab: Lab, *lines: tuple[int, int], payment: str = "cod", **change: Any
) -> dict[str, Any]:
    """What the bot sends after the buyer agreed to today's quote."""
    contact = {
        "first_name": "Марко", "last_name": "Гай", "phone": "+380 50 000 00 00",
        "city": "Львів", "address": "Відділення 7", "note": "Подзвоніть",
    }  # fmt: skip
    wanted = [{"offer_id": offer, "quantity": quantity} for offer, quantity in lines]
    quote = await lab.client.quote({"lines": wanted, "contact": contact, "shipping_id": None})
    return {
        "lines": [
            line | {"unit": found.unit} for line, found in zip(wanted, quote.lines, strict=True)
        ],
        "contact": contact,
        "shipping_id": quote.shipping_id,
        "expected_total": quote.total,
        "currency": quote.currency,
        "payment": payment,
        "hold_minutes": 30,
    } | change


def payment(order: OrderView, transaction: str = "tx-1", **change: Any) -> dict[str, Any]:
    return {
        "transaction_id": f"{UUID(str(order.key)).hex}-{transaction}",
        "telegram_charge_id": "charge",
        "amount": order.total,
        "currency": order.currency,
    } | change
