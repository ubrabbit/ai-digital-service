"""One scheduled collector. Provider failures stay isolated by instrument."""

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

from digital_oracle.providers.polymarket import PolymarketProvider

from .archive import Archive
from .factors import FRED_SERIES, WINDOWS, features, fred_series
from .forecast import forecast, periods, timed_forecast
from .instruments import ASSETS, MODEL
from .markets import INSTRUMENTS, daily, market_series, quotes
from .risk import daily_emotions, risk_context
from .sessions import NY, next_boundary, slots
from .sources import FeedClient, history, market_book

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
        self.records = {
            key: item
            for key, item in archive.latest().items()
            if key[0] in ASSETS and item["model"] == MODEL
        }
        self.prices: dict[str, dict[date, float]] = {}
        self.board: dict = {}
        self.series: dict = {}
        self.updated: dict[str, datetime] = {}
        self.risk_inputs: dict[str, tuple[datetime, dict]] = {}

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
            if name in ("VIXCLS", "emotion"):
                self.risk_inputs[name] = (self.clock(), prices)
        except Exception:
            LOG.exception("Cannot refresh %s", name)

    def collect_risk(self) -> None:
        self.update("VIXCLS", fred_series, 60)
        self.update("emotion", lambda _: daily_emotions(), 10)

    def persist(self, item: dict, published: datetime) -> None:
        item["generated_at"] = published.isoformat()
        if not current(item, published):
            return
        cutoff = datetime.fromisoformat(item.get("scheduled_at", item["generated_at"]))
        item["risk"].update(
            risk_context(item["asset"], cutoff, published, self.risk_inputs)
        )
        key = item["asset"], item["horizon"]
        self.records[key] = self.archive.save_forecast(item)

    def collect_markets(self) -> None:
        now = self.clock().astimezone(NY)
        close = now.replace(hour=17, minute=0, second=0, microsecond=0)
        dxy_rolled = self.updated.get("DINIW", now) < close <= now
        for symbol in INSTRUMENTS:
            self.update(symbol, daily, 0 if symbol == "DINIW" and dxy_rolled else 30)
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

    def collect_prices(self, asset: str) -> None:
        now = self.clock()
        last = periods(asset, now)[0][-2]
        prices = self.prices.get(asset, {})
        if last not in prices:
            # Use the clock from BEFORE the request. A quote fetched before the
            # close cannot become final merely because the collector kept it.
            prices = {d: p for d, p in history(asset).items() if d <= last}
            self.archive.settle(asset, prices, now)
            self.prices[asset] = prices

    def publish_rolling(self, asset: str, series: dict) -> None:
        now = self.clock()
        prices = self.prices.get(asset)
        if not prices:
            return
        for horizon, dates in zip(WINDOWS, periods(asset, now)):
            if current(self.records.get((asset, horizon)), now):
                continue
            try:
                record = forecast(asset, horizon, prices, dates)
            except ValueError as error:
                LOG.warning("%s %s unavailable: %s", asset, horizon, error)
                continue
            record["factors"] = features(series, dates[-2], horizon)
            self.persist(record, self.clock())

    def publish(self) -> None:
        """Issue due calls from finalized data, with no dependency on live I/O."""
        now = self.clock()
        for asset in ASSETS:
            prices = self.prices.get(asset)
            if not prices:
                continue
            try:
                plan = slots(asset, now)
            except ValueError as error:
                LOG.error("Calendar unavailable for %s: %s", asset, error)
                continue
            for name, slot in plan.items():
                if slot["status"] != "unavailable":
                    continue
                key = asset, name
                previous = self.records.get(key)
                if previous and previous["scheduled_at"] == slot["scheduled_at"]:
                    continue
                if date.fromisoformat(slot["as_of"]) not in prices:
                    continue
                try:
                    item = timed_forecast(slot, prices)
                    self.persist(item, self.clock())
                except ValueError as error:
                    LOG.warning("Cannot publish %s %s: %s", asset, name, error)

    def collect_book(self) -> None:
        now = self.clock()
        target = periods("gold", now)[0][-1].isoformat()
        provider = PolymarketProvider(FeedClient())
        book = market_book(provider, target, now)
        if book:
            book["observed_at"] = self.clock().isoformat()
            self.archive.save_book(book)
        record = self.records.get(("gold", "day"))
        if record and record["target"] == target:
            record["polymarket"] = book if book and book["quality"] == "ok" else None

    def collect_board(self) -> None:
        self.collect_markets()
        series = self.collect_factors()
        for asset in ASSETS:
            try:
                self.publish_rolling(asset, series)
            except Exception:
                LOG.exception("Cannot collect %s", asset)
        try:
            self.collect_book()
        except Exception:
            LOG.exception("Cannot collect gold market book")

    async def run(self) -> None:
        # One publisher wakes on a clock boundary or a completed collection.
        # A slow or stalled quote provider cannot postpone an already prepared issue.
        refreshed = asyncio.Event()

        async def refresh() -> None:
            while True:
                await asyncio.to_thread(self.collect_risk)
                for asset in ASSETS:
                    try:
                        await asyncio.to_thread(self.collect_prices, asset)
                        refreshed.set()
                    except Exception:
                        LOG.exception("Cannot collect prices for %s", asset)
                try:
                    await asyncio.to_thread(self.collect_board)
                except Exception:
                    LOG.exception("Market board collection failed")
                await asyncio.sleep(300)

        task = asyncio.create_task(refresh())
        try:
            while True:
                deadline = next_boundary(self.clock())
                refreshed.clear()
                try:
                    await asyncio.to_thread(self.publish)
                except Exception:
                    LOG.exception("Publication failed")
                try:
                    await asyncio.wait_for(
                        refreshed.wait(), (deadline - self.clock()).total_seconds()
                    )
                except asyncio.TimeoutError:
                    pass
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
