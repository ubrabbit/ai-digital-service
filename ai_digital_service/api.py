"""Single-worker HTTP service. Only the collector talks to data providers."""

import argparse
import asyncio
import ipaddress
import math
import time
from collections import Counter, deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .archive import Archive
from .collector import Collector, Snapshot, current, utcnow
from .factors import WINDOWS
from .instruments import ASSETS, HORIZONS, SLOTS
from .sessions import SHANGHAI, slots

BOARD_FIELDS = (
    "asset",
    "horizon",
    "target",
    "as_of",
    "reference_close",
    "generated_at",
    "expires_at",
    "p_up",
    "p_down",
    "move",
    "risk",
    "matched",
    "train_n",
)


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


def create_app(
    records: Snapshot | None = None,
    *,
    clock: Callable[[], datetime] = utcnow,
    archive: Archive | None = None,
) -> Starlette:
    if records is None and archive is None:
        archive = Archive(
            Path.home() / ".local/share/ai-digital-service/archive.sqlite3"
        )
    collector = Collector(archive, clock) if records is None else None
    cache = collector.records if collector else records
    limiter = RateLimit()

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(collector.run()) if collector else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def published(asset: str, now: datetime) -> dict:
        try:
            plan = slots(asset, now)
        except ValueError:
            return {
                name: {
                    "status": "calendar_unavailable",
                    "asset": asset,
                    "horizon": name,
                }
                for name in SLOTS
            }
        for name, slot in plan.items():
            item = cache.get((asset, name))
            if slot["status"] != "unavailable" or not current(item, now):
                continue
            if (
                item["target"] != slot["target"]
                or item["requested_date"] != slot["requested_date"]
            ):
                continue
            if item["scheduled_at"] == slot["scheduled_at"]:
                plan[name] = item
            elif name in ("next_monday", "next_friday"):
                # Keep the last genuine issue for this target while the next
                # finalized bar is still in transit. Never relabel its cutoff.
                plan[name] = {**item, "refresh_pending": True}
        return plan

    async def forecasts(request: Request) -> JSONResponse:
        asset = request.path_params.get("asset")
        if asset is not None and asset not in ASSETS:
            return JSONResponse({"error": "unknown_forecast"}, 404)
        now = clock()
        meta = {
            "timezone": SHANGHAI.key,
            "server_time": now.astimezone(SHANGHAI).isoformat(),
        }
        assets = {
            key: {**ASSETS[key]._asdict(), "forecasts": published(key, now)}
            for key in ([asset] if asset else ASSETS)
        }
        body = (
            {**meta, "asset": asset, **assets[asset]}
            if asset
            else {**meta, "assets": assets}
        )
        if not any(
            slot["status"] == "ready"
            for row in assets.values()
            for slot in row["forecasts"].values()
        ):
            return JSONResponse(body, 503, headers={"Retry-After": "60"})
        return JSONResponse(body)

    async def lookup(request: Request) -> JSONResponse:
        asset = request.path_params["asset"]
        horizon = request.path_params["horizon"]
        if asset not in ASSETS or horizon not in HORIZONS:
            return JSONResponse({"error": "unknown_forecast"}, 404)
        now = clock()
        if horizon in SLOTS:
            slot = published(asset, now)[horizon]
            if slot["status"] in ("unavailable", "calendar_unavailable"):
                return JSONResponse(slot, 503, headers={"Retry-After": "60"})
            return JSONResponse(slot)
        item = cache.get((asset, horizon))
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
        return JSONResponse(data)

    async def history(request: Request) -> JSONResponse:
        asset, horizon = request.path_params["asset"], request.path_params["horizon"]
        if asset not in ASSETS or horizon not in HORIZONS:
            return JSONResponse({"error": "unknown_forecast"}, 404)
        items = (
            await asyncio.to_thread(archive.forecasts, asset, horizon)
            if archive
            else []
        )
        return JSONResponse({"items": items})

    async def books(request: Request) -> JSONResponse:
        target = request.path_params.get("target")
        if target is not None:
            try:
                if date.fromisoformat(target).isoformat() != target:
                    raise ValueError
            except ValueError:
                return JSONResponse({"error": "invalid_target"}, 400)
        items = await asyncio.to_thread(archive.books, target) if archive else []
        return JSONResponse({"items": items})

    async def factors(request: Request) -> JSONResponse:
        horizon = request.path_params["horizon"]
        if horizon not in WINDOWS:
            return JSONResponse({"error": "unknown_horizon"}, 404)
        items = await asyncio.to_thread(archive.factors, horizon) if archive else []
        if not items:
            return JSONResponse({"error": "factors_unavailable"}, 503)
        return JSONResponse({"horizon": horizon, "items": items})

    async def markets(request: Request) -> JSONResponse:
        board = collector.board if collector else {}
        now = clock()
        if not board.get("markets") or now - datetime.fromisoformat(
            board["observed_at"]
        ) > timedelta(minutes=15):
            return JSONResponse(
                {"error": "markets_unavailable"}, 503, headers={"Retry-After": "60"}
            )
        # Share one read with market dashboards. A live order book has a shorter lifetime.
        forecasts = [
            {key: item[key] for key in BOARD_FIELDS}
            for item in list(cache.values())
            if item["horizon"] in WINDOWS and current(item, now)
        ]
        return JSONResponse({**board, "forecasts": forecasts})

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    app = Starlette(
        routes=[
            Route("/v1/forecast", forecasts),
            Route("/v1/forecast/{asset}", forecasts),
            Route("/v1/forecast/{asset}/{horizon}", lookup),
            Route("/v1/history/{asset}/{horizon}", history),
            Route("/v1/factors/{horizon}", factors),
            Route("/v1/orderbook/gold/day", books),
            Route("/v1/orderbook/gold/day/{target}", books),
            Route("/v1/markets", markets),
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
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=guard)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--data-dir", type=Path, default=Path.home() / ".local/share/ai-digital-service"
    )
    args = parser.parse_args()
    uvicorn.run(
        create_app(archive=Archive(args.data_dir / "archive.sqlite3")),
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
