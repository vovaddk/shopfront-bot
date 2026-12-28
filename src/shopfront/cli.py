"""Commands: `shopfront run`, `shopfront check`, `shopfront block 123456`."""

import argparse
import asyncio
import logging
import sys

import uvicorn
from pydantic import ValidationError

from shopfront import service
from shopfront.config import Settings, load

log = logging.getLogger("shopfront")


async def _run(settings: Settings, host: str, port: int) -> None:
    async with service.assemble(settings) as shop:
        server = uvicorn.Server(
            uvicorn.Config(
                shop.app, host=host, port=port, access_log=False, server_header=False,
                log_config=None, proxy_headers=False,
            )
        )  # fmt: skip
        work = asyncio.create_task(shop.run())
        web = asyncio.create_task(server.serve())
        done, _ = await asyncio.wait({work, web}, return_when=asyncio.FIRST_COMPLETED)
        server.should_exit = True
        work.cancel()
        await asyncio.gather(work, web, return_exceptions=True)
        await shop.inbox.settle()
        for task in done:
            if not task.cancelled() and (error := task.exception()):
                raise error


async def _check(settings: Settings) -> bool:
    """Try every connection once and say in plain words what is wrong."""
    good = True
    async with service.assemble(settings) as shop:
        print("ok    database: connected, migrations applied")
        try:
            me = await shop.bot.get_me()
            print(f"ok    Telegram: @{me.username}")
        except Exception as error:
            good = False
            print(f"FAIL  Telegram: {type(error).__name__}")
        try:
            status = await shop.shop.status()
            print(
                f"ok    shop: {status.name}, WooCommerce {status.woocommerce},"
                f" bridge {status.bridge}, {status.currency}"
            )
            if not status.webhooks_ok:
                good = False
                print("FAIL  shop: its webhooks are missing or switched off")
        except Exception as error:
            good = False
            print(f"FAIL  shop: {error}")
    print("      cards: " + ("on" if settings.takes_cards else "off, no provider token"))
    return good


async def _block(settings: Settings, buyer_id: int, *, blocked: bool) -> bool:
    async with service.assemble(settings) as shop, shop.pool.acquire() as conn, conn.transaction():
        found = await conn.fetchval(
            "update buyers set blocked_at = case when $2 then coalesce(blocked_at, now()) end"
            " where id = $1 returning id",
            buyer_id,
            blocked,
        )
        await conn.execute("delete from sessions where buyer_id = $1", buyer_id)
    print("done" if found else "there is no such buyer")
    return found is not None


def main() -> None:
    parser = argparse.ArgumentParser(prog="shopfront", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="start the bot, the Mini App and the background work")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8080)
    commands.add_parser("check", help="try the database, Telegram and the shop")
    for name in ("block", "unblock"):
        commands.add_parser(name, help=f"{name} a buyer").add_argument("buyer_id", type=int)
    arguments = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = load()
    except ValidationError as error:
        # Without the values: one of them may be a half-typed secret.
        for problem in error.errors(include_input=False, include_url=False):
            name = "_".join(str(part) for part in problem["loc"]).upper()
            print(f"SHOPFRONT_{name}: {problem['msg']}", file=sys.stderr)
        sys.exit(2)

    if arguments.command == "run":
        asyncio.run(_run(settings, arguments.host, arguments.port))
    elif arguments.command == "check":
        sys.exit(0 if asyncio.run(_check(settings)) else 1)
    else:
        blocked = arguments.command == "block"
        sys.exit(0 if asyncio.run(_block(settings, arguments.buyer_id, blocked=blocked)) else 1)
