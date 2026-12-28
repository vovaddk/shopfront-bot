"""One database per run, emptied before every test. A missing PostgreSQL fails the run."""

import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import asyncpg
import httpx
import pytest
from aiohttp import web

from scripts.wordpress import Site, running
from shopfront import db, service
from shopfront.config import Settings
from shopfront.shop import HttpShop
from standins.faults import listen
from standins.shop import FakeShop, Goods
from standins.telegram import Person, Sent, Telegram
from tests.labs import FakeLab, Lab, RealLab

ADMIN_URL = os.environ.get(
    "SHOPFRONT_TEST_DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/postgres"
)
SHOP = pytest.StashKey[str]()
OWNER = Person(900, "Оксана")
STAFF_CHAT = -100500

CONTACT = {
    "first_name": "Марко",
    "last_name": "Гай",
    "phone": "+380 50 000 00 00",
    "city": "Львів",
    "address": "Відділення 7",
    "note": "",
}


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    if SHOP in config.stash:
        terminalreporter.write_line(f"Real shop: {config.stash[SHOP]}")


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    import asyncio

    name = f"shopfront_test_{uuid4().hex[:12]}"

    async def admin(statement: str) -> None:
        conn = await asyncpg.connect(ADMIN_URL)
        try:
            await conn.execute(statement)
        finally:
            await conn.close()

    async def prepare() -> None:
        await admin(f"create database {name}")
        pool = await db.connect(url, max_size=1)
        await db.migrate(pool)
        await pool.close()

    url = ADMIN_URL.rpartition("/")[0] + "/" + name
    asyncio.run(prepare())
    yield url
    asyncio.run(admin(f"drop database {name} with (force)"))


@pytest.fixture
async def clean_database(database_url: str) -> str:
    conn = await asyncpg.connect(database_url)
    try:
        await conn.execute(
            """
            do $$ declare names text; begin
              select string_agg(quote_ident(tablename), ', ') into names from pg_tables
                where schemaname = 'public' and tablename <> 'migrations';
              execute 'truncate ' || names || ' restart identity cascade';
            end $$
            """
        )
    finally:
        await conn.close()
    return database_url


@pytest.fixture
async def telegram() -> AsyncIterator[Telegram]:
    fake = Telegram()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def shop() -> AsyncIterator[FakeShop]:
    fake = FakeShop()
    fake.webhook_secret = "shop-secret-for-tests-only"
    fake.add(Goods(11, "Термос", "640.00", stock=1))
    fake.add(Goods(12, "Кружка", "250.00", stock=10))
    fake.add(Goods(21, "Шапка", "420.00", 3, 20, {"size": "s"}, "S"))
    fake.add(Goods(22, "Шапка", "450.00", 3, 20, {"size": "l"}, "L"))
    await fake.start()
    yield fake
    await fake.stop()


def settings_for(database_url: str, telegram_url: str, **extra: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "public_url": "https://bot.example",
        "bot_token": "42:TEST-stand-in",
        "telegram_api": telegram_url,
        "telegram_secret": "telegram-secret-for-tests",
        "owner_ids": str(OWNER.id),
        "provider_token": "1:TEST:provider",
        "shop_key": "ck_test",
        "shop_secret": "cs_test",
        "webhook_secret": "shop-secret-for-tests-only",
    }
    return Settings(_env_file=None, **(values | extra))


@dataclass
class World:
    """The whole service with stand-ins around it. Nothing runs by itself: a test decides when
    the background work happens."""

    service: service.Service
    telegram: Telegram
    shop: FakeShop
    http: httpx.AsyncClient
    tokens: dict[int, str] = field(default_factory=dict)
    shop_is_silent: bool = False  # the door is closed for webhooks

    async def enter(self, person: Person) -> str:
        """Open the Mini App."""
        answer = await self.http.post(
            "/api/session", json={"init_data": self.telegram.init_data(person)}
        )
        assert answer.status_code == 200, answer.text
        self.tokens[person.id] = answer.json()["token"]
        return self.tokens[person.id]

    async def call(self, person: Person, method: str, path: str, **json: Any) -> httpx.Response:
        if person.id not in self.tokens:
            await self.enter(person)
        return await self.http.request(
            method,
            f"/api{path}",
            json=json or None,
            headers={"Authorization": f"Bearer {self.tokens[person.id]}"},
        )

    async def put(self, person: Person, offer_id: int, quantity: int = 1) -> None:
        answer = await self.call(person, "PUT", f"/cart/{offer_id}", quantity=quantity)
        assert answer.status_code == 200, answer.text

    async def quote(self, person: Person, **extra: Any) -> dict[str, Any]:
        answer = await self.call(person, "POST", "/quote", contact=CONTACT, **extra)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    async def order(
        self, person: Person, offer_id: int = 12, quantity: int = 1, payment: str = "cod"
    ) -> dict[str, Any]:
        await self.put(person, offer_id, quantity)
        quote = await self.quote(person)
        answer = await self.call(person, "POST", "/orders", quote_id=quote["id"], payment=payment)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    async def look(self, person: Person, order_id: str) -> dict[str, Any]:
        return dict((await self.call(person, "GET", f"/orders/{order_id}")).json())

    async def settle(self) -> None:
        """Let the background work run until there is nothing left to do."""
        await self.service.inbox.settle()
        for _ in range(200):
            busy = [
                await self.service.catalog.refresh_order(),
                await self.service.catalog.refresh_product(),
                await self.service.advance_orders(),
                await self.service.outbox.run_once(),
            ]
            if not any(busy):
                return
        raise AssertionError("the background work never ends")

    async def sql(self, query: str, *args: Any) -> Any:
        async with self.service.pool.acquire() as conn:
            return await conn.fetchval(query, *args)

    async def rows(self, query: str, *args: Any) -> list[dict[str, Any]]:
        async with self.service.pool.acquire() as conn:
            return [dict(row) for row in await conn.fetch(query, *args)]

    async def skip_waiting(self) -> None:
        """Pretend that enough time has passed for every retry."""
        await self.sql("update orders set work_after = now()")
        await self.sql("update outbox set not_before = now()")
        await self.sql("update refresh set not_before = now()")
        await self.sql("update inbox set lease_until = now() - interval '1 second'")

    async def bind_staff_chat(self, chat: int = STAFF_CHAT) -> None:
        await self.telegram.say(OWNER, "/bind", chat=chat)
        await self.settle()

    def about(self, chat_id: int, text: str) -> list[Sent]:
        return [message for message in self.telegram.to(chat_id) if text in message.text]


@asynccontextmanager
async def open_world(
    database_url: str,
    telegram: Telegram,
    connect: Callable[[str], Awaitable[dict[str, str]]],
    shop: FakeShop | None = None,
) -> AsyncIterator[World]:
    """The service with a real port for webhooks. `connect` gets its address and returns the
    settings of the shop."""
    door = web.Application()
    world: World | None = None

    async def forward(request: web.Request) -> web.Response:
        if world is None or world.shop_is_silent:
            return web.Response(status=503)
        answer = await world.http.post(
            request.path, content=await request.read(), headers=dict(request.headers)
        )
        return web.Response(status=answer.status_code)

    door.router.add_post("/hooks/{who}", forward)
    runner, port = await listen(door)
    address = f"http://127.0.0.1:{port}"
    extra = await connect(address)
    settings = settings_for(database_url, telegram.url, **extra)
    async with service.assemble(settings) as running:
        transport = httpx.ASGITransport(app=running.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://bot") as http:
            telegram.webhook = f"{address}/hooks/telegram"
            telegram.secret = settings.telegram_secret.get_secret_value()
            world = World(running, telegram, shop or FakeShop(), http)
            running.outbox.chat_pause = running.outbox.staff_pause = 0  # one test turns them on
            await running.catalog.scan()
            yield world
            await running.inbox.settle()
            await runner.cleanup()


@pytest.fixture
async def world(clean_database: str, telegram: Telegram, shop: FakeShop) -> AsyncIterator[World]:
    async def connect(address: str) -> dict[str, str]:
        shop.webhook = f"{address}/hooks/shop"
        return {"shop_url": shop.url}

    async with open_world(clean_database, telegram, connect, shop) as world:
        yield world


# ------------------------------------------------------------------ a real shop


@pytest.fixture(scope="session")
def site(request: pytest.FixtureRequest) -> Iterator[Site]:
    """A real WooCommerce. Without PHP or MySQL the tests that need it fail and are not skipped."""
    with running() as found:
        request.config.stash[SHOP] = found.about
        found.access = {
            name: str(value)
            for name, value in found.do("connect", address="http://127.0.0.1:9").items()
        }
        yield found
        if complaints := _complaints(found):
            pytest.fail("WordPress logged:\n" + complaints[:3000])


def _complaints(site: Site) -> str:
    """Everything in the log of WordPress except collisions of transactions, lost connections and
    two requests with one key, which the tests cause on purpose and the plugin has to survive.
    An old WordPress on a new PHP uses outdated syntax. PHP names the file where it stands, so it is
    easy to tell from ours."""
    if not site.log.exists():
        return ""
    # One entry can take several lines, and every entry starts with its time.
    entries = re.split(r"^(?=\[\d\d-)", site.log.read_text(encoding="utf-8"), flags=re.MULTILINE)
    expected = (
        "try restarting transaction",
        "SAVEPOINT",
        "gone away",
        "onnection was killed",
        "INSERT INTO `test_shopfront_orders`",
    )
    outdated = ("Implicitly marking parameter", "Non-canonical cast")
    return "".join(
        entry
        for entry in entries
        if not any(text in entry for text in expected)
        and ("shopfront-bridge" in entry or not any(text in entry for text in outdated))
    )


@pytest.fixture
async def real(site: Site) -> AsyncIterator[RealLab]:
    async with HttpShop(site.urls[0], site.access["key"], site.access["secret"]) as client:
        yield RealLab(site, client)


@pytest.fixture(params=["stand-in", pytest.param("woocommerce", marks=pytest.mark.woocommerce)])
async def lab(request: pytest.FixtureRequest) -> AsyncIterator[Lab]:
    if request.param == "woocommerce":
        site: Site = request.getfixturevalue("site")
        async with HttpShop(site.urls[0], site.access["key"], site.access["secret"]) as client:
            yield RealLab(site, client)
        return
    fake = FakeShop()
    await fake.start()
    async with HttpShop(fake.url, "ck_test", "cs_test") as client:
        yield FakeLab(fake, client)
    await fake.stop()
