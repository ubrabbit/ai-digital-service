"""Single-worker HTTP service. Only the collector talks to data providers."""

import argparse
import asyncio
import ipaddress
import logging
import math
import time
from collections import Counter, deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers.polymarket import PolymarketProvider

from .forecast import SOURCES, forecast, periods
from .sources import history, market_quote

LOG = logging.getLogger("uvicorn.error")
Snapshot = dict[tuple[str, str], dict]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RateLimit:
    """At most 600 retained hits across all peers. Called on one event loop."""

    def __init__(self) -> None:
        self.hits: deque[tuple[float, str]] = deque()
        self.counts: Counter[str] = Counter()

    def retry_after(self, peer: str, now: float) -> int:
        while self.hits and self.hits[0][0] <= now - 60:
            _, key = self.hits.popleft()
            self.counts[key] -= 1
            if not self.counts[key]:
                del self.counts[key]
        if len(self.hits) >= 600:
            return math.ceil(self.hits[0][0] + 60 - now)
        if self.counts[peer] >= 30:
            oldest = next(t for t, key in self.hits if key == peer)
            return math.ceil(oldest + 60 - now)
        self.hits.append((now, peer))
        self.counts[peer] += 1
        return 0


def collect(asset: str, now: datetime) -> Snapshot:
    days, weeks = periods(asset, now)
    prices = history(asset)
    result = {}
    for horizon, dates in (("day", days), ("week", weeks)):
        try:
            record = forecast(asset, horizon, prices, dates)
        except ValueError as error:
            LOG.warning("%s %s unavailable: %s", asset, horizon, error)
            continue
        record["generated_at"] = utcnow().isoformat()
        result[asset, horizon] = record
    return result


def current(record: dict | None, now: datetime) -> bool:
    return record is not None and now < datetime.fromisoformat(record["expires_at"])


async def refresh_once(records: Snapshot) -> None:
    for asset in SOURCES:
        now = utcnow()
        pending = [
            h for h in ("day", "week") if not current(records.get((asset, h)), now)
        ]
        if not pending:
            continue
        try:
            fresh = await asyncio.to_thread(collect, asset, now)
            for horizon in pending:
                key = asset, horizon
                if key in fresh:
                    records[key] = fresh[key]
        except Exception:
            LOG.exception("Failed to collect %s", asset)
    gold = records.get(("gold", "day"))
    if gold and current(gold, utcnow()):
        try:
            provider = PolymarketProvider(
                UrllibJsonClient(timeout_seconds=6, retry_attempts=1)
            )
            gold["polymarket"] = await asyncio.to_thread(
                market_quote, provider, gold["target"], utcnow()
            )
        except Exception:
            LOG.exception("Gold market quote unavailable")


async def refresh(records: Snapshot) -> None:
    while True:
        await refresh_once(records)
        await asyncio.sleep(300)


def create_app(
    records: Snapshot | None = None, *, clock: Callable[[], datetime] = utcnow
) -> Starlette:
    live = records is None
    cache = {} if live else records
    limiter = RateLimit()

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(refresh(cache)) if live else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def lookup(request: Request) -> JSONResponse:
        asset = request.path_params["asset"]
        horizon = request.path_params["horizon"]
        if asset not in SOURCES or horizon not in {"day", "week"}:
            return JSONResponse({"error": "unknown_forecast"}, 404)
        item = cache.get((asset, horizon))
        now = clock()
        if not current(item, now):
            return JSONResponse(
                {"error": "forecast_unavailable"}, 503, headers={"Retry-After": "60"}
            )
        data = {**item, "polymarket": item.get("polymarket")}
        quote = data["polymarket"]
        if (
            quote
            and (now - datetime.fromisoformat(quote["quoted_at"])).total_seconds() > 900
        ):
            data["polymarket"] = None
        return JSONResponse(
            data,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    app = Starlette(
        routes=[
            Route("/v1/forecast/{asset}/{horizon}", lookup),
            Route("/healthz", health),
        ],
        lifespan=lifespan,
    )
    app.router.redirect_slashes = False

    async def guard(request: Request, call_next):
        peer = request.client.host if request.client else "unknown"
        if ":" in peer:
            address = ipaddress.IPv6Address(peer)
            peer = str(
                address.ipv4_mapped
                or ipaddress.IPv6Network((address, 64), strict=False)
            )
        delay = limiter.retry_after(peer, time.monotonic())
        if delay:
            return JSONResponse(
                {"error": "rate_limited"}, 429, headers={"Retry-After": str(delay)}
            )
        if request.method != "GET":
            return JSONResponse({"error": "get_only"}, 405, headers={"Allow": "GET"})
        if (
            request.scope["query_string"]
            or len(request.scope["path"]) > 100
            or "transfer-encoding" in request.headers
            or request.headers.get("content-length", "0") != "0"
        ):
            return JSONResponse({"error": "invalid_request"}, 400)
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=guard)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    uvicorn.run(
        create_app(),
        host=args.host,
        port=args.port,
        workers=1,
        proxy_headers=False,
        ws="none",
        http="h11",
        h11_max_incomplete_event_size=8192,
        server_header=False,
        limit_concurrency=128,
        backlog=128,
        timeout_keep_alive=3,
        access_log=False,
    )
