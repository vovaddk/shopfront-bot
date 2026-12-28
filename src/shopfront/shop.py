"""The client of the bridge plugin in the shop.

Every call ends in one of three ways, and callers must treat them differently:

* a value: the shop answered;
* `Refused`: the shop answered "no", so nothing happened and repeating is pointless;
* `NoAnswer`: nobody knows whether it happened. Only a repeat with the same key can tell.
"""

import hashlib
import hmac
import secrets
import time
from base64 import b64encode
from types import TracebackType
from typing import Annotated, Any, Literal, Protocol, Self
from urllib.parse import quote, urlsplit
from uuid import UUID

import aiohttp
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

type Money = str  # a decimal string, exactly as the shop wrote it


class NoAnswer(Exception):
    """The outcome is unknown."""


class Refused(Exception):
    def __init__(self, status: int, code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code
        self.details = details or {}


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


def _php_map(value: object) -> object:
    """An empty PHP array becomes `[]` in JSON even when it stands for an object."""
    return {} if value == [] else value


class Status(_Model):
    bridge: str
    woocommerce: str
    name: str
    currency: str
    accepts_cod: bool
    webhooks_ok: bool


class Category(_Model):
    id: int
    parent_id: int
    name: str
    position: int


class _Categories(_Model):
    categories: list[Category]


class Attribute(_Model):
    key: str
    name: str
    options: list[dict[str, str]]


class Offer(_Model):
    id: int
    options: Annotated[dict[str, str], BeforeValidator(_php_map)]
    label: str
    price: Money
    regular_price: Money
    in_stock: bool
    stock_left: int | None
    image: str | None


class Product(_Model):
    id: int
    name: str
    summary: str
    description: str
    images: list[str]
    attributes: list[Attribute]
    category_ids: list[int]
    position: int
    offers: list[Offer]


class CatalogPage(_Model):
    products: list[Product]
    next_after: int | None


class QuoteLine(_Model):
    offer_id: int
    name: str
    quantity: int
    available: int | None
    unit: Money
    total: Money
    problem: Literal["gone", "out_of_stock", "less_stock"] | None = None


class ShippingRate(_Model):
    id: str
    label: str
    total: Money


class ShopQuote(_Model):
    currency: str
    lines: list[QuoteLine]
    shipping: list[ShippingRate]
    shipping_id: str | None
    items_total: Money
    total: Money


class OrderView(_Model):
    id: int = Field(gt=0)
    key: UUID
    number: str
    status: str
    revision: int
    total: Money
    currency: str
    paid: bool


class Shop(Protocol):
    async def status(self) -> Status: ...
    async def categories(self) -> list[Category]: ...
    async def catalog(self, after: int, limit: int) -> CatalogPage: ...
    async def product(self, product_id: int) -> Product | None: ...
    async def quote(self, request: dict[str, Any]) -> ShopQuote: ...
    async def place(self, key: UUID, request: dict[str, Any]) -> OrderView: ...
    async def order(self, key: UUID) -> OrderView: ...
    async def hold(self, key: UUID, minutes: int) -> OrderView: ...
    async def paid(self, key: UUID, payment: dict[str, Any]) -> OrderView: ...
    async def cancel(self, key: UUID, reason: str) -> OrderView: ...


class HttpShop:
    """Talks to `/wp-json/wc-shopfront/v1`."""

    def __init__(self, base: str, key: str, secret: str, *, timeout: float = 20) -> None:
        self._base = f"{base}/wp-json/wc-shopfront/v1"
        self._key = key
        self._secret = secret
        self._https = urlsplit(base).scheme == "https"
        self._timeout = timeout
        self._http: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> Self:
        self._http = aiohttp.ClientSession(
            headers={"User-Agent": "shopfront-bot"}, cookie_jar=aiohttp.DummyCookieJar()
        )
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._http:
            await self._http.close()

    async def status(self) -> Status:
        return _parse(Status, await self._call("GET", "/status"))

    async def categories(self) -> list[Category]:
        found = await self._call("GET", "/categories")
        return _parse(_Categories, found).categories

    async def catalog(self, after: int, limit: int) -> CatalogPage:
        query = {"after": str(after), "limit": str(limit)}
        return _parse(CatalogPage, await self._call("GET", "/catalog", query=query))

    async def product(self, product_id: int) -> Product | None:
        try:
            return _parse(Product, await self._call("GET", f"/catalog/{product_id}"))
        except Refused as error:
            # Only the bridge's own "no such product" counts. A 404 from a broken permalink or a
            # switched off plugin must not empty the catalogue.
            if error.code == "shopfront_no_product":
                return None
            raise

    async def quote(self, request: dict[str, Any]) -> ShopQuote:
        return _parse(ShopQuote, await self._call("POST", "/quote", body=request))

    async def place(self, key: UUID, request: dict[str, Any]) -> OrderView:
        return await self._order("PUT", key, "", request)

    async def order(self, key: UUID) -> OrderView:
        return await self._order("GET", key, "")

    async def hold(self, key: UUID, minutes: int) -> OrderView:
        # Telegram waits ten seconds for the whole confirmation, so this call gets half of them.
        return await self._order("POST", key, "/hold", {"minutes": minutes}, seconds=5)

    async def paid(self, key: UUID, payment: dict[str, Any]) -> OrderView:
        return await self._order("POST", key, "/paid", payment)

    async def cancel(self, key: UUID, reason: str) -> OrderView:
        return await self._order("POST", key, "/cancel", {"reason": reason})

    async def _order(
        self,
        method: str,
        key: UUID,
        action: str,
        body: dict[str, Any] | None = None,
        *,
        seconds: float | None = None,
    ) -> OrderView:
        found = await self._call(method, f"/orders/{key}{action}", body=body, seconds=seconds)
        view = _parse(OrderView, found)
        if view.key != key:
            raise NoAnswer("the shop answered about another order")
        return view

    async def _call(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        seconds: float | None = None,
    ) -> Any:
        assert self._http is not None, "use `async with`"
        url = self._base + path
        params = dict(query or {})
        auth = None
        if self._https:
            auth = aiohttp.BasicAuth(self._key, self._secret)
        else:
            # WooCommerce accepts Basic only over https; for local http it wants OAuth 1.0a.
            params |= oauth_parameters(method, url, params, self._key, self._secret)
        try:
            async with self._http.request(
                method,
                url,
                params=params,
                json=body,
                auth=auth,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=seconds or self._timeout),
            ) as response:
                try:
                    data = await response.json(content_type=None)
                except ValueError:
                    data = None
                return _outcome(response.status, data)
        except (aiohttp.ClientError, TimeoutError) as error:
            # Only the type: the text of the error can contain the signed address.
            raise NoAnswer(type(error).__name__) from None


def _outcome(status: int, data: Any) -> Any:
    if 200 <= status < 300 and isinstance(data, dict):
        return data
    code = str(data.get("code", "")) if isinstance(data, dict) else ""
    if 400 <= status < 500 and code.startswith("shopfront_"):
        raise Refused(status, code, data.get("data") if isinstance(data.get("data"), dict) else {})
    # A 401 for a revoked key or a 403 from a firewall says nothing about an earlier attempt
    # that did go through. Only a refusal written by the bridge itself is final.
    raise NoAnswer(f"http {status} {code}".rstrip())


def _parse[M: BaseModel](model: type[M], data: Any) -> M:
    try:
        return model.model_validate(data)
    except ValidationError:
        raise NoAnswer(f"the shop sent something that is not a {model.__name__}") from None


def oauth_parameters(
    method: str, url: str, query: dict[str, str], key: str, secret: str
) -> dict[str, str]:
    """OAuth 1.0a with one leg, as WooCommerce checks it."""
    params = {
        "oauth_consumer_key": key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA256",
        "oauth_timestamp": str(int(time.time())),
    }

    def enc(text: str) -> str:
        return quote(text, safe="~")

    pairs = sorted((enc(k), enc(v)) for k, v in (query | params).items())
    joined = "&".join(f"{k}={v}" for k, v in pairs)
    base = "&".join((method, enc(url), enc(joined)))
    signature = hmac.digest(f"{secret}&".encode(), base.encode(), "sha256")
    return params | {"oauth_signature": b64encode(signature).decode()}


def webhook_signature(body: bytes, secret: str) -> str:
    return b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def webhook_is_genuine(body: bytes, secret: str, given: str | None) -> bool:
    return given is not None and hmac.compare_digest(
        webhook_signature(body, secret).encode(), given.encode()
    )
