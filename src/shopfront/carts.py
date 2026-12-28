"""The cart. It lives on the server, so it survives closing the Mini App."""

from typing import Any

from shopfront.db import Conn

MAX_LINES = 30


class CartError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def lock(conn: Conn, buyer_id: int) -> int:
    """Lock the buyer's cart, creating it when needed. Returns its version."""
    await conn.execute("insert into carts (buyer_id) values ($1) on conflict do nothing", buyer_id)
    version = await conn.fetchval(
        "select version from carts where buyer_id = $1 for update", buyer_id
    )
    assert isinstance(version, int)
    return version


async def set_quantity(conn: Conn, buyer_id: int, offer_id: int, quantity: int) -> None:
    await lock(conn, buyer_id)
    if quantity == 0:
        await conn.execute(
            "delete from cart_items where buyer_id = $1 and offer_id = $2", buyer_id, offer_id
        )
    else:
        offer = await conn.fetchrow(
            """
            select p.name || case when o.label = '' then '' else ', ' || o.label end as name,
                   o.price_minor, o.in_stock
            from offers o join products p on p.id = o.product_id where o.id = $1
            """,
            offer_id,
        )
        if offer is None or not offer["in_stock"]:
            raise CartError("not_for_sale")
        others = await conn.fetchval(
            "select count(*) from cart_items where buyer_id = $1 and offer_id <> $2",
            buyer_id,
            offer_id,
        )
        if others >= MAX_LINES:
            raise CartError("cart_full")
        await conn.execute(
            """
            insert into cart_items (buyer_id, offer_id, quantity, name, seen_minor)
            values ($1, $2, $3, $4, $5)
            on conflict (buyer_id, offer_id) do update
                set quantity = excluded.quantity, name = excluded.name,
                    seen_minor = excluded.seen_minor
            """,
            buyer_id,
            offer_id,
            quantity,
            offer["name"],
            offer["price_minor"],
        )
    await touch(conn, buyer_id)


async def touch(conn: Conn, buyer_id: int) -> None:
    await conn.execute(
        "update carts set version = version + 1, updated_at = now() where buyer_id = $1", buyer_id
    )


async def items(conn: Conn, buyer_id: int) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        select i.offer_id, i.quantity, i.name, i.seen_minor, o.price_minor, o.in_stock,
               o.stock_left, o.product_id, coalesce(o.image, p.images ->> 0) as image
        from cart_items i
        left join offers o on o.id = i.offer_id
        left join products p on p.id = o.product_id
        where i.buyer_id = $1 order by i.added_at, i.offer_id
        """,
        buyer_id,
    )
    return [dict(row) for row in rows]


async def take_out(conn: Conn, buyer_id: int, lines: list[dict[str, Any]]) -> None:
    """Remove what was just ordered, and keep anything added while the order was on its way."""
    await lock(conn, buyer_id)
    for line in lines:
        await conn.execute(
            "delete from cart_items where buyer_id = $1 and offer_id = $2 and quantity <= $3",
            buyer_id,
            line["offer_id"],
            line["quantity"],
        )
        await conn.execute(
            "update cart_items set quantity = quantity - $3 where buyer_id = $1 and offer_id = $2",
            buyer_id,
            line["offer_id"],
            line["quantity"],
        )
    await touch(conn, buyer_id)
    # What is left, or comes next, is a new cart and may be reminded about once more.
    await conn.execute("update carts set reminded_version = null where buyer_id = $1", buyer_id)
