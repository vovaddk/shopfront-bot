"""A small Telegram: the Bot API methods this bot uses, and people who press buttons.

It checks what the real one checks (known methods, lengths, rights to write), forwards updates to
the webhook with the secret header, and can lose answers or say "too many requests".
"""

import asyncio
import hashlib
import hmac
import itertools
import json
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from standins.faults import Faults, listen


@dataclass
class Person:
    id: int
    first_name: str
    language_code: str = "uk"

    def json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "is_bot": False,
            "first_name": self.first_name,
            "language_code": self.language_code,
        }


@dataclass
class Sent:
    chat_id: int
    message_id: int
    text: str
    buttons: list[dict[str, Any]]
    reply_to: int | None

    def button(self, kind: str) -> dict[str, Any]:
        return next(button for button in self.buttons if kind in button)


@dataclass
class Payment:
    """How one attempt to pay ended."""

    approved: bool
    error: str = ""
    charge_id: str = ""


@dataclass
class Telegram:
    token: str = "42:TEST-stand-in"
    username: str = "shopfront_test_bot"
    faults: Faults = field(default_factory=Faults)
    chat: list[Sent] = field(default_factory=list)
    deleted: list[tuple[int, int]] = field(default_factory=list)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)
    invoices: dict[str, dict[str, Any]] = field(default_factory=dict)
    closed_to_bot: set[int] = field(default_factory=set)
    muted: set[int] = field(default_factory=set)  # groups where the bot may not write
    moved_chats: dict[int, int] = field(default_factory=dict)
    flood: deque[int] = field(default_factory=deque)
    webhook: str = ""
    secret: str = ""

    def __post_init__(self) -> None:
        self._ids = itertools.count(100)
        self._updates = itertools.count(1)
        self._answers: dict[str, asyncio.Future[tuple[bool, str]]] = {}
        self._queue: list[dict[str, Any]] = []
        self._runner: web.AppRunner | None = None
        self.url = ""

    async def start(self, port: int = 0) -> None:
        app = web.Application()
        app.router.add_route("*", "/bot{token}/{method}", self._call)
        app.router.add_get("/pay/{slug}", _invoice_page)
        self._runner, port = await listen(app, port)
        self.url = f"http://127.0.0.1:{port}"

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    # ------------------------------------------------------------ people

    def init_data(self, person: Person, *, age: int = 0, **extra: str) -> str:
        """What Telegram would hand to the Mini App, signed with the bot's token."""
        fields = {
            "query_id": "AAE" + secrets.token_hex(6),
            "user": json.dumps(person.json(), ensure_ascii=False, separators=(",", ":")),
            "auth_date": str(int(time.time()) - age),
            "signature": secrets.token_urlsafe(48),
        } | extra
        text = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        key = hmac.new(b"WebAppData", self.token.encode(), hashlib.sha256).digest()
        return urlencode(
            fields | {"hash": hmac.new(key, text.encode(), hashlib.sha256).hexdigest()}
        )

    async def say(
        self, person: Person, text: str, *, chat: int | None = None, reply_to: Sent | None = None
    ) -> dict[str, Any]:
        message = self._message(person, chat)
        message["text"] = text
        if text.startswith("/"):
            length = len(text.split(maxsplit=1)[0])
            message["entities"] = [{"type": "bot_command", "offset": 0, "length": length}]
        if reply_to:
            message["reply_to_message"] = self._message(person, reply_to.chat_id) | {
                "message_id": reply_to.message_id
            }
        return await self.deliver({"message": message})

    async def press(self, person: Person, on: Sent, data: str | None = None) -> dict[str, Any]:
        query = {
            "id": secrets.token_hex(8),
            "from": person.json(),
            "chat_instance": "1",
            "data": data or on.button("callback_data")["callback_data"],
            "message": self._message(person, on.chat_id) | {"message_id": on.message_id},
        }
        return await self.deliver({"callback_query": query})

    async def pay(self, person: Person, url: str) -> Payment:
        """The whole payment: ask the bot, and only after its "yes" report the money."""
        invoice = self.invoices[url.rpartition("/")[2]]
        answer = await self.ask_to_pay(person, invoice)
        if not answer.approved:
            return answer
        await self.report_payment(person, invoice, answer.charge_id)
        return answer

    async def ask_to_pay(self, person: Person, invoice: dict[str, Any]) -> Payment:
        query_id = secrets.token_hex(8)
        self._answers[query_id] = asyncio.get_running_loop().create_future()
        await self.deliver(
            {
                "pre_checkout_query": {
                    "id": query_id,
                    "from": person.json(),
                    "currency": invoice["currency"],
                    "total_amount": sum(price["amount"] for price in invoice["prices"]),
                    "invoice_payload": invoice["payload"],
                }
            }
        )
        try:
            ok, error = await asyncio.wait_for(self._answers[query_id], 10)
        except TimeoutError:
            return Payment(False, "the bot did not answer within ten seconds")
        return Payment(ok, error, "tg-" + secrets.token_hex(8) if ok else "")

    async def report_payment(
        self, person: Person, invoice: dict[str, Any], charge_id: str, amount: int | None = None
    ) -> dict[str, Any]:
        message = self._message(person, None)
        message["successful_payment"] = {
            "currency": invoice["currency"],
            "total_amount": sum(price["amount"] for price in invoice["prices"])
            if amount is None
            else amount,
            "invoice_payload": invoice["payload"],
            "telegram_payment_charge_id": charge_id,
            "provider_payment_charge_id": "provider-" + charge_id,
        }
        return await self.deliver({"message": message})

    async def deliver(self, update: dict[str, Any]) -> dict[str, Any]:
        """Send an update. Call it again with the result to repeat the same update."""
        update = {"update_id": next(self._updates)} | update
        if not self.webhook:
            self._queue.append(update)
            return update
        async with (
            aiohttp.ClientSession() as http,
            http.post(
                self.webhook, json=update, headers={"X-Telegram-Bot-Api-Secret-Token": self.secret}
            ) as response,
        ):
            assert response.status == 200, response.status
        return update

    def to(self, chat_id: int) -> list[Sent]:
        return [message for message in self.chat if message.chat_id == chat_id]

    def _message(self, person: Person, chat: int | None) -> dict[str, Any]:
        where: dict[str, Any] = {
            "id": person.id,
            "type": "private",
            "first_name": person.first_name,
        }
        if chat is not None and chat < 0:
            where = {"id": chat, "type": "supergroup", "title": "Managers"}
        return {
            "message_id": next(self._ids),
            "date": int(time.time()),
            "chat": where,
            "from": person.json(),
        }

    # ------------------------------------------------------------ the Bot API

    async def _call(self, request: web.Request) -> web.StreamResponse:
        if request.match_info["token"] != self.token:
            return _error(401, "Unauthorized")
        method = request.match_info["method"]
        found = getattr(self, "_do_" + method.lower(), None)
        if found is None:
            return _error(404, f"Not Found: method {method} is not known to the stand-in")
        form = {key: _value(str(value)) for key, value in (await request.post()).items()}

        async def work() -> web.Response:
            if method.startswith("send") and self.flood:
                wait = self.flood.popleft()
                return _error(429, f"Too Many Requests: retry after {wait}", {"retry_after": wait})
            self.calls.append((method, form))
            answer = await found(form)
            if isinstance(answer, web.Response):
                return answer
            return web.json_response({"ok": True, "result": answer})

        return await self.faults.serve(method, request, work)

    async def _do_getme(self, _: dict[str, Any]) -> Any:
        can = (  # the fields the documentation says only getMe returns
            "can_join_groups can_read_all_group_messages supports_guest_queries "
            "supports_inline_queries needs_inline_query_location can_connect_to_business "
            "has_main_web_app has_topics_enabled allows_users_to_create_topics has_topic_sidebar "
            "can_manage_bots supports_join_request_queries"
        )
        me = {"id": 42, "is_bot": True, "first_name": "Shop", "username": self.username}
        return me | dict.fromkeys(can.split(), False)

    async def _do_setwebhook(self, form: dict[str, Any]) -> Any:
        self.webhook, self.secret = str(form["url"]), str(form["secret_token"])
        return True

    async def _do_deletewebhook(self, _: dict[str, Any]) -> Any:
        self.webhook = ""
        return True

    async def _do_setmycommands(self, _: dict[str, Any]) -> Any:
        return True

    async def _do_setchatmenubutton(self, _: dict[str, Any]) -> Any:
        return True

    async def _do_getupdates(self, form: dict[str, Any]) -> Any:
        offset = int(form.get("offset", 0))
        self._queue = [update for update in self._queue if update["update_id"] >= offset]
        if not self._queue:
            await asyncio.sleep(0.3)
        return self._queue[:100]

    async def _do_sendmessage(self, form: dict[str, Any]) -> Any:
        chat_id, text = int(form["chat_id"]), str(form["text"])
        if chat_id in self.moved_chats:
            new = self.moved_chats[chat_id]
            return _error(
                400,
                "Bad Request: group chat was upgraded to a supergroup chat",
                {"migrate_to_chat_id": new},
            )
        if chat_id in self.closed_to_bot:
            return _error(403, "Forbidden: bot was blocked by the user")
        if chat_id in self.muted:
            return _error(400, "Bad Request: not enough rights to send text messages to the chat")
        if not 1 <= len(text) <= 4096:
            return _error(400, "Bad Request: message is too long")
        markup = form.get("reply_markup") or {}
        buttons = [button for row in markup.get("inline_keyboard", []) for button in row]
        for button in buttons:
            if len(button.get("callback_data", "").encode()) > 64:
                return _error(400, "Bad Request: BUTTON_DATA_INVALID")
            if "web_app" in button and chat_id < 0:
                return _error(400, "Bad Request: BUTTON_TYPE_INVALID")
        reply = form.get("reply_parameters") or {}
        sent = Sent(chat_id, next(self._ids), text, buttons, reply.get("message_id"))
        self.chat.append(sent)
        return {
            "message_id": sent.message_id,
            "date": int(time.time()),
            "chat": {"id": chat_id, "type": "private" if chat_id > 0 else "supergroup"},
            "text": text,
        }

    async def _do_deletemessage(self, form: dict[str, Any]) -> Any:
        place = (int(form["chat_id"]), int(form["message_id"]))
        self.chat = [m for m in self.chat if (m.chat_id, m.message_id) != place]
        self.deleted.append(place)
        return True

    async def _do_answercallbackquery(self, form: dict[str, Any]) -> Any:
        self.alerts.append(str(form.get("text", "")))
        return True

    async def _do_createinvoicelink(self, form: dict[str, Any]) -> Any:
        total = sum(price["amount"] for price in form["prices"])
        if not form.get("provider_token"):
            return _error(400, "Bad Request: PAYMENT_PROVIDER_INVALID")
        # The real limits are about 1 and 10000 US dollars; these are the ones for hryvnias.
        if form["currency"] == "UAH" and not 4122 <= total <= 41_216_853:
            return _error(400, "Bad Request: CURRENCY_TOTAL_AMOUNT_INVALID")
        slug = secrets.token_urlsafe(9)
        self.invoices[slug] = form
        return f"{self.url}/pay/{slug}"

    async def _do_answerprecheckoutquery(self, form: dict[str, Any]) -> Any:
        waiting = self._answers.get(str(form["pre_checkout_query_id"]))
        if waiting is None:
            return _error(400, "Bad Request: query is too old")
        if not waiting.done():
            waiting.set_result((form["ok"] is True, str(form.get("error_message", ""))))
        return True


async def _invoice_page(_: web.Request) -> web.Response:
    return web.Response(text="An invoice of the stand-in. Nothing can be paid here.")


def _value(text: str) -> Any:
    """aiogram sends a form: numbers and objects arrive as JSON, plain strings as they are."""
    if text[:1] in "{[" or text in ("true", "false"):
        try:
            return json.loads(text)
        except ValueError:
            return text
    return text


def _error(code: int, text: str, parameters: dict[str, int] | None = None) -> web.Response:
    body = {"ok": False, "error_code": code, "description": text}
    return web.json_response(body | ({"parameters": parameters} if parameters else {}), status=code)
