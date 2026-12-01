"""
Local HTTP/HTTPS fixture server for end-to-end tests.

It listens on 127.0.0.1 only and reproduces the situations a status checker
meets in the wild: success codes, redirect chains and loops, client and
server errors, rate limiting with Retry-After, slow responses, connection
resets, an untrusted TLS certificate, very large and non-HTML bodies.

``StaticResolver`` maps host names (including IDN host names, which arrive
in punycode) to 127.0.0.1 so tests can use realistic URLs.

Usage::

    async with FixtureServer() as server:
        url = server.url("/status/404")
"""

import asyncio
import ssl
from collections import defaultdict
from typing import Dict, List, Optional

from aiohttp import web
from aiohttp.abc import AbstractResolver

try:  # trustme is a dev dependency; HTTPS fixtures are skipped without it
    import trustme
except ImportError:  # pragma: no cover
    trustme = None


class StaticResolver(AbstractResolver):
    """Resolve a fixed set of host names; everything else fails like NXDOMAIN."""

    def __init__(self, mapping: Dict[str, str]):
        self.mapping = {self._key(host): ip for host, ip in mapping.items()}
        self.lookups: List[str] = []

    @staticmethod
    def _key(host: str) -> str:
        return host.encode("idna").decode("ascii").lower() if not host.isascii() else host.lower()

    async def resolve(self, host, port=0, family=0):
        self.lookups.append(host)
        ip = self.mapping.get(host.lower())
        if ip is None:
            import socket

            raise socket.gaierror(-2, f"Name or service not known: {host}")
        return [
            {
                "hostname": host,
                "host": ip,
                "port": port,
                "family": 2 if ":" not in ip else 10,
                "proto": 0,
                "flags": 0,
            }
        ]

    async def close(self):
        return None


class FixtureServer:
    """aiohttp application with one route per scenario."""

    LARGE_BODY_BYTES = 50 * 1024 * 1024

    def __init__(self, https: bool = True):
        self.https = https and trustme is not None
        self.port: Optional[int] = None
        self.tls_port: Optional[int] = None
        self.in_flight = 0
        self.max_in_flight = 0
        self.in_flight_by_host: Dict[str, int] = defaultdict(int)
        self.max_in_flight_by_host: Dict[str, int] = defaultdict(int)
        self.hits: Dict[str, int] = defaultdict(int)
        self.total_requests = 0
        self.large_bytes_sent = 0
        self._runner: Optional[web.AppRunner] = None
        self.ca = trustme.CA() if self.https else None

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #

    async def start(self) -> "FixtureServer":
        app = web.Application(middlewares=[self._track])
        app.add_routes(
            [
                web.get("/ok", self.ok),
                web.get("/created", self.created),
                web.get("/no-content", self.no_content),
                web.get("/status/{code}", self.status),
                web.get("/redirect/{hops}", self.redirect_chain),
                web.get("/redirect-code/{code}", self.redirect_code),
                web.get("/redirect-relative", self.redirect_relative),
                web.get("/redirect-to", self.redirect_to),
                web.get("/loop-a", self.loop_a),
                web.get("/loop-b", self.loop_b),
                web.get("/rate-limited", self.rate_limited),
                web.get("/unavailable", self.unavailable),
                web.get("/slow", self.slow),
                web.get("/slow-body", self.slow_body),
                web.get("/reset", self.reset),
                web.get("/large", self.large),
                web.get("/pdf", self.pdf),
                web.get("/json", self.json),
                web.get("/image", self.image),
                web.get("/unicode/{name}", self.ok),
                web.get("/bulk/{n}", self.bulk),
            ]
        )
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.5)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0, backlog=2048)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        if self.https:
            context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            cert = self.ca.issue_cert("localhost", "127.0.0.1", "secure.example.net")
            cert.configure_cert(context)
            tls_site = web.TCPSite(self._runner, "127.0.0.1", 0, ssl_context=context)
            await tls_site.start()
            self.tls_port = tls_site._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def __aenter__(self) -> "FixtureServer":
        return await self.start()

    async def __aexit__(self, *exc_info) -> None:
        await self.stop()

    def url(self, path: str, host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.port}{path}"

    def tls_url(self, path: str, host: str = "127.0.0.1") -> str:
        return f"https://{host}:{self.tls_port}{path}"

    # ------------------------------------------------------------------ #
    # instrumentation
    # ------------------------------------------------------------------ #

    @web.middleware
    async def _track(self, request: web.Request, handler):
        host = request.host.rsplit(":", 1)[0]
        self.total_requests += 1
        self.hits[request.path_qs] += 1
        self.in_flight += 1
        self.in_flight_by_host[host] += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        self.max_in_flight_by_host[host] = max(self.max_in_flight_by_host[host], self.in_flight_by_host[host])
        try:
            return await handler(request)
        finally:
            self.in_flight -= 1
            self.in_flight_by_host[host] -= 1

    def reset_counters(self) -> None:
        self.in_flight = 0
        self.max_in_flight = 0
        self.in_flight_by_host.clear()
        self.max_in_flight_by_host.clear()
        self.hits.clear()
        self.total_requests = 0

    # ------------------------------------------------------------------ #
    # handlers
    # ------------------------------------------------------------------ #

    async def ok(self, request):
        return web.Response(text="<html><body>OK</body></html>", content_type="text/html")

    async def bulk(self, request):
        delay = float(request.query.get("delay", "0"))
        if delay:
            await asyncio.sleep(delay)
        return web.Response(text="ok", content_type="text/plain")

    async def created(self, request):
        return web.Response(status=201, text="created")

    async def no_content(self, request):
        return web.Response(status=204)

    async def status(self, request):
        code = int(request.match_info["code"])
        return web.Response(status=code, text=f"status {code}")

    async def redirect_chain(self, request):
        hops = int(request.match_info["hops"])
        if hops <= 0:
            raise web.HTTPFound("/ok")
        raise web.HTTPFound(f"/redirect/{hops - 1}")

    async def redirect_code(self, request):
        code = int(request.match_info["code"])
        return web.Response(status=code, headers={"Location": "/ok"})

    async def redirect_relative(self, request):
        return web.Response(status=302, headers={"Location": "ok"})

    async def redirect_to(self, request):
        return web.Response(status=302, headers={"Location": request.query["target"]})

    async def loop_a(self, request):
        raise web.HTTPFound("/loop-b")

    async def loop_b(self, request):
        raise web.HTTPFound("/loop-a")

    async def rate_limited(self, request):
        """429 with Retry-After until the URL has been hit ``succeed_after`` times."""
        succeed_after = int(request.query.get("succeed_after", "0"))
        retry_after = request.query.get("retry_after", "1")
        if succeed_after and self.hits[request.path_qs] >= succeed_after:
            return web.Response(text="finally ok")
        return web.Response(status=429, text="slow down", headers={"Retry-After": retry_after})

    async def unavailable(self, request):
        headers = {}
        if "retry_after" in request.query:
            headers["Retry-After"] = request.query["retry_after"]
        return web.Response(status=503, text="maintenance", headers=headers)

    async def slow(self, request):
        await asyncio.sleep(float(request.query.get("delay", "5")))
        return web.Response(text="finally")

    async def slow_body(self, request):
        response = web.StreamResponse()
        response.content_type = "text/plain"
        await response.prepare(request)
        try:
            for _ in range(50):
                await response.write(b"x" * 1024)
                await asyncio.sleep(0.2)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return response

    async def reset(self, request):
        transport = request.transport
        if transport is not None:
            transport.abort()  # drop the TCP connection without a response
        await asyncio.sleep(0.05)
        return web.Response(text="never sent")

    async def large(self, request):
        response = web.StreamResponse()
        response.content_type = "application/octet-stream"
        response.content_length = self.LARGE_BODY_BYTES
        await response.prepare(request)
        chunk = b"\0" * (256 * 1024)
        try:
            sent = 0
            while sent < self.LARGE_BODY_BYTES:
                await response.write(chunk)
                sent += len(chunk)
                self.large_bytes_sent += len(chunk)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return response

    async def pdf(self, request):
        return web.Response(body=b"%PDF-1.4\n%fixture\n", content_type="application/pdf")

    async def json(self, request):
        return web.json_response({"ok": True})

    async def image(self, request):
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
            b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01"
            b"\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        return web.Response(body=png, content_type="image/png")


FIXTURE_HOSTS = {
    "ok.example.net": "127.0.0.1",
    "secure.example.net": "127.0.0.1",
    "münchen.example.net": "127.0.0.1",
    "bücher.example.net": "127.0.0.1",
    "例え.example.net": "127.0.0.1",
    "internal.example.net": "10.0.0.5",
}


def fixture_resolver(extra: Optional[Dict[str, str]] = None) -> StaticResolver:
    mapping = dict(FIXTURE_HOSTS)
    mapping.update(extra or {})
    return StaticResolver(mapping)


class ThreadedFixtureServer:
    """Run a :class:`FixtureServer` on its own event loop in a background thread."""

    def __init__(self, https: bool = True):
        import threading

        self.server = FixtureServer(https=https)
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="fixture-server", daemon=True)
        self._error: Optional[BaseException] = None

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self.server.start())
        except BaseException as exc:  # pragma: no cover - surfaced in start()
            self._error = exc
            self._ready.set()
            return
        self._ready.set()
        self._loop.run_forever()
        self._loop.run_until_complete(self.server.stop())
        pending = asyncio.all_tasks(self._loop)
        for task in pending:
            task.cancel()
        self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self._loop.close()

    def start(self) -> "ThreadedFixtureServer":
        self._thread.start()
        self._ready.wait(timeout=30)
        if self._error is not None:
            raise self._error
        return self

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=30)

    def __getattr__(self, name):
        return getattr(self.server, name)
