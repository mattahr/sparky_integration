"""A fake Sparky that answers like the /api/v1 contract.

It runs as a real aiohttp server with TLS on 127.0.0.1, so the client is
tested over the same network stack as in production. Tests control its state:
the key and its level, error answers per path, the notices and the stream.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import copy
from dataclasses import dataclass, field
import datetime as dt
import ipaddress
import json
import socket
import ssl
from typing import Any

from aiohttp import web

API_KEY = "sparky_" + "k3y" * 15
SPARKY_ID = "9f1c2b7e4a6d4e0f8b3a5c7d9e1f2a3b"

KEY_INFO: dict[str, Any] = {
    "name": "Home Assistant",
    "level": "read_stop",
    "addresses": ["192.168.1.20"],
    "on_wrong_address": "disable",
    "created": "2026-12-27T10:00:00Z",
    "sparky": {"id": SPARKY_ID, "name": "sparky.example.org"},
}

SUMMARY: dict[str, Any] = {
    "version": "1.4.0",
    "protection_ok": True,
    "internet_on": True,
    "components": {
        "panel": {"ok": True, "since": "2026-12-27T08:00:00Z"},
        "edge_internal": {"ok": True, "since": "2026-12-27T08:00:02Z"},
        "edge_external": {"ok": True, "since": "2026-12-27T08:00:02Z"},
        "crowdsec": {"ok": True, "since": "2026-12-27T08:00:10Z"},
        "appsec": {"ok": True, "since": None},
        "authelia": {"ok": True, "since": "2026-12-27T08:00:05Z"},
    },
    "certificates": {
        "total": 12,
        "expiring": 0,
        "failing": 0,
        "next_expiry": "2027-02-01T00:00:00Z",
    },
    "hosts": {"total": 9, "with_problems": 0},
    "last_hour": {
        "requests": 812,
        "stopped": 37,
        "server_errors": 0,
        "signed_in": 120,
        "p95_ms": 210,
    },
    "bans": {
        "active": 1834,
        "by_origin": {
            "scenario": 12,
            "appsec": 3,
            "manual": 2,
            "trap": 5,
            "central": 1812,
            "lists": 0,
            "console": 0,
            "other": 0,
        },
    },
    "notices": {"last_id": 812, "unread": 2, "unread_critical": 0},
    "backup": {"last_ok": "2026-12-27T02:30:40Z", "last_failed": None},
    "disk_free_bytes": 52345678901,
}

HOSTS: dict[str, Any] = {
    "period": "1h",
    "from": "2026-12-27T09:30:00Z",
    "hosts": [
        {
            "id": 3,
            "name": "moln.example.org",
            "requests": 1200,
            "stopped": 14,
            "server_errors": 0,
            "signed_in": 300,
            "p50_ms": 42,
            "p95_ms": 180,
            "problem": None,
        }
    ],
}

COUNTRIES: dict[str, Any] = {
    "period": "1d",
    "from": "2026-12-26T10:30:00Z",
    "countries": [
        {"code": "SE", "requests": 15000, "stopped": 20, "visitors": 31},
        {"code": "DE", "requests": 900, "stopped": 40, "visitors": 7},
        {"code": "US", "requests": 450, "stopped": 120, "visitors": 12},
    ],
}

TRAFFIC: dict[str, Any] = {
    "period": "1d",
    "from": "2026-12-26T10:35:00Z",
    "step_s": 300,
    "totals": {
        "requests": 19500,
        "stopped": 410,
        "server_errors": 3,
        "signed_in": 2100,
        "bans": 14,
        "p95_ms": 190,
    },
    "points": [],
}

UPDATES: dict[str, Any] = {
    "versions": {
        "sparky": "1.4.0",
        "crowdsec": "v1.7.4",
        "authelia": "v4.39.15",
        "caddy": "v2.11.9",
    },
    "vulnerabilities": {
        "enabled": True,
        "found": 0,
        "checked": "2026-12-27T04:00:00Z",
    },
    "sources": {
        "crowdsec_rules": {
            "automatic": True,
            "updated": "2026-12-27T04:00:12Z",
            "ok": True,
            "last_try": "2026-12-27T04:00:12Z",
        },
        "country_database": {
            "automatic": True,
            "updated": "2026-12-01T00:00:00Z",
            "ok": None,
            "last_try": None,
        },
        "cloudflare_networks": {
            "automatic": True,
            "updated": "2026-12-24T00:00:00Z",
            "ok": True,
            "last_try": "2026-12-24T03:10:00Z",
        },
        "bot_list": {
            "automatic": False,
            "updated": None,
            "ok": None,
            "last_try": None,
        },
    },
}

NOTICE: dict[str, Any] = {
    "id": 812,
    "source": "sparky",
    "version": 1,
    "kind": "guess_banned",
    "level": "warning",
    "subject": "authelia 203.0.113.5",
    "address": "203.0.113.5",
    "message": "203.0.113.5 was banned for guessing passwords in Authelia.",
    "at": "2026-12-27T10:30:15Z",
    "test": False,
    "country": "SE",
    "network_owner": "Example Net",
    "requests_last_hour": 120,
    "stopped_last_hour": 14,
}

CLOSE = object()


def utc_iso(when: dt.datetime) -> str:
    """Format a time like Sparky does."""
    return when.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Failure:
    """An error answer that a path gives instead of its normal answer."""

    status: int
    code: str
    reason: str | None = None
    message: str = "Fake failure"
    retry_after: str | None = None
    times: int | None = None


@dataclass
class Seen:
    """A request the fake has received."""

    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: Any


@dataclass
class FakeState:
    """Everything a test can change in the fake."""

    key: str = API_KEY
    level: str = "read_stop"
    sparky_id: str = SPARKY_ID
    sparky_name: str | None = "sparky.example.org"
    # When set, /api/v1/key answers with exactly this.
    key_answer: dict[str, Any] | None = None
    summary: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(SUMMARY))
    hosts: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(HOSTS))
    countries: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(COUNTRIES))
    # The answer per period; a period that is not there gets TRAFFIC.
    traffic: dict[str, dict[str, Any]] = field(default_factory=dict)
    updates: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(UPDATES))
    notices: list[dict[str, Any]] = field(default_factory=list)
    bans: dict[str, str] = field(default_factory=dict)
    failures: dict[str, list[Failure]] = field(default_factory=dict)
    requests: list[Seen] = field(default_factory=list)
    streams: list[asyncio.Queue[Any]] = field(default_factory=list)
    stream_connections: int = 0
    stream_changed: asyncio.Event = field(default_factory=asyncio.Event)
    # Called with every request as it arrives, before it is answered.
    on_request: Callable[[Seen], None] | None = None

    def fail(
        self,
        path: str,
        status: int,
        code: str,
        *,
        reason: str | None = None,
        message: str = "Fake failure",
        retry_after: str | None = None,
        times: int | None = None,
    ) -> None:
        """Answer the path with an error, `times` times or until cleared."""
        self.failures.setdefault(path, []).append(
            Failure(status, code, reason, message, retry_after, times)
        )

    def clear_failures(self) -> None:
        """Answer normally again."""
        self.failures.clear()

    def add_notice(self, **overrides: Any) -> dict[str, Any]:
        """Add a notice with the next id, and return it."""
        notice = copy.deepcopy(NOTICE)
        notice["id"] = max((n["id"] for n in self.notices), default=NOTICE["id"]) + 1
        notice["at"] = utc_iso(dt.datetime.now(dt.UTC))
        notice.update(overrides)
        self.notices.append(notice)
        return notice

    def calls(self, path: str) -> list[Seen]:
        """Return the requests to a path."""
        return [seen for seen in self.requests if seen.path == path]

    async def send(self, event: str, data: Any, event_id: int | None = None) -> None:
        """Send an event on every open stream."""
        for queue in list(self.streams):
            await queue.put((event, data, event_id))

    async def send_notice(self, notice: dict[str, Any]) -> None:
        """Send a notice on every open stream, as Sparky does."""
        await self.send("notice", notice, notice["id"])

    async def close_streams(self) -> None:
        """End every open stream, as a restart of Sparky does."""
        for queue in list(self.streams):
            await queue.put(CLOSE)

    async def wait_for_streams(self, connections: int) -> None:
        """Wait until the stream has been opened `connections` times."""
        async with asyncio.timeout(5):
            while self.stream_connections < connections or not self.streams:
                self.stream_changed.clear()
                await self.stream_changed.wait()


def _error(status: int, code: str, reason: str | None, message: str) -> web.Response:
    body = {"code": code, "reason": reason, "field": None, "message": message}
    return web.json_response(body, status=status)


class FakeSparky:
    """A fake Sparky on 127.0.0.1 with TLS."""

    def __init__(self, server_context: ssl.SSLContext, fingerprint: str) -> None:
        """Create the fake; `start` opens the port."""
        self.state = FakeState()
        self.fingerprint = fingerprint
        self.port = 0
        self._context = server_context
        self._runner: web.AppRunner | None = None

    @property
    def url(self) -> str:
        """The address in IP form, as the owner would type it."""
        return f"https://127.0.0.1:{self.port}"

    async def start(self) -> None:
        """Start listening on a free port."""
        app = web.Application(middlewares=[self._middleware])
        app.router.add_get("/api/v1/key", self._key)
        app.router.add_get("/api/v1/summary", self._summary)
        app.router.add_get("/api/v1/hosts", self._hosts)
        app.router.add_get("/api/v1/countries", self._countries)
        app.router.add_get("/api/v1/traffic", self._traffic)
        app.router.add_get("/api/v1/updates", self._updates)
        app.router.add_get("/api/v1/notices", self._notices)
        app.router.add_get("/api/v1/events", self._events)
        app.router.add_post("/api/v1/bans", self._ban)
        app.router.add_post("/api/v1/updates", self._fetch)
        app.router.add_post("/api/v1/reload", self._reload)
        self._runner = web.AppRunner(
            app, shutdown_timeout=0.5, handler_cancellation=True, access_log=None
        )
        await self._runner.setup()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        site = web.SockSite(self._runner, sock, ssl_context=self._context)
        await site.start()

    async def stop(self) -> None:
        """Close every stream and stop listening."""
        await self.state.close_streams()
        if self._runner is not None:
            await self._runner.cleanup()

    @web.middleware
    async def _middleware(
        self, request: web.Request, handler: Any
    ) -> web.StreamResponse:
        state = self.state
        body: Any = None
        if request.can_read_body:
            try:
                body = await request.json()
            except ValueError:
                body = await request.text()
        seen = Seen(
            request.method,
            request.path,
            dict(request.query),
            dict(request.headers),
            body,
        )
        state.requests.append(seen)
        if state.on_request is not None:
            state.on_request(seen)
        for path in (request.path, "*"):
            failures = state.failures.get(path)
            if not failures:
                continue
            failure = failures[0]
            if failure.times is not None:
                failure.times -= 1
                if failure.times <= 0:
                    failures.pop(0)
            response = _error(
                failure.status, failure.code, failure.reason, failure.message
            )
            if failure.retry_after is not None:
                response.headers["Retry-After"] = failure.retry_after
            return response
        if request.headers.get("Authorization") != f"Bearer {state.key}":
            return _error(401, "unauthenticated", None, "Unknown key.")
        return await handler(request)

    async def _key(self, request: web.Request) -> web.Response:
        if self.state.key_answer is not None:
            return web.json_response(self.state.key_answer)
        info = copy.deepcopy(KEY_INFO)
        info["level"] = self.state.level
        info["sparky"] = {"id": self.state.sparky_id, "name": self.state.sparky_name}
        return web.json_response(info)

    async def _summary(self, request: web.Request) -> web.Response:
        return web.json_response(self.state.summary)

    async def _hosts(self, request: web.Request) -> web.Response:
        return web.json_response(self.state.hosts)

    async def _traffic(self, request: web.Request) -> web.Response:
        period = request.query["period"]
        return web.json_response(self.state.traffic.get(period, TRAFFIC))

    async def _updates(self, request: web.Request) -> web.Response:
        return web.json_response(self.state.updates)

    async def _countries(self, request: web.Request) -> web.Response:
        return web.json_response(self.state.countries)

    async def _notices(self, request: web.Request) -> web.Response:
        limit = int(request.query.get("limit", "50"))
        if not 1 <= limit <= 200:
            return _error(400, "invalid", None, "limit")
        notices = sorted(self.state.notices, key=lambda n: n["id"])
        if "after" in request.query:
            after = int(request.query["after"])
            page = [n for n in notices if n["id"] > after][:limit]
        else:
            page = notices[-limit:]
        return web.json_response({"notices": page})

    async def _events(self, request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
        )
        await response.prepare(request)
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self.state.streams.append(queue)
        self.state.stream_connections += 1
        self.state.stream_changed.set()
        try:
            await response.write(b": connected\n\n")
            while (item := await queue.get()) is not CLOSE:
                event, data, event_id = item
                text = data if isinstance(data, str) else json.dumps(data)
                lines = [f"event: {event}"]
                if event_id is not None:
                    lines.append(f"id: {event_id}")
                lines.extend(f"data: {line}" for line in text.split("\n"))
                await response.write(("\n".join(lines) + "\n\n").encode())
        except ConnectionResetError:
            pass
        finally:
            self.state.streams.remove(queue)
            self.state.stream_changed.set()
        return response

    def _refuse_action(self, request: web.Request) -> web.Response | None:
        if request.headers.get("X-Sparky") != "1":
            return _error(403, "csrf", None, "X-Sparky is missing.")
        if self.state.level != "read_stop":
            return _error(403, "level", None, "The key may only read.")
        return None

    async def _fetch(self, request: web.Request) -> web.Response:
        if (refusal := self._refuse_action(request)) is not None:
            return refusal
        source = (await request.json())["source"]
        if not self.state.updates["sources"][source]["automatic"]:
            return _error(409, "fetch_off", None, "The fetch is turned off.")
        return web.json_response({"source": source}, status=202)

    async def _reload(self, request: web.Request) -> web.Response:
        if (refusal := self._refuse_action(request)) is not None:
            return refusal
        return web.json_response({"protection": "ok"})

    async def _ban(self, request: web.Request) -> web.Response:
        if request.headers.get("X-Sparky") != "1":
            return _error(403, "csrf", None, "X-Sparky is missing.")
        if self.state.level != "read_stop":
            return _error(403, "level", None, "The key may only read.")
        body = await request.json()
        address = body.get("address")
        try:
            ipaddress.IPv4Address(address)
        except ValueError:
            return _error(400, "invalid", None, "address")
        if address in self.state.bans:
            return web.json_response(
                {
                    "address": address,
                    "until": self.state.bans[address],
                    "already_banned": True,
                }
            )
        hours = body.get("hours", 4)
        until = utc_iso(dt.datetime.now(dt.UTC) + dt.timedelta(hours=hours))
        self.state.bans[address] = until
        return web.json_response(
            {"address": address, "until": until, "already_banned": False}, status=201
        )
