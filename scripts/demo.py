"""The whole product without Telegram and WooCommerce: `python -m scripts.demo`.

Starts the real service next to a stand-in Telegram and a shop in memory, and one page that shows
the buyer's phone, the buyer's chat and the managers' group. The browser tests use the same page.
Needs PostgreSQL; the database `shopfront_demo` is created again at every start.
"""

import argparse
import asyncio
import contextlib
import json
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp
import asyncpg
from aiohttp import web

from shopfront.cli import _run
from shopfront.config import Settings
from standins.faults import listen
from standins.shop import FakeShop, Goods
from standins.telegram import Person, Sent, Telegram

HERE = Path(__file__).parent.parent / "standins"
SCRIPT = b"https://telegram.org/js/telegram-web-app.js?65"
OWNER = Person(900, "Оксана")
STAFF_CHAT = -100500
SECRET = "not-a-secret-only-for-the-demo"  # noqa: S105

type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def fill(shop: FakeShop) -> None:
    shop.categories = ["Комора", "Кухня", "Дім", "Одяг"]
    shop.attributes = {"size": "Розмір", "colour": "Колір", "weight": "Вага"}
    pantry, kitchen, home, wear = 1, 2, 3, 4
    for goods in (
        Goods(
            101, "Мед липовий, 500 г", "285.00", 14, category=pantry, photo="honey",
            summary="З пасіки під Косовом, збір цього літа.",
            description="Світлий, із легкою гірчинкою. З часом кристалізується: це нормально."
            " Щоб знову став рідким, поставте банку в теплу воду.",
        ),
        Goods(
            111, "Карпатський чай", "96.00", 30, 110, {"weight": "50 г"}, "50 г",
            category=pantry, photo="tea", summary="Чебрець, материнка, липа й сушена малина.",
        ),
        Goods(112, "Карпатський чай", "174.50", 12, 110, {"weight": "100 г"}, "100 г",
              category=pantry, photo="tea"),
        Goods(121, "Термос «Говерла», 1 л", "890.00", 6, 120,
              {"colour": "Зелений"}, "Зелений", "1150.00", kitchen, photo="thermos-green",
              summary="Тримає чай гарячим від світанку до вечері.",
              description="Сталева колба, кришка править за горнятко. Можна мити в посудомийці"
              " без кришки."),
        Goods(122, "Термос «Говерла», 1 л", "890.00", 0, 120,
              {"colour": "Червоний"}, "Червоний", "1150.00", kitchen, photo="thermos-red"),
        Goods(123, "Термос «Говерла», 1 л", "890.00", 2, 120,
              {"colour": "Синій"}, "Синій", "1150.00", kitchen, photo="thermos-blue"),
        Goods(131, "Горня з їжаком", "320.00", 3, category=kitchen, photo="mug",
              summary="Глина, ручний розпис. Кожен їжак трохи інший.", description="300 мл."),
        Goods(141, "Свічка з вощини", "145.00", 1, category=home, photo="candle",
              summary="Горить близько восьми годин і пахне медом."),
        Goods(151, "Сливове варення, 300 г", "138.00", 20, category=pantry, photo="jam",
              regular="165.00", summary="Сливи, цукор, трохи кориці. Більше нічого."),
        Goods(161, "Дошка для хліба", "540.00", 5, category=kitchen, photo="board",
              summary="Ясен, просочений лляною олією."),
        Goods(171, "Лляний рушник", "260.00", 9, 170, {"colour": "Льон"}, "Льон",
              category=home, photo="towel-linen", summary="50 × 70 см, м’якшає з кожним пранням."),
        Goods(172, "Лляний рушник", "290.00", 7, 170, {"colour": "Індиго"}, "Індиго",
              category=home, photo="towel-indigo"),
        *(
            Goods(181 + n, "Шапка «Бубон»", "480.00", stock, 180,
                  {"size": size, "colour": colour}, f"{size}, {colour.lower()}",
                  category=wear, photo=photo, summary="Груба мериносова пряжа, в’яжемо вручну.")
            for n, (size, colour, stock, photo) in enumerate(
                (
                    ("S", "Червоний", 2, "hat-red"),
                    ("S", "Сірий", 4, "hat-grey"),
                    ("L", "Червоний", 0, "hat-red"),
                    ("L", "Сірий", 1, "hat-grey"),
                )
            )
        ),
        Goods(191, "Копчена сіль, 250 г", "89.50", None, category=pantry, photo="salt",
              summary="Коптиться дві доби над вільховою тріскою."),
        Goods(195, "Плетений кошик", "750.00", 0, category=home, photo="basket",
              summary="Верба, плетіння вручну."),
    ):  # fmt: skip
        shop.add(goods)


class Stage:
    """The page around the service."""

    def __init__(self, telegram: Telegram, shop: FakeShop, bot: str) -> None:
        self.telegram, self.shop, self.bot = telegram, shop, bot
        self.people = {1001: Person(1001, "Марко"), OWNER.id: OWNER}
        self.said: list[tuple[int, Sent]] = []
        self.http: aiohttp.ClientSession | None = None

    def app(self) -> web.Application:
        app = web.Application()
        routes: list[tuple[str, str, Handler]] = [
            ("GET", "/", self.page),
            ("GET", "/demo/enter/{id}", self.enter),
            ("GET", "/demo/telegram-web-app.js", self.script),
            ("GET", "/demo/invoice/{slug}", self.invoice),
            ("POST", "/demo/pay/{slug}", self.pay),
            ("GET", "/demo/chats", self.chats),
            ("POST", "/demo/say", self.say),
            ("POST", "/demo/press", self.press),
            ("POST", "/demo/shop", self.change_shop),
            ("*", "/{path:(app|api)/.*}", self.forward),
        ]
        for method, path, handler in routes:
            app.router.add_route(method, path, handler)
        return app

    async def page(self, _: web.Request) -> web.StreamResponse:
        return web.FileResponse(HERE / "demo.html")

    def buyer(self, request: web.Request) -> Person:
        return self.people[int(request.cookies.get("buyer", "1001"))]

    async def enter(self, request: web.Request) -> web.StreamResponse:
        """Become a buyer: `/demo/enter/5?name=Ivan&language=en&dark=1&to=?screen=cart`."""
        buyer = int(request.match_info["id"])
        query = request.query
        if buyer not in self.people or "name" in query:
            name, language = query.get("name", "Марко"), query.get("language", "uk")
            self.people[buyer] = Person(buyer, name, language)
        answer = web.HTTPFound("/app/" + query.get("to", ""))
        answer.set_cookie("buyer", str(buyer))
        answer.set_cookie("dark", query.get("dark", ""))
        answer.set_cookie("telegram", query.get("version", "9.5"))
        return answer

    async def script(self, request: web.Request) -> web.StreamResponse:
        setup = {
            "initData": self.telegram.init_data(self.buyer(request)),
            "dark": bool(request.cookies.get("dark")),
            "version": request.cookies.get("telegram", "9.5"),
        }
        code = (HERE / "telegram-web-app.js").read_text(encoding="utf-8")
        return web.Response(
            text=f"const SETUP = {json.dumps(setup)}\n{code}",
            content_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )

    async def invoice(self, request: web.Request) -> web.StreamResponse:
        found = self.telegram.invoices[request.match_info["slug"]]
        total = sum(price["amount"] for price in found["prices"]) / 100
        return web.json_response(
            {"title": found["title"], "total": f"{total:.2f} {found['currency']}"}
        )

    async def pay(self, request: web.Request) -> web.StreamResponse:
        answer = await self.telegram.pay(self.buyer(request), request.match_info["slug"])
        return web.json_response({"approved": answer.approved, "error": answer.error})

    async def chats(self, request: web.Request) -> web.StreamResponse:
        def shown(chat: int) -> list[dict[str, Any]]:
            mine = [(m, True) for c, m in self.said if c == chat]
            found = [*mine, *((m, False) for m in self.telegram.to(chat))]
            return [
                {"id": m.message_id, "text": m.text, "buttons": m.buttons, "mine": own}
                for m, own in sorted(found, key=lambda pair: pair[0].message_id)
            ]

        return web.json_response(
            {"buyer": shown(self.buyer(request).id), "staff": shown(STAFF_CHAT)}
        )

    def speaker(self, request: web.Request, who: str) -> tuple[Person, int]:
        if who == "staff":
            return OWNER, STAFF_CHAT
        person = self.buyer(request)
        return person, person.id

    async def say(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        person, chat = self.speaker(request, body["who"])
        reply = next((m for m in self.telegram.to(chat) if m.message_id == body["reply_to"]), None)
        update = await self.telegram.say(
            person, body["text"], chat=chat if chat < 0 else None, reply_to=reply
        )
        number = update["message"]["message_id"]
        self.said.append((chat, Sent(chat, number, body["text"], [], None)))
        return web.json_response({})

    async def press(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        person, chat = self.speaker(request, body["who"])
        message = next(m for m in self.telegram.to(chat) if m.message_id == body["id"])
        await self.telegram.press(person, message, body["data"])
        return web.json_response({})

    async def change_shop(self, request: web.Request) -> web.StreamResponse:
        """What a browser test needs from the shop: new goods, a new price, a silent hour."""
        body = await request.json()
        if goods := body.get("goods"):
            found = self.shop.add(Goods(**goods))
            await self.shop.send_webhook("product", {"id": found.product_id})
        if order := body.get("order"):
            key = self.shop.order_for(order["number"])["key"]
            await self.shop.set_status(key, order["status"])
        for name, faults in body.get("faults", {}).items():
            self.shop.faults.fail(name, *faults)
        return web.json_response({"orders": len(self.shop.orders)})

    async def forward(self, request: web.Request) -> web.StreamResponse:
        assert self.http is not None
        async with self.http.request(
            request.method,
            self.bot + request.path_qs,
            data=await request.read(),
            headers={
                name: request.headers[name]
                for name in ("Authorization", "Content-Type")
                if name in request.headers
            },
        ) as answer:
            body = await answer.read()
            kept = ("Content-Type", "Content-Security-Policy", "Cache-Control")
            headers = {name: answer.headers[name] for name in kept if name in answer.headers}
        if SCRIPT in body:
            body = body.replace(SCRIPT, b"/demo/telegram-web-app.js")
        # The page of the demo shows the app in a frame, as Telegram's web client does.
        if policy := headers.get("Content-Security-Policy"):
            headers["Content-Security-Policy"] = policy.replace(
                "frame-ancestors", "frame-ancestors 'self'"
            )
        return web.Response(status=answer.status, body=body, headers=headers)


async def _fresh_database(admin_url: str, name: str) -> str:
    conn = await asyncpg.connect(admin_url)
    try:
        await conn.execute(f'drop database if exists "{name}" with (force)')
        await conn.execute(f'create database "{name}"')
    finally:
        await conn.close()
    return admin_url.rpartition("/")[0] + "/" + name


async def _free_port() -> int:
    runner, port = await listen(web.Application())
    await runner.cleanup()
    return port


async def run(admin_url: str, port: int) -> None:
    telegram, shop = Telegram(), FakeShop()
    fill(shop)
    await telegram.start()
    await shop.start()
    bot_port = await _free_port()
    bot = f"http://127.0.0.1:{bot_port}"
    shop.webhook, shop.webhook_secret = f"{bot}/hooks/shop", SECRET
    values: dict[str, Any] = {
        "database_url": await _fresh_database(admin_url, f"shopfront_demo_{port}"),
        "public_url": "https://demo.example",
        "bot_token": telegram.token,
        "telegram_api": telegram.url,
        "telegram_mode": "polling",
        "telegram_secret": SECRET[::-1],
        "owner_ids": str(OWNER.id),
        "provider_token": "1:TEST:stand-in",
        "shop_url": shop.url,
        "shop_key": "ck_demo",
        "shop_secret": "cs_demo",
        "webhook_secret": SECRET,
    }
    service = asyncio.create_task(_run(Settings(_env_file=None, **values), "127.0.0.1", bot_port))
    stage = Stage(telegram, shop, bot)
    async with aiohttp.ClientSession(auto_decompress=True) as stage.http:
        await _until_ready(values["database_url"], stage.http, bot, service)
        await telegram.say(OWNER, "/bind", chat=STAFF_CHAT)
        runner, _ = await listen(stage.app(), port)
        print(f"Open http://127.0.0.1:{port}", flush=True)
        try:
            await service
        finally:
            await runner.cleanup()
            await telegram.stop()
            await shop.stop()


async def _until_ready(
    database: str, http: aiohttp.ClientSession, bot: str, service: asyncio.Task[None]
) -> None:
    """The service answers, and the goods are on the shelves."""
    async with asyncio.timeout(60):
        while not service.done():
            with contextlib.suppress(aiohttp.ClientError):
                async with http.get(f"{bot}/healthz") as answer:
                    if answer.status == 200 and await _has_goods(database):
                        return
            await asyncio.sleep(0.2)
    await service


async def _has_goods(database: str) -> bool:
    conn = await asyncpg.connect(database)
    try:
        return bool(await conn.fetchval("select exists (select from products)"))
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8090)
    port = parser.parse_args().port
    logging.basicConfig(level=logging.WARNING)
    url = os.environ.get(
        "SHOPFRONT_TEST_DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/postgres"
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(url, port))


if __name__ == "__main__":
    main()
