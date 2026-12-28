"""The database pool and migrations."""

import json
from importlib import resources
from typing import Any

import asyncpg

type Pool = asyncpg.Pool[asyncpg.Record]
type Conn = asyncpg.Connection[asyncpg.Record] | asyncpg.pool.PoolConnectionProxy[asyncpg.Record]
type Row = asyncpg.Record

MIGRATION_LOCK = 0x53484F50


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


async def _prepare(conn: Any) -> None:
    await conn.set_type_codec("jsonb", encoder=_encode, decoder=json.loads, schema="pg_catalog")


async def connect(url: str, *, max_size: int = 10) -> Pool:
    return await asyncpg.create_pool(
        url, min_size=1, max_size=max_size, init=_prepare, command_timeout=30
    )


async def migrate(pool: Pool) -> list[str]:
    """Apply the missing migrations. Two copies of the service may start at once."""
    files = sorted(
        (f for f in resources.files("shopfront.migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    applied: list[str] = []
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("select pg_advisory_xact_lock($1)", MIGRATION_LOCK)
        await conn.execute(
            "create table if not exists migrations"
            " (name text primary key, applied_at timestamptz not null default now())"
        )
        done = {row["name"] for row in await conn.fetch("select name from migrations")}
        for file in files:
            if file.name not in done:
                await conn.execute(file.read_text(encoding="utf-8"))
                await conn.execute("insert into migrations (name) values ($1)", file.name)
                applied.append(file.name)
    return applied
