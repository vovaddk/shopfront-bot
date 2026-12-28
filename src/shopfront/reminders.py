"""One reminder per abandoned cart, and only for buyers who asked for reminders."""

from shopfront import notices
from shopfront.config import Settings
from shopfront.db import Pool
from shopfront.texts import text


async def remind(pool: Pool, settings: Settings) -> int:
    """Queue reminders. The consent and the cart are checked again just before sending."""
    async with pool.acquire() as conn, conn.transaction():
        carts = await conn.fetch(
            """
            select c.buyer_id, c.version, b.language from carts c join buyers b on b.id = c.buyer_id
            where b.reminders_since is not null and b.blocked_at is null and b.can_message
              and c.updated_at < now() - make_interval(hours => $1)
              and c.updated_at > now() - interval '30 days'
              and c.reminded_version is null
              and exists (select 1 from cart_items i where i.buyer_id = c.buyer_id)
              and not exists (select 1 from orders o
                              where o.buyer_id = c.buyer_id and o.state = 'placing')
            for update of c skip locked limit 100
            """,
            settings.reminder_hours,
        )
        for cart in carts:
            items = await conn.fetch(
                "select name, quantity from cart_items where buyer_id = $1 order by added_at",
                cart["buyer_id"],
            )
            language = cart["language"]
            await notices.queue(
                conn,
                f"reminder:{cart['buyer_id']}:{cart['version']}",
                text(language, "reminder", lines=notices.lines_text([dict(i) for i in items])),
                user_id=cart["buyer_id"],
                guard={"cart_version": cart["version"]},
                buttons=[
                    [{"text": text(language, "open_shop"), "app": "cart"}],
                    [{"text": text(language, "reminder_stop"), "data": "reminders_off"}],
                ],
            )
            await conn.execute(
                "update carts set reminded_version = version where buyer_id = $1", cart["buyer_id"]
            )
    return len(carts)
