"""One scheduled collector. Provider failures stay isolated by instrument."""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers.polymarket import PolymarketProvider

from .archive import Archive
from .factors import FRED_SERIES, WINDOWS, features, fred_series
from .forecast import NY, SOURCES, forecast, periods
from .markets import INSTRUMENTS, daily, market_series, quotes
from .sources import history, market_book

LOG = logging.getLogger("uvicorn.error")
Snapshot = dict[tuple[str, str], dict]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def current(record: dict | None, now: datetime) -> bool:
    return record is not None and datetime.fromisoformat(
        record["generated_at"]
    ) <= now < datetime.fromisoformat(record["expires_at"])


class Collector:
    def __init__(self, archive: Archive, clock: Callable[[], datetime] = utcnow):
        self.archive = archive
        self.clock = clock
        self.records = archive.latest()
        self.board: dict = {}
        self.series: dict = {}
        self.updated: dict[str, datetime] = {}

    def update(self, name: str, fetch: Callable, minutes: int) -> None:
        now = self.clock()
        if name in self.updated and now - self.updated[name] < timedelta(
            minutes=minutes
        ):
            return
        try:
            prices = fetch(name)
            if not prices:
                raise ValueError("empty daily history")
            self.series[name] = prices
            self.updated[name] = now
        except Exception:
            LOG.exception("Cannot refresh %s", name)

    def collect_markets(self) -> None:
        for symbol in INSTRUMENTS:
            minutes = 30
            if symbol == "DINIW" and symbol in self.updated:
                now = self.clock().astimezone(NY)
                if (
                    self.updated[symbol]
                    < now.replace(hour=17, minute=0, second=0, microsecond=0)
                    <= now
                ):
                    minutes = 0
            self.update(symbol, daily, minutes)
        try:
            latest = quotes()
        except Exception:
            LOG.exception("Intraday quotes unavailable")
            latest = {}
        now = self.clock()
        rows = {}
        for symbol in INSTRUMENTS:
            if symbol in self.updated and now - self.updated[symbol] < timedelta(
                hours=2
            ):
                item = market_series(
                    symbol, self.series[symbol], latest.get(symbol), now
                )
                if item:
                    item["history_fetched_at"] = self.updated[symbol].isoformat()
                    rows[symbol] = item
        self.board = {
            "observed_at": now.isoformat(),
            "markets": rows,
            "missing": sorted(INSTRUMENTS.keys() - rows.keys()),
        }

    def collect_factors(self) -> dict:
        for name in FRED_SERIES:
            self.update(name, fred_series, 60)
        now = self.clock()
        series = {
            name: self.series[name] for name in FRED_SERIES if name in self.series
        }
        if "DINIW" in self.series:
            # A pre-close fetch can remain cached after the session rolls over.
            fetched = self.updated["DINIW"].astimezone(NY)
            completed = fetched.date() - timedelta(days=int(fetched.hour < 17))
            series["DXY"] = {
                day: price
                for day, price in self.series["DINIW"].items()
                if day <= completed
            }
        for horizon, dates in zip(WINDOWS, periods("gold", now)):
            values = features(series, dates[-2], horizon)
            self.archive.save_factors(horizon, values, now)
        return series

    def collect_asset(self, asset: str, series: dict) -> None:
        now = self.clock()
        pending = [h for h in WINDOWS if not current(self.records.get((asset, h)), now)]
        if not pending:
            return
        prices = history(asset)
        self.archive.settle(asset, prices, self.clock())
        for horizon, dates in zip(WINDOWS, periods(asset, now)):
            if horizon not in pending:
                continue
            try:
                record = forecast(asset, horizon, prices, dates)
            except ValueError as error:
                LOG.warning("%s %s unavailable: %s", asset, horizon, error)
                continue
            published = self.clock()
            record["generated_at"] = published.isoformat()
            if not current(record, published):
                continue
            record["factors"] = features(series, dates[-2], horizon)
            self.records[asset, horizon] = self.archive.save_forecast(record)

    def collect_book(self) -> None:
        now = self.clock()
        target = periods("gold", now)[0][-1].isoformat()
        provider = PolymarketProvider(
            UrllibJsonClient(timeout_seconds=6, retry_attempts=1)
        )
        book = market_book(provider, target, now)
        if book:
            book["observed_at"] = self.clock().isoformat()
            self.archive.save_book(book)
        record = self.records.get(("gold", "day"))
        if record and record["target"] == target:
            record["polymarket"] = book if book and book["quality"] == "ok" else None

    def once(self) -> None:
        self.collect_markets()
        series = self.collect_factors()
        for asset in SOURCES:
            try:
                self.collect_asset(asset, series)
            except Exception:
                LOG.exception("Cannot collect %s", asset)
        try:
            self.collect_book()
        except Exception:
            LOG.exception("Cannot collect gold market book")

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.once)
            except Exception:
                LOG.exception("Collection failed")
            await asyncio.sleep(300)
