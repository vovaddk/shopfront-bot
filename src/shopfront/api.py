"""The HTTP side: the Mini App's API, and the two webhooks."""

import hmac
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from shopfront import carts
from shopfront.config import Settings
from shopfront.db import Conn, Pool, Row
from shopfront.identity import NotAllowed, open_session, read_init_data, whose_session
from shopfront.inbox import Inbox
from shopfront.logs import where
from shopfront.orders import FINAL, Contact, OrderError, Orders, want_refresh
from shopfront.shop import webhook_is_genuine

log = logging.getLogger(__name__)

MAX_BODY = 1_000_000
PAGE = 24

HTTP_STATUS = {
    "no_order": 404,
    "no_quote": 404,
    "not_ready": 503,
    "shop_silent": 503,
    "too_fast": 429,
}


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionBody(_Body):
    init_data: str = Field(max_length=8192)


class QuantityBody(_Body):
    quantity: int = Field(ge=0, le=99)


class QuoteBody(_Body):
    contact: Contact
    shipping_id: str | None = Field(default=None, max_length=100)


class OrderBody(_Body):
    quote_id: UUID
    payment: Literal["card", "cod"]


class PreferencesBody(_Body):
    language: Literal["uk", "en"] | None = None
    reminders: bool | None = None


def _token(authorization: Annotated[str, Header()] = "") -> str:
    kind, _, token = authorization.partition(" ")
    if kind.lower() != "bearer" or not token:
        raise NotAllowed("no session")
    return token


Token = Annotated[str, Depends(_token)]


def build(pool: Pool, orders: Orders, inbox: Inbox, settings: Settings, app_dir: Path) -> FastAPI:
    app = FastAPI(
        title="shopfront-bot",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        max_body_size=MAX_BODY,
    )
    app.include_router(_mini_app(pool, orders, settings), prefix="/api")
    app.include_router(_webhooks(pool, inbox, settings))
    _pages(app, settings, app_dir)

    @app.exception_handler(NotAllowed)
    async def _not_allowed(_: Request, error: NotAllowed) -> JSONResponse:
        log.info("not allowed: %s", error)
        return JSONResponse({"code": "not_allowed"}, status_code=401)

    @app.exception_handler(OrderError)
    async def _order_error(_: Request, error: OrderError) -> JSONResponse:
        return JSONResponse(
            {"code": error.code, **error.details}, status_code=HTTP_STATUS.get(error.code, 409)
        )

    @app.exception_handler(carts.CartError)
    async def _cart_error(_: Request, error: carts.CartError) -> JSONResponse:
        return JSONResponse({"code": error.code}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # Only where the problem is. FastAPI's default also echoes the value, which here can be
        # somebody's phone number.
        fields = [".".join(str(part) for part in e["loc"][1:]) for e in error.errors()]
        return JSONResponse({"code": "invalid", "fields": fields}, status_code=422)

    return app


# -------------------------------------------------------------------- the Mini App


async def _about_shop(pool: Pool) -> dict[str, Any]:
    async with pool.acquire() as conn:
        found: dict[str, Any] | None = await conn.fetchval(
            "select value from settings where key = 'shop'"
        )
    if found is None:  # the first start: the shop has not told its name and currency yet
        raise OrderError("not_ready")
    return found


def _mini_app(pool: Pool, orders: Orders, settings: Settings) -> APIRouter:
    api = APIRouter()

    @api.post("/session")
    async def start(body: SessionBody) -> dict[str, Any]:
        user = read_init_data(
            body.init_data,
            settings.bot_token.get_secret_value(),
            max_age=settings.init_data_max_age,
        )
        shop = await _about_shop(pool)
        token, buyer = await open_session(pool, user, hours=settings.session_hours)
        return {
            "token": token,
            "buyer": {
                "first_name": buyer.first_name,
                "language": buyer.language,
                "reminders": buyer.reminders,
                "can_message": buyer.can_message,
            },
            "shop": {
                "name": shop.get("name", ""),
                "currency": shop.get("currency", ""),
                "payments": [
                    *(["card"] if settings.takes_cards else []),
                    *(["cod"] if shop.get("accepts_cod") else []),
                ],
            },
        }

    @api.put("/preferences")
    async def preferences(body: PreferencesBody, token: Token) -> dict[str, Any]:
        async with pool.acquire() as conn, conn.transaction():
            buyer = await whose_session(conn, token)
            row = await conn.fetchrow(
                """
                update buyers set language = coalesce($2, language),
                    reminders_since = case when $3::boolean is null then reminders_since
                        when $3 then coalesce(reminders_since, now()) end
                where id = $1 returning language, reminders_since is not null as reminders
                """,
                buyer.id,
                body.language,
                body.reminders,
            )
        return dict(row) if row else {}

    @api.get("/categories")
    async def categories(token: Token) -> list[dict[str, Any]]:
        async with pool.acquire() as conn:
            await whose_session(conn, token)
            rows = await conn.fetch(
                """
                with recursive filled as (
                    select c.id, c.parent_id from categories c
                    where exists (select 1 from products p where p.category_ids @> array[c.id])
                    union
                    select c.id, c.parent_id from categories c join filled f on f.parent_id = c.id
                )
                select id, parent_id, name from categories
                where id in (select id from filled) order by position, name
                """
            )
        return [dict(row) for row in rows]

    @api.get("/products")
    async def products(
        token: Token,
        category: Annotated[int | None, Query(ge=1)] = None,
        q: Annotated[str, Query(max_length=80)] = "",
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ) -> dict[str, Any]:
        words = [_like(word) for word in q.casefold().split()][:6]
        async with pool.acquire() as conn:
            await whose_session(conn, token)
            rows = await conn.fetch(
                """
                with recursive inside as (
                    select $1::bigint as id
                    union
                    select c.id from categories c join inside i on c.parent_id = i.id
                )
                select p.id, p.name, p.summary, p.images ->> 0 as image,
                       min(o.price_minor) as price_minor, max(o.price_minor) as price_max_minor,
                       max(o.regular_minor) filter (where o.regular_minor > o.price_minor)
                           as regular_minor,
                       bool_or(o.in_stock) as in_stock, count(*) as offers,
                       sum(o.stock_left) filter (where o.in_stock) as stock_left
                from products p join offers o on o.product_id = p.id
                where ($1::bigint is null or p.category_ids && array(select id from inside))
                  and p.search like all($2::text[])
                group by p.id
                order by bool_or(o.in_stock) desc, p.position, p.id
                limit $3 offset $4
                """,
                category,
                words or ["%"],
                PAGE + 1,
                offset,
            )
        return {
            "items": [dict(row) for row in rows[:PAGE]],
            "next_offset": offset + PAGE if len(rows) > PAGE else None,
        }

    @api.get("/products/{product_id}")
    async def product(product_id: int, token: Token) -> dict[str, Any]:
        async with pool.acquire() as conn:
            await whose_session(conn, token)
            row = await conn.fetchrow(
                "select id, name, summary, description, images, attributes from products"
                " where id = $1",
                product_id,
            )
            if row is None:
                raise HTTPException(404)
            offers = await conn.fetch(
                "select id, options, label, price_minor, regular_minor, in_stock, stock_left, image"
                " from offers where product_id = $1 order by position, id",
                product_id,
            )
        return dict(row) | {"offers": [dict(offer) for offer in offers]}

    @api.get("/cart")
    async def cart(token: Token) -> dict[str, Any]:
        async with pool.acquire() as conn:
            buyer = await whose_session(conn, token)
            return {"items": await carts.items(conn, buyer.id)}

    @api.put("/cart/{offer_id}")
    async def set_quantity(offer_id: int, body: QuantityBody, token: Token) -> dict[str, Any]:
        async with pool.acquire() as conn, conn.transaction():
            buyer = await whose_session(conn, token, hold=True)
            await carts.set_quantity(conn, buyer.id, offer_id, body.quantity)
            return {"items": await carts.items(conn, buyer.id)}

    @api.post("/quote")
    async def quote(body: QuoteBody, token: Token) -> dict[str, Any]:
        return await orders.quote(token, body.contact, body.shipping_id)

    @api.post("/orders")
    async def place(body: OrderBody, token: Token) -> dict[str, Any]:
        order_id = await orders.place(token, body.quote_id, body.payment)
        return await _own_order(order_id, token)

    @api.get("/orders")
    async def history(token: Token) -> dict[str, Any]:
        async with pool.acquire() as conn:
            buyer = await whose_session(conn, token)
            rows = await conn.fetch(
                "select * from orders where buyer_id = $1 and state <> 'rejected'"
                " order by created_at desc limit 50",
                buyer.id,
            )
        return {"items": [order_view(row) for row in rows]}

    @api.get("/orders/{order_id}")
    async def one_order(order_id: UUID, token: Token) -> dict[str, Any]:
        return await _own_order(order_id, token)

    @api.post("/orders/{order_id}/cancel")
    async def cancel(order_id: UUID, token: Token) -> dict[str, Any]:
        await orders.cancel(token, order_id)
        return await _own_order(order_id, token)

    async def _own_order(order_id: UUID, token: str) -> dict[str, Any]:
        async with pool.acquire() as conn:
            buyer = await whose_session(conn, token)
            row = await conn.fetchrow(
                "select * from orders where id = $1 and buyer_id = $2", order_id, buyer.id
            )
        if row is None:
            raise OrderError("no_order")
        return order_view(row)

    return api


def order_view(row: Row) -> dict[str, Any]:
    """What a buyer may know about their order."""
    stage = _stage(row)
    return {
        "id": str(row["id"]),
        "number": row["number"],
        "stage": stage,
        "payment": row["payment"],
        "lines": row["lines"],
        "shipping": row["shipping"],
        "total_minor": row["total_minor"],
        "currency": row["currency"],
        "created_at": row["created_at"].isoformat(),
        "pay_until": row["pay_until"].isoformat() if stage == "to_pay" else None,
        "invoice_url": row["invoice_url"] if stage == "to_pay" else None,
        "rejection": row["rejection"],
        "can_cancel": row["state"] == "placed"
        and stage in ("to_pay", "processing", "on_hold")
        and not row["paid_at"]
        and not row["claimed_by"],
    }


def _stage(row: Row) -> str:
    if row["state"] != "placed":
        return str(row["state"])
    if row["attention"] in ("late", "duplicate", "mismatch"):
        return "attention"
    status = str(row["shop_status"])
    if row["cancel_reason"] and status not in FINAL:
        return "cancelling"
    if status == "pending":
        return "paid" if row["paid_at"] else "to_pay"
    return {"on-hold": "on_hold", "deleted": "cancelled", "trash": "cancelled"}.get(status, status)


def _like(word: str) -> str:
    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# -------------------------------------------------------------------- webhooks


def _webhooks(pool: Pool, inbox: Inbox, settings: Settings) -> APIRouter:
    hooks = APIRouter()

    @hooks.get("/healthz")
    async def health() -> dict[str, bool]:
        async with pool.acquire() as conn:
            await conn.execute("select 1")
        return {"ok": True}

    @hooks.post("/hooks/telegram")
    async def telegram(
        request: Request, x_telegram_bot_api_secret_token: Annotated[str, Header()] = ""
    ) -> Response:
        expected = settings.telegram_secret.get_secret_value()
        given = x_telegram_bot_api_secret_token
        if not hmac.compare_digest(given.encode(), expected.encode()):
            return Response(status_code=401)
        update = _json(await _limited(request))
        if not isinstance(update.get("update_id"), int):
            return Response(status_code=400)
        await inbox.accept(update)
        return Response(status_code=200)

    @hooks.post("/hooks/shop")
    async def shop(
        request: Request,
        x_wc_webhook_signature: Annotated[str | None, Header()] = None,
        x_wc_webhook_resource: Annotated[str, Header()] = "",
    ) -> Response:
        """The body is used for one thing: which product or order to read again.

        WooCommerce's delivery id is not used against repeats. It is a hash of the webhook id and
        the current second, so two different deliveries can share one.
        """
        body = await _limited(request)
        secret = settings.webhook_secret.get_secret_value()
        if x_wc_webhook_signature is None and body.startswith(b"webhook_id="):
            return Response(status_code=200)  # the unsigned ping when a webhook is created
        if not webhook_is_genuine(body, secret, x_wc_webhook_signature):
            return Response(status_code=401)
        payload = _json(body)
        async with pool.acquire() as conn:
            await _hint(conn, x_wc_webhook_resource, payload)
        return Response(status_code=200)

    return hooks


async def _hint(conn: Conn, resource: str, payload: dict[str, Any]) -> None:
    if resource == "product" and isinstance(payload.get("id"), int) and payload["id"] > 0:
        await want_refresh(conn, "product", str(payload["id"]))
    elif resource == "order":
        try:
            key = UUID(str(payload.get("shopfront_key")))
        except ValueError:
            return
        if await conn.fetchval("select 1 from orders where id = $1", key):
            await want_refresh(conn, "order", str(key))


async def _limited(request: Request) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise HTTPException(413)
    return body


def _json(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise HTTPException(400)
    return data


# -------------------------------------------------------------------- pages


def _pages(app: FastAPI, settings: Settings, app_dir: Path) -> None:
    shop = urlsplit(settings.shop_url)  # the policy knows sites, not folders
    policy = "; ".join(
        (
            "default-src 'none'",
            "script-src 'self' https://telegram.org",
            "style-src 'self' 'unsafe-inline'",  # Telegram's script sets inline styles
            "font-src 'self'",
            f"img-src 'self' data: {shop.scheme}://{shop.netloc}",
            "connect-src 'self'",
            "base-uri 'none'",
            "form-action 'none'",
            # Telegram's web clients show the Mini App in a frame.
            "frame-ancestors https://web.telegram.org https://*.telegram.org",
        )
    )

    @app.middleware("http")
    async def _headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            response = await call_next(request)
        except Exception as error:
            log.error("%s %s: %s", request.method, request.url.path, where(error))
            response = JSONResponse({"code": "broken"}, status_code=500)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/app/"):
            response.headers["Content-Security-Policy"] = policy
        else:
            response.headers["Cache-Control"] = "no-store"
        return response

    root = app_dir.resolve()

    @app.get("/app/{path:path}")
    async def mini_app(path: str) -> FileResponse:
        file = (root / path).resolve()
        if path and file.is_relative_to(root) and file.is_file():
            forever = path.startswith("assets/")
            return FileResponse(
                file,
                headers={
                    "Cache-Control": "public, max-age=31536000, immutable"
                    if forever
                    else "no-cache"
                },
            )
        if not (root / "index.html").is_file():
            raise HTTPException(404, "The Mini App has not been built")
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})
