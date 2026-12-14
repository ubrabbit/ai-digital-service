"""Single-worker HTTP service. Only the collector talks to data providers."""

import argparse
import asyncio
import os
import random
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .archive import Archive
from .collector import Collector, Snapshot, current, utcnow
from .factors import WINDOWS
from .instruments import ASSETS, HORIZONS, SLOTS
from .queries import Queries, QueryBusy
from .sessions import SHANGHAI, slots

BOARD_FIELDS = (
    "asset",
    "symbol",
    "model",
    "as_of_close",
    "base_up",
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
    queries = Queries()

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(collector.run()) if collector else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await queries.close()

    # Session boundaries are whole seconds. Cache plans, never their published
    # values: a collector can finish an issue while the calendar is unchanged.
    plan_for = lru_cache(maxsize=2 * len(ASSETS))(slots)

    def published(asset: str, now: datetime) -> dict:
        try:
            plan = plan_for(asset, now.replace(microsecond=0)).copy()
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

    async def archived(
        request: Request, read: Callable[[], list], *, horizon: str | None = None
    ) -> Response:
        def load() -> bytes:
            items = read() if archive else []
            if not items:
                return b""
            data = {"items": items}
            if horizon:
                data["horizon"] = horizon
            return JSONResponse(data).body

        body = await queries.cached(request.scope["path"], load)
        if not body:
            if horizon:
                return JSONResponse(
                    {"error": "factors_unavailable"}, 503, headers={"Retry-After": "6"}
                )
            return JSONResponse({"items": []})
        return Response(body, media_type="application/json")

    async def history(request: Request) -> Response:
        asset, horizon = request.path_params["asset"], request.path_params["horizon"]
        if asset not in ASSETS or horizon not in HORIZONS:
            return JSONResponse({"error": "unknown_forecast"}, 404)
        return await archived(request, lambda: archive.forecasts(asset, horizon))

    async def books(request: Request) -> Response:
        target = request.path_params.get("target")
        if target is not None:
            try:
                if date.fromisoformat(target).isoformat() != target:
                    raise ValueError
            except ValueError:
                return JSONResponse({"error": "invalid_target"}, 400)
        return await archived(request, lambda: archive.books(target))

    async def factors(request: Request) -> Response:
        horizon = request.path_params["horizon"]
        if horizon not in WINDOWS:
            return JSONResponse({"error": "unknown_horizon"}, 404)
        return await archived(
            request, lambda: archive.factors(horizon), horizon=horizon
        )

    encoded_board: bytes = b""
    board_version: tuple = ()

    async def markets(request: Request) -> Response:
        nonlocal board_version, encoded_board
        board = collector.board if collector else {}
        now = clock()
        if not board.get("markets") or now - datetime.fromisoformat(
            board["observed_at"]
        ) > timedelta(minutes=15):
            return JSONResponse(
                {"error": "markets_unavailable"}, 503, headers={"Retry-After": "60"}
            )
        active = [
            item
            for item in list(cache.values())
            if item["horizon"] in WINDOWS and current(item, now)
        ]
        version = (
            board["observed_at"],
            tuple(
                (item["asset"], item["horizon"], item["generated_at"])
                for item in active
            ),
        )
        if version != board_version:
            forecasts = [{key: item[key] for key in BOARD_FIELDS} for item in active]
            encoded_board = JSONResponse({**board, "forecasts": forecasts}).body
            board_version = version
        return Response(encoded_board, media_type="application/json")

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
        if request.method != "GET":
            return JSONResponse({"error": "get_only"}, 405, headers={"Allow": "GET"})
        if (
            request.scope["query_string"]
            or len(request.scope["path"]) > 100
            or "transfer-encoding" in request.headers
            or request.headers.get("content-length", "0") != "0"
        ):
            return JSONResponse({"error": "invalid_request"}, 400)
        if request.scope["path"] == "/healthz":
            return await call_next(request)
        if not request.client:
            return JSONResponse({"error": "invalid_client"}, 400)
        try:
            peer = await queries.gateway.peer(
                request.client.host, request.headers.get("x-digital-client")
            )
        except ValueError:
            return JSONResponse({"error": "invalid_client"}, 400)
        delay = await queries.retry_after(peer)
        if delay:
            return JSONResponse(
                {"error": "rate_limited"}, 429, headers={"Retry-After": str(delay)}
            )
        return await call_next(request)

    async def protect(request: Request, call_next):
        try:
            response = await guard(request, call_next)
        except QueryBusy:
            response = JSONResponse(
                {"error": "temporarily_unavailable"},
                503,
                headers={"Retry-After": str(random.randint(2, 4))},
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=protect)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--data-dir", type=Path, default=Path.home() / ".local/share/ai-digital-service"
    )
    args = parser.parse_args()
    if not os.environ.get("DIGITAL_REDIS_URL"):
        parser.error("Set DIGITAL_REDIS_URL to the internal Redis endpoint")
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
