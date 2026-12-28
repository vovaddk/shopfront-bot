"""The copy of the catalogue: refreshed by webhooks, checked by a regular scan.

A webhook only says "look at product 17 again"; the row is then read from the shop, so a late or
repeated webhook cannot bring back an old price. One writer works at a time. It holds a database
lock on the same connection that saves the result, so a writer that lost its connection also lost
the right to save.
"""

import contextlib
import logging
from collections.abc import AsyncIterator
from uuid import UUID

import asyncpg

from shopfront.db import Conn, Pool, Row
from shopfront.logs import where
from shopfront.money import to_minor
from shopfront.orders import FINAL, Orders, want_refresh
from shopfront.shop import NoAnswer, Product, Refused, Shop

log = logging.getLogger(__name__)

WRITER_LOCK = 0x43415441
PAGE = 50


class Catalog:
    def __init__(self, pool: Pool, shop: Shop, orders: Orders) -> None:
        self._pool = pool
        self._shop = shop
        self._orders = orders

    @contextlib.asynccontextmanager
    async def _writer(self) -> AsyncIterator[Conn | None]:
        async with self._pool.acquire() as conn:
            if not await conn.fetchval("select pg_try_advisory_lock($1)", WRITER_LOCK):
                yield None
                return
            try:
                yield conn
            finally:
                if not conn.is_closed():
                    await conn.execute("select pg_advisory_unlock($1)", WRITER_LOCK)

    async def refresh_product(self) -> bool:
        """Handle one hint about a product. False: there is none, or somebody else is writing."""
        async with self._writer() as conn:
            return conn is not None and await self._next_product(conn)

    async def refresh_order(self) -> bool:
        """Handle one hint about an order. Needs no lock: orders carry a revision number."""
        async with self._pool.acquire() as conn:
            hint = await _next_hint(conn, "order")
        if hint is None:
            return False
        try:
            await self._orders.refresh(UUID(hint["ref"]))
        except NoAnswer as error:
            log.warning("could not read order %s: %s", hint["ref"], error)
            async with self._pool.acquire() as conn:
                await _postpone(conn, hint)
        else:
            async with self._pool.acquire() as conn:
                await _done(conn, hint)
        return True

    async def _next_product(self, conn: Conn, scan: int | None = None) -> bool:
        hint = await _next_hint(conn, "product")
        if hint is None:
            return False
        try:
            await self._read_product(conn, int(hint["ref"]), scan)
        except (NoAnswer, Refused) as error:
            log.warning("could not read product %s: %s", hint["ref"], error)
            await _postpone(conn, hint)
        else:
            await _done(conn, hint)
        return True

    async def _read_product(self, conn: Conn, product_id: int, scan: int | None) -> None:
        currency = await _currency(conn)
        product = await self._shop.product(product_id)
        async with conn.transaction():
            if product is None:
                await conn.execute("delete from products where id = $1", product_id)
            else:
                await _save(conn, product, currency, scan=scan)

    async def scan(self) -> int | None:
        """Read the whole catalogue. Products are removed only after a complete pass, so a shop
        that breaks half way cannot empty the copy."""
        async with self._writer() as conn:
            if conn is None:
                return None
            status = await self._shop.status()
            categories = await self._shop.categories()
            number = await conn.fetchval("select coalesce(max(scan), 0) + 1 from products")
            async with conn.transaction():
                await conn.execute(
                    "insert into settings values ('shop', $1)"
                    " on conflict (key) do update set value = excluded.value",
                    status.model_dump(),
                )
                await conn.execute("delete from categories")
                await conn.executemany(
                    "insert into categories values ($1, $2, $3, $4)",
                    [(c.id, c.parent_id, c.name, c.position) for c in categories],
                )
            after: int | None = 0
            total = 0
            while after is not None:
                page = await self._shop.catalog(after, PAGE)
                async with conn.transaction():
                    for product in page.products:
                        await _save(conn, product, status.currency, scan=number)
                total += len(page.products)
                if page.next_after is not None and page.next_after <= after:
                    raise NoAnswer("the shop's catalogue goes round in circles")
                after = page.next_after
                # A long scan must not hold up webhooks. What they bring counts as seen: a product
                # published behind our back would otherwise be deleted at the end.
                while await self._next_product(conn, number):
                    pass
            gone = await conn.fetch("delete from products where scan < $1 returning id", number)
            if gone:
                log.info("removed %s products that the shop no longer sells", len(gone))
            # Orders whose webhook may have been lost.
            for row in await conn.fetch(
                "select id from orders where state = 'placed' and (attention is not null"
                " or (shop_status <> all($1::text[]) and created_at > now() - interval '90 days')"
                " or created_at > now() - interval '7 days')",  # closed ones can be opened again
                list(FINAL),
            ):
                await want_refresh(conn, "order", str(row["id"]))
            return total


async def _next_hint(conn: Conn, kind: str) -> Row | None:
    return await conn.fetchrow(
        "select * from refresh where kind = $1 and not_before <= now() order by not_before limit 1",
        kind,
    )


async def _done(conn: Conn, hint: Row) -> None:
    """Forget the hint, unless a newer one arrived while we were reading."""
    await conn.execute(
        "delete from refresh where kind = $1 and ref = $2 and generation = $3",
        hint["kind"],
        hint["ref"],
        hint["generation"],
    )


async def _postpone(conn: Conn, hint: Row) -> None:
    await conn.execute(
        "update refresh set attempts = attempts + 1,"
        " not_before = now() + make_interval(secs => least(600, 5 * 2 ^ least(attempts, 8)))"
        " where kind = $1 and ref = $2 and generation = $3",
        hint["kind"],
        hint["ref"],
        hint["generation"],
    )


async def _currency(conn: Conn) -> str:
    found = await conn.fetchval("select value ->> 'currency' from settings where key = 'shop'")
    if found is None:
        raise NoAnswer("the shop has not been read yet")
    return str(found)


async def _save(conn: Conn, product: Product, currency: str, *, scan: int | None) -> None:
    """One product with impossible data is left out, and does not stop all the others."""
    try:
        async with conn.transaction():
            await _write(conn, product, currency, scan)
    except (ValueError, asyncpg.DataError) as error:  # asyncpg has two, and one is a ValueError
        log.error("product %s is left out: %s", product.id, where(error))
        await conn.execute("delete from products where id = $1", product.id)


async def _write(conn: Conn, product: Product, currency: str, scan: int | None) -> None:
    offers = [
        (
            offer.id,
            product.id,
            offer.options,
            offer.label,
            to_minor(offer.price, currency),
            to_minor(offer.regular_price, currency),
            offer.in_stock,
            offer.stock_left,
            offer.image,
            position,
        )
        for position, offer in enumerate(product.offers)
    ]
    if not offers:
        await conn.execute("delete from products where id = $1", product.id)
        return
    words = [product.name, *(offer.label for offer in product.offers)]
    await conn.execute(
        """
        insert into products (id, name, summary, description, images, attributes, category_ids,
                              position, search, scan)
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, coalesce($10, 0))
        on conflict (id) do update set
            name = excluded.name, summary = excluded.summary, description = excluded.description,
            images = excluded.images, attributes = excluded.attributes,
            category_ids = excluded.category_ids, position = excluded.position,
            search = excluded.search, scan = coalesce($10, products.scan), synced_at = now()
        """,
        product.id,
        product.name,
        product.summary,
        product.description,
        product.images,
        [attribute.model_dump() for attribute in product.attributes],
        product.category_ids,
        product.position,
        " ".join(words).casefold(),
        scan,
    )
    await conn.execute(
        "delete from offers where product_id = $1 and id <> all($2::bigint[])",
        product.id,
        [offer[0] for offer in offers],
    )
    await conn.executemany(
        """
        insert into offers (id, product_id, options, label, price_minor, regular_minor, in_stock,
                            stock_left, image, position)
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        on conflict (id) do update set
            product_id = excluded.product_id, options = excluded.options, label = excluded.label,
            price_minor = excluded.price_minor, regular_minor = excluded.regular_minor,
            in_stock = excluded.in_stock, stock_left = excluded.stock_left,
            image = excluded.image, position = excluded.position
        """,
        offers,
    )
