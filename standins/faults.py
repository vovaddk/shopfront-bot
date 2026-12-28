"""Ways for a server to misbehave on request, so that a test can choose the exact moment."""

import asyncio
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from typing import Literal

from aiohttp import web

type Fault = Literal["lost", "down", "500"]


class Gate:
    """Holds one request. The test waits for `reached`, changes the world, then opens the gate."""

    def __init__(self) -> None:
        self._reached = asyncio.Event()
        self._open = asyncio.Event()

    async def reached(self) -> None:
        await asyncio.wait_for(self._reached.wait(), 10)

    def open(self) -> None:
        self._open.set()

    async def stop_here(self) -> None:
        self._reached.set()
        await asyncio.wait_for(self._open.wait(), 30)


class Faults:
    def __init__(self) -> None:
        self._faults: dict[str, deque[Fault]] = defaultdict(deque)
        self._before: dict[str, deque[Gate]] = defaultdict(deque)
        self._after: dict[str, deque[Gate]] = defaultdict(deque)

    def fail(self, name: str, *faults: Fault) -> None:
        """`lost`: the work is done, the answer never arrives. `down`: nothing is done."""
        self._faults[name].extend(faults)

    def pause_before(self, name: str) -> Gate:
        gate = Gate()
        self._before[name].append(gate)
        return gate

    def pause_after(self, name: str) -> Gate:
        """The work is done, but the answer waits."""
        gate = Gate()
        self._after[name].append(gate)
        return gate

    async def serve(
        self, name: str, request: web.Request, work: Callable[[], Awaitable[web.Response]]
    ) -> web.StreamResponse:
        fault = self._faults[name].popleft() if self._faults[name] else None
        if self._before[name]:
            await self._before[name].popleft().stop_here()
        if fault == "down":
            return _hang_up(request)
        if fault == "500":
            return web.Response(status=500, text="<h1>Internal Server Error</h1>")
        response = await work()
        if self._after[name]:
            await self._after[name].popleft().stop_here()
        return _hang_up(request) if fault == "lost" else response


def _hang_up(request: web.Request) -> web.Response:
    if request.transport is not None:
        request.transport.close()
    return web.Response()


async def listen(app: web.Application, port: int = 0) -> tuple[web.AppRunner, int]:
    """Start on this computer only. Port 0 picks a free one."""
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    address = runner.addresses[0]
    return runner, int(address[1])
