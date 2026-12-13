import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from ai_digital_service.api import create_app
from ai_digital_service.archive import Archive
from ai_digital_service.client import strategy_factor
from ai_digital_service.collector import Collector
from ai_digital_service.instruments import ASSETS, SLOTS
from ai_digital_service.sessions import schedule
from service_tests.redis_case import RedisCase


def local(stamp):
    return datetime.fromisoformat(stamp).replace(tzinfo=ZoneInfo("Asia/Shanghai"))


def prices(asset):
    return {d: 100 + i % 7 for i, d in enumerate(schedule(asset, 2026))}


class Publication(RedisCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite"
        self.now = local("2026-12-14 08:59:59")
        self.store = Archive(self.path)
        self.collector = Collector(self.store, clock=lambda: self.now)
        self.client = self.http(
            create_app(
                self.collector.records, clock=lambda: self.now, archive=self.store
            )
        )

    def collect(self, *assets):
        with patch("ai_digital_service.collector.history", side_effect=prices):
            for asset in assets:
                self.collector.collect_prices(asset)
                self.collector.publish_rolling(asset, {})
        self.collector.publish()

    def test_public_slots_and_symbols_no_io_and_fixed_paths(self):
        self.collect(*ASSETS)
        with patch("ai_digital_service.collector.history") as fetch:
            r = self.client.get("/v1/forecast")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["timezone"], "Asia/Shanghai")
            assets = r.json()["assets"]
            self.assertEqual(
                set(assets),
                {"gold", "silver", "ndx", "sse", "chinext", "star50", "dividend"},
            )
            for key, asset in assets.items():
                self.assertEqual(asset["symbol"], ASSETS[key].symbol)
                self.assertEqual(
                    asset["unit"],
                    "USD/troy_oz"
                    if key in ("gold", "silver")
                    else "CNY"
                    if key == "dividend"
                    else "points",
                )
                slots = asset["forecasts"]
                self.assertEqual(tuple(slots), SLOTS)
                self.assertEqual(slots["today"]["status"], "scheduled")
                for name in ("next_monday", "next_friday"):
                    record = slots[name]
                    self.assertAlmostEqual(record["p_up"] + record["p_down"], 1)
                    self.assertLessEqual(
                        record["move"]["p10_pct"], record["move"]["p90_pct"]
                    )
                    self.assertEqual(record["status"], "ready")
            self.assertEqual(
                self.client.get("/v1/forecast/star50").json()["forecasts"],
                assets["star50"]["forecasts"],
            )
            self.assertEqual(
                self.client.get("/v1/forecast/sse/tomorrow").json()["status"],
                "scheduled",
            )
            self.assertEqual(self.client.get("/v1/forecast/btc").status_code, 404)
            self.assertEqual(
                self.client.get("/v1/forecast/sse/2026-01-02").status_code, 404
            )
            self.assertEqual(self.client.get("/v1/forecast?x=y").status_code, 400)
            self.assertEqual(self.client.post("/v1/forecast").status_code, 405)
            fetch.assert_not_called()

    def test_reuse_calendar_without_freezing_time_or_issues(self):
        self.collect("sse")

        def read():
            return self.client.get("/v1/forecast/sse").json()

        with patch("ai_digital_service.sessions.schedule", wraps=schedule) as calendar:
            self.assertEqual(read()["forecasts"]["today"]["status"], "scheduled")
            self.now += timedelta(microseconds=4321)
            self.assertEqual(read()["server_time"], self.now.isoformat())
            self.assertEqual(calendar.call_count, 1)
            for time, name in (("09:00", "today"), ("14:30", "tomorrow")):
                self.now = local("2026-12-14 " + time)
                self.assertEqual(read()["forecasts"][name]["status"], "unavailable")
                self.collector.publish()
                self.assertEqual(read()["forecasts"][name]["status"], "ready")
            self.now = local("2026-12-14 15:00")
            self.assertEqual(read()["forecasts"]["today"]["status"], "expired")
            self.now = local("2026-12-15 00:00")
            self.assertEqual(read()["forecasts"]["today"]["status"], "scheduled")

    def test_publish_only_when_due_and_read_back_unchanged(self):
        self.collect("sse")
        self.assertNotIn(("sse", "today"), self.collector.records)
        self.now = local("2026-12-14 09:00")
        with patch("ai_digital_service.collector.history") as read:
            self.collector.publish()
            self.collector.publish()
            read.assert_not_called()
        today = self.client.get("/v1/forecast/sse/today").json()
        self.assertEqual(today["status"], "ready")
        self.assertEqual(today["unit"], "points")
        self.assertEqual(today["symbol"], "sh000001")
        self.assertEqual(datetime.fromisoformat(today["generated_at"]), self.now)
        self.assertAlmostEqual(
            today["move"]["expected_close"],
            today["reference_close"] * (1 + today["move"]["expected_pct"] / 100),
            places=5,
        )
        self.assertAlmostEqual(
            strategy_factor(today, "sse", "today", self.now),
            today["p_up"] - today["p_down"],
        )
        self.assertEqual(len(self.store.forecasts("sse", "today")), 1)
        self.now = local("2026-12-14 14:29:59")
        self.collector.publish()
        self.assertNotIn(("sse", "tomorrow"), self.collector.records)
        self.now = local("2026-12-14 14:30")
        self.collector.publish()
        item = self.client.get("/v1/forecast/sse/tomorrow").json()
        self.assertEqual(item["target"], "2026-12-15")
        self.assertEqual(item["as_of"], "2026-12-11")
        self.assertEqual(item["lead_sessions"], 2)
        self.assertIsNone(item["reference_close"])
        self.assertIsNone(item["move"]["expected_close"])
        self.assertIsNone(item["move"]["expected_change"])
        self.assertTrue(isinstance(item["move"]["expected_pct"], float))
        self.assertNotIn(date(2026, 12, 14), self.collector.prices["sse"])
        self.now = local("2026-12-14 15:01")
        self.assertEqual(
            self.client.get("/v1/forecast/sse/today").json()["status"], "expired"
        )
        restarted = Collector(Archive(self.path), clock=lambda: self.now)
        self.assertEqual(restarted.records["sse", "tomorrow"], item)
        self.assertEqual(
            self.client.get("/v1/history/sse/tomorrow").json()["items"][0]["result"],
            None,
        )

    def test_no_future_lookahead_in_recovery_and_real_settlement(self):
        self.now = local("2026-12-14 16:00")
        self.collect("chinext")
        self.assertNotIn(("chinext", "today"), self.collector.records)
        record = self.collector.records["chinext", "tomorrow"]
        self.assertEqual(record["as_of"], "2026-12-11")
        self.assertEqual(record["scheduled_at"], "2026-12-14T14:30:00+08:00")
        self.assertEqual(datetime.fromisoformat(record["generated_at"]), self.now)
        self.assertNotEqual(record["generated_at"], record["scheduled_at"])
        after = local("2026-12-15 15:01")
        closes = {date(2026, 12, 15): 110}
        self.store.settle("chinext", closes, after)
        self.assertIsNone(self.store.forecasts("chinext", "tomorrow")[0]["result"])
        closes[date(2026, 12, 14)] = 125
        self.store.settle("chinext", closes, after)
        result = self.store.forecasts("chinext", "tomorrow")[0]["result"]
        self.assertEqual(result["actual_up"], 0)
        self.assertEqual(result["change_pct"], -12)
        self.assertEqual(result["reference_close"], 125)
        self.assertAlmostEqual(
            result["absolute_error_pct"],
            abs(-12 - record["move"]["expected_pct"]),
            places=5,
        )

    def test_roll_weekend_daily_issues_and_no_stale_alias(self):
        self.now = local("2026-12-11 14:30")
        self.collect("silver")
        first = self.collector.records["silver", "tomorrow"]
        self.assertEqual(first["target"], "2026-12-14")
        self.now = local("2026-12-12 09:00")
        self.assertEqual(
            self.client.get("/v1/forecast/silver/tomorrow").json()["status"],
            "scheduled",
        )
        self.assertEqual(
            self.client.get("/v1/forecast/silver/today").json()["status"], "closed"
        )
        self.now = local("2026-12-12 14:30")
        self.collect("silver")
        self.assertEqual(len(self.store.forecasts("silver", "tomorrow")), 2)
        self.assertEqual(
            self.collector.records["silver", "tomorrow"]["lead_sessions"], 1
        )
        self.now = local("2026-12-13 14:30")
        self.collector.publish()
        self.assertEqual(len(self.store.forecasts("silver", "tomorrow")), 3)
        self.now = local("2026-12-14 00:00")
        stale = self.client.get("/v1/forecast/silver/next_monday")
        self.assertEqual(stale.status_code, 503)
        self.assertNotIn("p_up", stale.json())
        self.collector.publish()
        self.assertEqual(
            self.client.get("/v1/forecast/silver/next_monday").json()["target"],
            "2026-12-21",
        )
        self.assertEqual(
            self.client.get("/v1/forecast/silver/next_friday").json()["target"],
            "2026-12-24",
        )

    def test_delayed_close_keeps_weekly_issue_identified_without_reusing_partial_bars(
        self,
    ):
        self.collect("sse")
        previous = self.collector.records["sse", "next_friday"]
        self.now = local("2026-12-14 15:01")
        self.collector.publish()
        pending = self.client.get("/v1/forecast/sse/next_friday").json()
        self.assertEqual(pending["as_of"], "2026-12-11")
        self.assertTrue(pending["refresh_pending"])
        self.assertEqual(previous["generated_at"], pending["generated_at"])
        self.collect("sse")
        newest = self.client.get("/v1/forecast/sse/next_friday").json()
        self.assertEqual(newest["as_of"], "2026-12-14")
        self.assertEqual(len(self.store.forecasts("sse", "next_friday")), 2)
        self.assertEqual(newest["target"], previous["target"])

    def test_history_migrates_real_previous_issues_without_backdating(self):
        old = self.path.parent / "previous.sqlite"
        item = {
            "asset": "gold",
            "target": "2026-12-14",
            "horizon": "day",
            "model": "conditional-frequency-v1",
            "generated_at": "2026-12-13T03:00:00+08:00",
        }
        with sqlite3.connect(old) as db:
            db.execute(
                "CREATE TABLE forecasts (asset TEXT,horizon TEXT,target TEXT,model TEXT,payload TEXT NOT NULL,result TEXT,PRIMARY KEY(asset,horizon,target,model))"
            )
            db.execute(
                "INSERT INTO forecasts VALUES ('gold','day','2026-12-14','conditional-frequency-v1',?,NULL)",
                (json.dumps(item),),
            )
        db.close()
        migrated = Archive(old)
        self.assertEqual(migrated.forecasts("gold", "day")[0], {**item, "result": None})
        self.assertNotIn(("gold", "day"), Collector(migrated).records)
        self.assertEqual(
            Archive(old).forecasts("gold", "day")[0]["generated_at"],
            item["generated_at"],
        )


class Timer(unittest.IsolatedAsyncioTestCase):
    async def test_clock_fires_during_stalled_collection(self):
        with tempfile.TemporaryDirectory() as folder:
            started = threading.Event()
            released = threading.Event()

            def slow():
                started.set()
                released.wait(4)

            deadline = local("2026-12-14 14:30")
            loop = asyncio.get_running_loop()
            c = Collector(Archive(Path(folder) / "clock.sqlite"))
            start = loop.time() + 0.15
            c.clock = lambda: deadline + timedelta(seconds=loop.time() - start)
            with (
                patch.object(c, "collect_risk"),
                patch.object(c, "collect_board", side_effect=slow),
                patch("ai_digital_service.collector.history", side_effect=prices),
            ):
                task = asyncio.create_task(c.run())
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 1))
                    while (
                        "silver",
                        "tomorrow",
                    ) not in c.records and loop.time() < start + 1.5:
                        await asyncio.sleep(0.01)
                    published = datetime.fromisoformat(
                        c.records["silver", "tomorrow"]["generated_at"]
                    )
                    self.assertGreaterEqual(published, deadline)
                    self.assertLess(published - deadline, timedelta(seconds=1.5))
                finally:
                    released.set()
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    # Cancelling to_thread does not stop an in-flight SQLite write.
                    await loop.shutdown_default_executor()
