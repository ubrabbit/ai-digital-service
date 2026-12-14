import tempfile
from datetime import date, datetime, timedelta, timezone
from math import log
from pathlib import Path
from unittest.mock import patch

from ai_digital_service.api import create_app
from ai_digital_service.archive import Archive
from ai_digital_service.collector import Collector
from ai_digital_service.factors import feature
from ai_digital_service.forecast import periods
from ai_digital_service.instruments import ASSETS
from ai_digital_service.markets import market_series, parse_dxy, parse_quotes
from service_tests.redis_case import RedisCase

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


class ArchiveTests(RedisCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite"
        self.store = Archive(self.path)
        self.item = {
            "asset": "gold",
            "symbol": "XAU",
            "as_of_close": "2026-12-11T22:00:00+00:00",
            "horizon": "day",
            "target": "2026-12-14",
            "as_of": "2026-12-11",
            "reference_close": 100.0,
            "generated_at": NOW.isoformat(),
            "expires_at": "2026-12-14T22:00:00+00:00",
            "model": "conditional-frequency-v1",
            "base_up": 0.5,
            "matched": 82,
            "train_n": 252,
            "p_up": 0.6,
            "p_down": 0.4,
            "move": {"expected_pct": 0.4},
        }
        self.client = self.http(create_app({}, clock=lambda: NOW, archive=self.store))

    def test_immutable_on_restart_and_delayed_settlement(self):
        self.store.save_forecast(self.item)
        other = Archive(self.path)
        self.assertEqual(other.save_forecast({**self.item, "p_up": 0.9}), self.item)
        self.assertEqual(other.latest()[("gold", "day")], self.item)
        target = date(2026, 12, 14)
        other.settle("gold", {target: 110}, NOW)
        path = "/v1/history/gold/day"
        self.assertIsNone(self.client.get(path).json()["items"][0]["result"])
        later = NOW + timedelta(days=3)
        other.settle("gold", {}, later)
        other.settle("gold", {target: 110}, later)
        other.settle("gold", {target: 95}, later)
        settled = other.forecasts("gold", "day")[0]
        self.assertEqual(settled["result"]["brier"], 0.16)
        self.assertEqual(settled["result"]["base_brier"], 0.25)
        self.assertEqual(settled["result"]["close"], 110)
        self.assertNotIn(("gold", "day"), other.latest())

    def test_records_are_bounded_and_validate_routes(self):
        self.assertEqual(self.client.get("/v1/markets").status_code, 503)
        self.assertEqual(self.client.get("/v1/history/gold/hour").status_code, 404)
        self.assertEqual(self.client.get("/v1/orderbook/ndx/week").status_code, 404)
        self.assertEqual(self.client.get("/v1/factors/day?limit=500").status_code, 400)
        self.assertEqual(self.client.get("/v1/factors/day").status_code, 503)
        for i in range(295):
            quote = {
                "target": "2026-12-14",
                "observed_at": (NOW - timedelta(minutes=i)).isoformat(),
                "quality": "wide",
            }
            self.store.save_book(quote)
        books = self.client.get("/v1/orderbook/gold/day").json()["items"]
        self.assertEqual(len(books), 288)
        self.assertEqual(books[0]["observed_at"], NOW.isoformat())
        self.assertEqual(books[0]["quality"], "wide")

    def test_books_by_target_and_shared_rate_limit(self):
        path = "/v1/orderbook/gold/day/"
        for i, target in enumerate(("2026-12-14", "2026-12-15")):
            self.store.save_book(
                {"target": target, "observed_at": (NOW + timedelta(days=i)).isoformat()}
            )
        result = self.client.get(path + "2026-12-14")
        self.assertEqual([r["target"] for r in result.json()["items"]], ["2026-12-14"])
        self.assertEqual(self.client.get(path + "2026-02-30").status_code, 400)
        self.assertEqual(self.client.get(path + "20261214").status_code, 400)
        for _ in range(27):
            self.client.get("/v1/factors/day")
        self.assertEqual(self.client.get("/v1/markets").status_code, 429)

    def test_restart_and_tie_do_not_rewrite_prior_week_or_leak_live_book(self):
        now = NOW
        collector = Collector(self.store, clock=lambda: now)

        def prices(asset):
            return {d: 100 for dates in periods(asset, now) for d in dates}

        with patch("ai_digital_service.collector.history", side_effect=prices):
            collector.collect_prices("gold")
            collector.publish_rolling("gold", {})
            week = collector.records["gold", "week"].copy()
            collector.records["gold", "day"]["polymarket"] = {"p_up": 0.7}
            now = datetime(2026, 12, 14, 22, 1, tzinfo=timezone.utc)
            collector = Collector(self.store, clock=lambda: now)
            collector.collect_prices("gold")
            collector.publish_rolling("gold", {})
        self.assertEqual(collector.records["gold", "week"], week)
        old, new = reversed(self.store.forecasts("gold", "day"))
        self.assertEqual(old["result"]["actual_up"], 0.5)
        self.assertNotIn("polymarket", old)
        self.assertIsNone(new["result"])
        self.assertEqual(new["target"], "2026-12-15")

    def test_dxy_cached_before_close_excluded_after_close(self):
        collector = Collector(self.store, clock=lambda: NOW)
        collector.updated["DINIW"] = datetime(2026, 12, 11, 21, 55, tzinfo=timezone.utc)
        collector.series["DINIW"] = {
            date(2026, 11, 1) + timedelta(days=i): 100 + i for i in range(41)
        }
        with patch.object(collector, "update"):
            collector.collect_factors()
        self.assertEqual(self.store.factors("day")[0]["DXY"]["date"], "2026-12-10")

    def test_factors_anchored_and_first_seen(self):
        prices = {
            date(2026, 11, 1) + timedelta(days=i): float(100 + i) for i in range(45)
        }
        row = feature("DXY", prices, date(2026, 12, 11), 5)
        self.assertEqual(row["value"], 140)
        self.assertAlmostEqual(row["trend"], log(140 / 135))
        self.assertAlmostEqual(row["acceleration"], log(140 / 135) - log(135 / 130))
        self.assertIsNone(feature("DXY", prices, date(2026, 11, 3), 5))
        self.store.save_factors("day", {"DXY": row}, NOW)
        self.store.save_factors(
            "day", {"DXY": {**row, "value": 120}}, NOW + timedelta(hours=1)
        )
        data = self.client.get("/v1/factors/day").json()
        self.assertEqual(data["items"][0]["DXY"]["value"], 140)
        self.assertEqual(data["items"][0]["observed_at"], NOW.isoformat())

    def test_repeat_refresh_and_book_failure_isolated(self):
        def prices(asset):
            return {d: 101 for days in periods(asset, NOW) for d in days}

        collector = Collector(self.store, clock=lambda: NOW)
        with (
            patch.object(collector, "collect_markets"),
            patch.object(collector, "collect_factors", return_value={}),
            patch("ai_digital_service.collector.history", side_effect=prices) as get,
            patch(
                "ai_digital_service.collector.market_book", side_effect=TimeoutError
            ) as book,
            self.assertLogs("uvicorn.error", level="ERROR"),
        ):
            for _ in range(2):
                for asset in ASSETS:
                    collector.collect_prices(asset)
                collector.collect_board()
        self.assertEqual(len(collector.records), 2 * len(ASSETS))
        self.assertEqual(get.call_count, len(ASSETS))
        self.assertEqual(book.call_count, 2)
        self.assertEqual(Collector(self.store).records, collector.records)

    def test_market_board_projects_only_live_probabilities(self):
        risk = {"probability_abs_move_ge_2pct": 0.13, "volatility_risk": "high"}
        self.item["expires_at"] = (NOW + timedelta(minutes=1)).isoformat()
        self.store.save_forecast(
            {**self.item, "model": "conditional-frequency-v3", "risk": risk}
        )
        with patch("ai_digital_service.api.Collector", autospec=True) as factory:
            collector = factory.return_value
            collector.records = self.store.latest()
            collector.board = {
                "observed_at": NOW.isoformat(),
                "markets": {"GC": {}},
                "missing": [],
            }
            now = NOW
            client = self.http(create_app(archive=self.store, clock=lambda: now))
            from starlette.responses import JSONResponse

            with patch(
                "ai_digital_service.api.JSONResponse", wraps=JSONResponse
            ) as encode:
                reply = client.get("/v1/markets")
                rows = reply.json()["forecasts"]
                self.assertEqual(client.get("/v1/markets").content, reply.content)
                self.assertEqual(encode.call_count, 1)
            for field in ("symbol", "as_of_close", "base_up", "p_up"):
                self.assertEqual(rows[0][field], self.item[field])
            self.assertEqual(rows[0]["model"], "conditional-frequency-v3")
            self.assertEqual(rows[0]["move"], self.item["move"])
            self.assertEqual(rows[0]["risk"], risk)
            self.assertEqual(rows[0]["asset"], "gold")
            self.assertEqual(rows[0]["matched"], 82)
            self.assertEqual(rows[0]["train_n"], 252)
            self.assertNotIn("polymarket", rows[0])
            self.assertNotIn("factors", rows[0])
            now = datetime.fromisoformat(self.item["expires_at"])
            self.assertEqual(client.get("/v1/markets").json()["forecasts"], [])
            collector.board = {
                **collector.board,
                "observed_at": now.isoformat(),
                "markets": {"SI": {}},
            }
            self.assertIn("SI", client.get("/v1/markets").json()["markets"])
            now += timedelta(minutes=16)
            self.assertEqual(client.get("/v1/markets").status_code, 503)

    def test_series_and_intraday_session(self):
        text = 'var dxy=("2026-12-10,1,2,3,105.67,|2026-12-11,2,3,4,105.49");'
        self.assertEqual(parse_dxy(text)[-1].value, 105.49)
        with self.assertRaises(ValueError):
            parse_dxy(text + "run()")
        with self.assertRaises(ValueError):
            parse_dxy(text.replace("105.49", "NaN"))
        q = parse_quotes(
            'var hq_str_hf_GC="3754.467,,3753,3754,3763,3662,05:59:55,3745,3704,0,2,2,2026-12-12,name";'
        )
        self.assertEqual(q["GC"]["date"], "2026-12-11")
        prices = {date(2026, 12, 1) + timedelta(days=i): 100 + i for i in range(10)}
        data = market_series("GC", prices, q["GC"], NOW)
        self.assertEqual(data["history"][-1], {"date": "2026-12-11", "price": 3754.467})
        self.assertNotIn(date(2026, 12, 11), prices)
        self.assertEqual(data["currency"], "USD")
        self.assertIsNone(market_series("GC", prices, None, NOW + timedelta(days=14)))
