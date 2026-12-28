"""A shop in memory that keeps the promises of the bridge plugin.

`tests/test_contract.py` runs the same checks against this and against the real plugin in a real
WooCommerce, so the two cannot drift apart unnoticed.
"""

import asyncio
import itertools
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from shopfront.shop import webhook_signature
from standins.faults import Faults, listen


@dataclass
class Goods:
    id: int
    name: str
    price: str
    stock: int | None = None
    product_id: int = 0
    options: dict[str, str] = field(default_factory=dict)
    label: str = ""
    regular: str = ""
    category: int = 1
    summary: str = ""
    description: str = ""
    photo: str = ""


class FakeShop:
    def __init__(self) -> None:
        self.faults = Faults()
        self.goods: dict[int, Goods] = {}
        self.orders: dict[str, dict[str, Any]] = {}
        self.shipping = [
            ("flat_rate:1", "Нова пошта", "80.00"),
            ("local_pickup:2", "Самовивіз", "0.00"),
        ]
        self.categories = ["Усе"]
        self.attributes: dict[str, str] = {}  # names to show
        self.requests: list[tuple[str, str]] = []
        self.webhook = ""
        self.webhook_secret = ""
        self.webhooks_ok = True
        self._ids = itertools.count(1001)
        self._lock = asyncio.Lock()
        self._runner: web.AppRunner | None = None
        self.url = ""

    def add(self, goods: Goods) -> Goods:
        goods.product_id = goods.product_id or goods.id
        self.goods[goods.id] = goods
        return goods

    async def start(self, port: int = 0) -> None:
        app = web.Application()
        app.router.add_route("*", "/wp-json/wc-shopfront/v1/{path:.*}", self._route)
        app.router.add_static("/photos", Path(__file__).with_name("photos"))
        self._runner, port = await listen(app, port)
        self.url = f"http://127.0.0.1:{port}"

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    # ------------------------------------------------------------ what a person does in the admin

    def order_for(self, number: str) -> dict[str, Any]:
        return next(order for order in self.orders.values() if order["number"] == number)

    async def set_status(self, key: str, status: str, *, notify: bool = True) -> None:
        self._change(self.orders[key], status)
        if notify:
            await self.send_webhook("order", {"id": self.orders[key]["id"], "shopfront_key": key})

    async def send_webhook(
        self, resource: str, payload: dict[str, Any], *, secret: str | None = None
    ) -> int:
        body = json.dumps(payload).encode()
        headers = {
            "Content-Type": "application/json",
            "X-WC-Webhook-Resource": resource,
            "X-WC-Webhook-Signature": webhook_signature(body, secret or self.webhook_secret),
        }
        async with (
            aiohttp.ClientSession() as http,
            http.post(self.webhook, data=body, headers=headers) as response,
        ):
            return response.status

    def _change(self, order: dict[str, Any], status: str) -> None:
        if order["status"] == status:
            return
        if status == "cancelled" and order["took_stock"]:
            for line in order["lines"]:
                self._take(line, -1)
            order["took_stock"] = False
        order["status"] = status
        order["revision"] += 1

    # ------------------------------------------------------------ the bridge

    async def _route(self, request: web.Request) -> web.StreamResponse:
        path = request.match_info["path"].strip("/")
        parts = path.split("/")
        name = parts[2] if len(parts) == 3 else parts[0]
        if name == "orders":
            name = "place" if request.method == "PUT" else "order"
        self.requests.append((request.method, path))
        body = await request.json() if request.can_read_body else {}

        async def work() -> web.Response:
            async with self._lock:
                return self._answer(name, parts, request, body)

        return await self.faults.serve(name, request, work)

    def _answer(
        self, name: str, parts: list[str], request: web.Request, body: dict[str, Any]
    ) -> web.Response:
        match name:
            case "status":
                return web.json_response(
                    {
                        "bridge": "stand-in",
                        "woocommerce": "none",
                        "name": "Комора",
                        "currency": "UAH",
                        "accepts_cod": True,
                        "webhooks_ok": self.webhooks_ok,
                    }
                )
            case "categories":
                known = [
                    {"id": i, "parent_id": 0, "name": name, "position": i}
                    for i, name in enumerate(self.categories, 1)
                ]
                return web.json_response({"categories": known})
            case "catalog" if len(parts) == 2:
                found = self._product(int(parts[1]))
                if found is None:
                    return _refuse(404, "shopfront_no_product")
                return web.json_response(found)
            case "catalog":
                after, limit = int(request.query["after"]), int(request.query["limit"])
                ids = sorted({g.product_id for g in self.goods.values() if g.product_id > after})
                page = [self._product(i) for i in ids[:limit]]
                more = ids[limit - 1] if len(ids) > limit else None
                return web.json_response({"products": page, "next_after": more})
            case "quote":
                return web.json_response(self._quote(body))
            case "place":
                return self._place(parts[1], body)
        order = self.orders.get(parts[1])
        if order is None:
            return _refuse(404, "shopfront_no_order")
        match name:
            case "hold":
                return self._hold(order, body)
            case "paid":
                return self._paid(order, body)
            case "cancel":
                return self._cancel(order)
        return _view(order)

    def _product(self, product_id: int) -> dict[str, Any] | None:
        offers = [g for g in self.goods.values() if g.product_id == product_id]
        if not offers:
            return None
        keys = sorted({key for offer in offers for key in offer.options})
        return {
            "id": product_id,
            "name": offers[0].name,
            "summary": offers[0].summary,
            "description": offers[0].description,
            "images": list(dict.fromkeys(filter(None, map(self._photo, offers)))),
            "attributes": [
                {
                    "key": key,
                    "name": self.attributes.get(key, key),
                    "options": [
                        {"value": v, "name": v}
                        for v in dict.fromkeys(o.options.get(key, "") for o in offers)
                    ],
                }
                for key in keys
            ],
            "category_ids": [offers[0].category],
            "position": 0,
            "offers": [
                {
                    "id": offer.id,
                    "options": offer.options or [],
                    "label": offer.label,
                    "price": offer.price,
                    "regular_price": offer.regular or offer.price,
                    "in_stock": self._free(offer) != 0,
                    "stock_left": self._free(offer),
                    "image": self._photo(offer),
                }
                for offer in offers
            ],
        }

    def _photo(self, goods: Goods) -> str | None:
        return f"{self.url}/photos/{goods.photo}.svg" if goods.photo else None

    def _free(self, goods: Goods, *, but: str = "") -> int | None:
        """Stock minus what unpaid orders hold right now."""
        if goods.stock is None:
            return None
        held = sum(
            line["quantity"]
            for order in self.orders.values()
            if order["key"] != but and order["status"] == "pending" and order["held"] > time.time()
            for line in order["lines"]
            if line["offer_id"] == goods.id
        )
        return max(0, goods.stock - held)

    def _quote(self, body: dict[str, Any], *, but: str = "") -> dict[str, Any]:
        lines, items = [], Decimal(0)
        for wanted in body["lines"]:
            goods = self.goods.get(wanted["offer_id"])
            free = self._free(goods, but=but) if goods else 0
            problem = None
            if goods is None:
                problem = "gone"
            elif free == 0:
                problem = "out_of_stock"
            elif free is not None and free < wanted["quantity"]:
                problem = "less_stock"
            total = Decimal(goods.price) * wanted["quantity"] if goods else Decimal(0)
            items += total
            lines.append(
                {
                    "offer_id": wanted["offer_id"],
                    "name": goods.name if goods else "",
                    "quantity": wanted["quantity"],
                    "available": free,
                    "unit": goods.price if goods else "0.00",
                    "total": f"{total:.2f}",
                    "problem": problem,
                }
            )
        known = {rate[0]: rate for rate in self.shipping}
        chosen = known.get(body.get("shipping_id") or "") or self.shipping[0]
        return {
            "currency": "UAH",
            "lines": lines,
            "shipping": [{"id": i, "label": label, "total": t} for i, label, t in self.shipping],
            "shipping_id": chosen[0],
            "items_total": f"{items:.2f}",
            "total": f"{items + Decimal(chosen[2]):.2f}",
        }

    def _place(self, key: str, body: dict[str, Any]) -> web.Response:
        if key in self.orders:
            same = self.orders[key]["request"] == body
            return _view(self.orders[key]) if same else _refuse(409, "shopfront_key_reused")
        now = self._quote(body)
        if any(line["problem"] for line in now["lines"]):
            return _refuse(409, "shopfront_out_of_stock", {"lines": now["lines"]})
        units = [line["unit"] for line in body["lines"]]
        if now["total"] != body["expected_total"] or units != [x["unit"] for x in now["lines"]]:
            return _refuse(409, "shopfront_price_changed", {"total": now["total"]})
        number = next(self._ids)
        order = self.orders[key] = {
            "id": number,
            "key": key,
            "number": str(number),
            "status": "pending",
            "revision": 1,
            "total": now["total"],
            "currency": "UAH",
            "paid": False,
            "lines": body["lines"],
            "request": body,
            "held": time.time() + body["hold_minutes"] * 60,
            "took_stock": False,
            "notes": [],
        }
        if body["payment"] == "cod":
            self._start(order)
        return _view(order)

    def _start(self, order: dict[str, Any]) -> None:
        for line in order["lines"]:
            self._take(line, 1)
        order["took_stock"] = True
        self._change(order, "processing")

    def _take(self, line: dict[str, Any], sign: int) -> None:
        goods = self.goods.get(line["offer_id"])
        if goods and goods.stock is not None:
            goods.stock -= sign * line["quantity"]

    def _hold(self, order: dict[str, Any], body: dict[str, Any]) -> web.Response:
        if order["status"] != "pending":
            return _refuse(409, "shopfront_not_payable")
        for line in order["lines"]:
            goods = self.goods.get(line["offer_id"])
            free = self._free(goods, but=order["key"]) if goods else 0
            if free is not None and free < line["quantity"]:
                return _refuse(409, "shopfront_out_of_stock")
        order["held"] = max(order["held"], time.time() + body["minutes"] * 60)
        return _view(order)

    def _paid(self, order: dict[str, Any], body: dict[str, Any]) -> web.Response:
        if order["paid"]:
            if order["transaction"] == body["transaction_id"]:
                return _view(order)
            return _refuse(409, "shopfront_already_paid")
        if order["status"] != "pending":
            order["notes"].append("paid after it was closed")
            return _refuse(409, "shopfront_not_payable")
        if (body["amount"], body["currency"]) != (order["total"], order["currency"]):
            return _refuse(409, "shopfront_wrong_amount")
        order["paid"], order["transaction"] = True, body["transaction_id"]
        self._start(order)
        return _view(order)

    def _cancel(self, order: dict[str, Any]) -> web.Response:
        if order["status"] == "cancelled":
            return _view(order)
        if order["paid"] or order["status"] not in ("pending", "on-hold", "processing"):
            return _refuse(409, "shopfront_not_cancellable")
        self._change(order, "cancelled")
        return _view(order)


def _view(order: dict[str, Any]) -> web.Response:
    keys = ("id", "key", "number", "status", "revision", "total", "currency", "paid")
    return web.json_response({key: order[key] for key in keys})


def _refuse(status: int, code: str, data: dict[str, Any] | None = None) -> web.Response:
    return web.json_response({"code": code, "message": code, "data": data or {}}, status=status)
