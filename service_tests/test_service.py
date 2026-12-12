import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from starlette.testclient import TestClient

from ai_digital_service.api import RateLimit, create_app, refresh_once
from ai_digital_service.client import fetch_factor, strategy_factor
from ai_digital_service.forecast import forecast, periods, predict
from ai_digital_service.sources import market_quote, parse_gold
from digital_oracle.providers._series import Observation

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


class ForecastTests(unittest.TestCase):
    def test_session_boundaries_and_holiday(self):
        partial = datetime(2026, 12, 11, 19, tzinfo=timezone.utc)
        day, week = periods("ndx", partial)
        self.assertEqual(day[-2:], [date(2026, 12, 10), date(2026, 12, 11)])
        self.assertEqual(week[-2:], [date(2026, 12, 4), date(2026, 12, 11)])
        day, week = periods("gold", NOW)
        self.assertEqual(day[-2:], [date(2026, 12, 11), date(2026, 12, 14)])
        self.assertEqual(week[-2:], [date(2026, 12, 11), date(2026, 12, 18)])
        early = datetime(2026, 12, 24, 19, tzinfo=timezone.utc)
        self.assertEqual(
            periods("ndx", early)[1][-2:], [date(2026, 12, 24), date(2026, 12, 31)]
        )

    def test_partial_bar_excluded_and_missing_close_rejected(self):
        days, _ = periods("ndx", NOW)
        prices = {d: 100 + i % 7 for i, d in enumerate(days)}
        item = forecast("ndx", "day", prices, days)
        prices[days[-1]] = 100000
        self.assertEqual(item, forecast("ndx", "day", prices, days))
        self.assertEqual(item["target"], "2026-12-14")
        self.assertEqual(item["as_of"], "2026-12-11")
        self.assertAlmostEqual(item["p_up"] + item["p_down"], 1)
        self.assertEqual(item["evaluation"]["n"], 104)
        prices.pop(days[-2])
        with self.assertRaises(ValueError):
            forecast("ndx", "day", prices, days)

    def test_model_direction_and_ties(self):
        self.assertGreater(predict(list(range(1, 401)))["p_up"], 0.9)
        self.assertEqual(predict([3] * 400)["p_up"], 0.5)
        with self.assertRaises(ValueError):
            predict([1] * 10)
        with self.assertRaises(ValueError):
            predict([1] * 399 + [float("nan")])

    def test_parse_gold_strictly(self):
        text = 'var xau=([{"date":"2026-12-11","close":"3729.70"}]);'
        self.assertEqual(parse_gold(text), (Observation("2026-12-11", 3729.7),))
        for bad in [text + "evil()", text.replace("3729.70", "NaN"), "login"]:
            with self.assertRaises(ValueError):
                parse_gold(bad)

    def test_book_identity_spread_and_freshness(self):
        slug = "xauusd-up-or-down-on-december-14-2026"
        market = SimpleNamespace(
            slug=slug,
            closed=False,
            active=True,
            accepting_orders=True,
            end_date="2026-12-14T22:00:00Z",
            condition_id="c",
            token_id_for=lambda side: "u" if side == "Up" else "d",
            outcomes=[SimpleNamespace(name="Up"), SimpleNamespace(name="Down")],
        )
        book = SimpleNamespace(
            token_id="u",
            market_id="c",
            best_bid=0.44,
            best_ask=0.52,
            timestamp_ms=int(NOW.timestamp() * 1000),
        )
        event = SimpleNamespace(
            slug=slug,
            closed=False,
            markets=[market],
            raw={"seriesSlug": "gold-daily-up-or-down"},
        )
        provider = SimpleNamespace(
            get_event=lambda _: event, get_order_book=lambda _: book
        )
        self.assertEqual(market_quote(provider, "2026-12-14", NOW)["p_up"], 0.48)
        for field, value in [
            ("token_id", "wrong"),
            ("timestamp_ms", 1),
            ("best_ask", 0.99),
        ]:
            with patch.object(book, field, value):
                self.assertIsNone(market_quote(provider, "2026-12-14", NOW))


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_repeat_history_and_quote_failure_isolated(self):
        def build(asset, now):
            return {
                (asset, horizon): {
                    "target": "2026-12-14",
                    "expires_at": "2026-12-14T21:00:00+00:00",
                }
                for horizon in ("day", "week")
            }

        cache = {}
        with (
            patch("ai_digital_service.api.utcnow", return_value=NOW),
            patch("ai_digital_service.api.collect", side_effect=build) as collect,
            patch(
                "ai_digital_service.api.market_quote", side_effect=TimeoutError
            ) as quote,
            self.assertLogs("uvicorn.error", level="ERROR"),
        ):
            await refresh_once(cache)
            await refresh_once(cache)
        self.assertEqual(len(cache), 4)
        self.assertEqual(collect.call_count, 2)
        self.assertEqual(quote.call_count, 2)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.item = forecast(
            "gold",
            "day",
            {d: 100 + i % 5 for i, d in enumerate(periods("gold", NOW)[0])},
            periods("gold", NOW)[0],
        )
        self.item["generated_at"] = NOW.isoformat()
        self.client = TestClient(
            create_app({("gold", "day"): self.item}, clock=lambda: NOW),
            client=("127.0.0.1", 4000),
        )
        self.path = "/v1/forecast/gold/day"

    def test_strategy_and_whitelist(self):
        r = self.client.get(self.path)
        self.assertEqual(r.status_code, 200)
        self.assertAlmostEqual(
            strategy_factor(r.json(), "gold", "day", NOW),
            r.json()["p_up"] - r.json()["p_down"],
        )
        with self.assertRaises(ValueError):
            strategy_factor(r.json(), "ndx", "day", NOW)
        with self.assertRaises(ValueError):
            strategy_factor(
                r.json(), "gold", "day", datetime(2026, 12, 15, tzinfo=timezone.utc)
            )
        for path in ["/v1/forecast/btc/day", "/v1/forecast/gold/hour", "/docs"]:
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(self.path + "?url=x").status_code, 400)
        self.assertEqual(self.client.post(self.path).status_code, 405)
        self.assertEqual(self.client.get("/v1/forecast/ndx/day").status_code, 503)

    def test_expiry(self):
        later = datetime(2026, 12, 14, 22, tzinfo=timezone.utc)
        client = TestClient(
            create_app({("gold", "day"): self.item}, clock=lambda: later)
        )
        self.assertEqual(client.get(self.path).status_code, 503)

    def test_client_reads_only_expected_target(self):
        import json
        from io import BytesIO

        with patch(
            "ai_digital_service.client.urlopen",
            return_value=BytesIO(json.dumps(self.item).encode()),
        ) as get:
            value = fetch_factor("https://example.com", "gold", "day", NOW)
            get.assert_called_once_with(
                "https://example.com/v1/forecast/gold/day", timeout=2
            )
            self.assertAlmostEqual(value, self.item["p_up"] - self.item["p_down"])
        with self.assertRaises(ValueError):
            fetch_factor("https://example.com", "bad", "week", NOW)
        with self.assertRaises(ValueError):
            strategy_factor(
                {**self.item, "generated_at": "2026-12-13T04:00:00+00:00"},
                "gold",
                "day",
                NOW,
            )

    def test_expired_market_quote_removed_independently(self):
        self.item["polymarket"] = {
            "quoted_at": "2026-12-12T23:40:00+00:00",
            "p_up": 0.62,
        }
        self.assertIsNone(self.client.get(self.path).json()["polymarket"])

    def test_get_with_body_rejected(self):
        self.assertEqual(
            self.client.request("GET", self.path, content="x").status_code, 400
        )

    def test_spoofed_forwarded_header_does_not_reset_limit(self):
        for i in range(31):
            r = self.client.get(self.path, headers={"X-Forwarded-For": f"192.0.2.{i}"})
            self.assertEqual(r.status_code, 200 if i < 30 else 429)
        self.assertGreater(int(r.headers["retry-after"]), 0)

    def test_global_budget_and_recovery(self):
        limiter = RateLimit()
        for i in range(600):
            self.assertEqual(limiter.retry_after(str(i), 5), 0)
        self.assertEqual(limiter.retry_after("new", 6), 59)
        self.assertEqual(limiter.retry_after("new", 65), 0)
