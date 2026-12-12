import unittest
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import exchange_calendars as xc

from ai_digital_service import forecast, sources


def local(stamp):
    return datetime.fromisoformat(stamp).replace(tzinfo=ZoneInfo("Asia/Shanghai"))


class Sources(unittest.TestCase):
    @patch("digital_oracle.http.UrllibJsonClient.get_text")
    def test_silver_is_spot(self, read):
        read.return_value = 'var xau=([{"date":"2026-12-11","close":"43.81"}]);'
        self.assertEqual(sources.history("silver"), {date(2026, 12, 11): 43.81})
        self.assertEqual(read.call_args.kwargs["params"]["symbol"], "XAG")

    @patch("digital_oracle.http.UrllibJsonClient.get_json")
    def test_index_code_and_daily_scale_are_fixed(self, read):
        read.return_value = [{"day": "2026-12-11", "close": "12.35"}]
        for asset, symbol in (
            ("sse", "sh000001"),
            ("chinext", "sz399006"),
            ("star50", "sh000688"),
            ("dividend", "sh510880"),
        ):
            self.assertEqual(sources.history(asset), {date(2026, 12, 11): 12.35})
            params = read.call_args.kwargs["params"]
            self.assertEqual(params["symbol"], symbol)
            self.assertEqual(params["scale"], 240)
        for bad in [
            None,
            [],
            [{"day": "2026-12-11", "close": "NaN"}],
            read.return_value * 2,
        ]:
            read.return_value = bad
            with self.assertRaises(ValueError):
                sources.history("star50")
        with self.assertRaises(ValueError):
            sources.history("sh000002")


class Sessions(unittest.TestCase):
    def plan(self, asset, stamp):
        from ai_digital_service.sessions import slots

        return slots(asset, local(stamp))

    def test_fixed_beijing_times_and_earlier_inputs(self):
        for asset in ("gold", "silver", "ndx", "sse", "chinext", "star50"):
            with self.subTest(asset=asset):
                before = self.plan(asset, "2026-12-14 08:59:59")
                self.assertEqual(before["today"]["status"], "scheduled")
                at = self.plan(asset, "2026-12-14 09:00")
                self.assertEqual(
                    at["today"]["scheduled_at"], "2026-12-14T09:00:00+08:00"
                )
                self.assertEqual(at["today"]["target"], "2026-12-14")
                self.assertEqual(at["today"]["as_of"], "2026-12-11")
                self.assertEqual(at["today"]["lead_sessions"], 1)
                self.assertEqual(
                    self.plan(asset, "2026-12-14 14:29:59")["tomorrow"]["status"],
                    "scheduled",
                )
                later = self.plan(asset, "2026-12-14 14:30")
                self.assertEqual(
                    later["tomorrow"]["scheduled_at"], "2026-12-14T14:30:00+08:00"
                )
                self.assertEqual(later["tomorrow"]["as_of"], "2026-12-11")
                self.assertEqual(later["tomorrow"]["target"], "2026-12-15")
                self.assertEqual(later["tomorrow"]["comparison_date"], "2026-12-14")
                self.assertEqual(later["tomorrow"]["lead_sessions"], 2)
                self.assertEqual(later["next_monday"]["target"], "2026-12-21")
                self.assertEqual(
                    later["next_friday"]["target"],
                    "2026-12-25"
                    if asset in ("sse", "chinext", "star50")
                    else "2026-12-24",
                )

    def test_local_closed_dates_early_close_and_dst(self):
        self.assertEqual(
            self.plan("sse", "2026-12-14 15:00")["today"]["status"], "expired"
        )
        self.assertEqual(
            self.plan("sse", "2026-12-14 16:00")["tomorrow"]["as_of"], "2026-12-11"
        )
        self.assertEqual(
            self.plan("ndx", "2026-12-24 23:59")["today"]["expires_at"],
            "2026-12-24T18:00:00+00:00",
        )
        self.assertEqual(
            self.plan("ndx", "2026-07-15 09:00")["today"]["expires_at"],
            "2026-07-15T20:00:00+00:00",
        )
        self.assertEqual(
            self.plan("ndx", "2026-12-14 09:00")["today"]["expires_at"],
            "2026-12-14T21:00:00+00:00",
        )
        monday = self.plan("ndx", "2026-08-31 09:00")["next_monday"]
        self.assertEqual(monday["requested_date"], "2026-09-07")
        self.assertEqual(monday["target"], "2026-09-08")
        self.assertEqual(monday["comparison_date"], "2026-09-04")

    def test_full_week_uses_weekly_closes_and_never_reads_in_progress_week(self):
        from ai_digital_service.sessions import schedule

        self.assertEqual(
            self.plan("ndx", "2026-12-14 14:29:59")["next_week"]["status"],
            "scheduled",
        )
        slot = self.plan("ndx", "2026-12-14 14:30")["next_week"]
        self.assertEqual(slot["as_of"], "2026-12-11")
        self.assertEqual(slot["comparison_date"], "2026-12-18")
        self.assertEqual(slot["target"], "2026-12-24")
        self.assertEqual(slot["lead_weeks"], 2)
        now = local("2026-12-14 14:30")
        calendar = schedule("ndx", 2026)
        closes = {}
        for d in calendar:
            closes[d.isocalendar()[:2]] = d
        past = [d for d in closes.values() if calendar[d] <= now]
        data = {d: 100 + (i % 9) for i, d in enumerate(past)}
        record = forecast.timed_forecast(slot, data)
        expected = forecast.predict(list(data.values())[-371:], lead=2)
        self.assertEqual(
            record["move"]["expected_pct"], expected["move"]["expected_pct"]
        )
        self.assertEqual(record["p_up"], expected["p_up"])
        self.assertIsNone(record["reference_close"])
        data[date(2026, 12, 18)] = 999
        self.assertEqual(forecast.timed_forecast(slot, data), record)

    def test_completed_week_and_full_week_holiday(self):
        for asset in ("sse", "dividend"):
            weekend = self.plan(asset, "2026-12-13 14:30")["next_week"]
            self.assertEqual(weekend["as_of"], "2026-12-11")
            self.assertEqual(weekend["lead_weeks"], 1)
            self.assertEqual(weekend["comparison_date"], "2026-12-11")
            self.assertEqual(weekend["target"], "2026-12-18")
            holiday = self.plan(asset, "2026-02-11 14:30")["next_week"]
            self.assertEqual(holiday["comparison_date"], "2026-02-13")
            self.assertEqual(holiday["target"], "2026-02-27")
            self.assertEqual(holiday["lead_weeks"], 2)

    def test_weekend_and_week_rollover(self):
        sun = self.plan("gold", "2026-12-13 23:59:59")
        self.assertEqual(sun["today"]["status"], "closed")
        self.assertIsNone(sun["today"]["target"])
        self.assertEqual(sun["tomorrow"]["target"], "2026-12-14")
        self.assertEqual(sun["next_monday"]["target"], "2026-12-14")
        self.assertEqual(sun["next_friday"]["target"], "2026-12-18")
        self.assertEqual(
            self.plan("gold", "2026-12-14 00:00")["next_monday"]["target"], "2026-12-21"
        )
        fri = self.plan("silver", "2026-12-11 14:30")["tomorrow"]
        self.assertEqual(fri["requested_date"], "2026-12-12")
        self.assertEqual(fri["target"], "2026-12-14")

    def test_closed_week_in_china_and_provisional_year(self):
        for asset in ("sse", "chinext", "star50"):
            cny = self.plan(asset, "2026-02-13 14:30")
            self.assertEqual(cny["tomorrow"]["target"], "2026-02-24")
            self.assertEqual(cny["next_monday"]["requested_date"], "2026-02-16")
            self.assertEqual(cny["next_monday"]["target"], "2026-02-24")
            self.assertEqual(cny["next_friday"]["target"], "2026-02-27")
            self.assertEqual(
                self.plan(asset, "2026-02-14 09:00")["today"]["status"], "closed"
            )
            self.assertEqual(
                self.plan(asset, "2026-09-27 09:00")["next_friday"]["target"],
                "2026-09-30",
            )
            year = self.plan(asset, "2026-12-31 14:30")
            self.assertEqual(year["tomorrow"]["target"], "2027-01-04")
            self.assertEqual(
                year["tomorrow"]["calendar_provisional"],
                xc.get_calendar("XSHG").last_session.year < 2027,
            )
            self.assertEqual(year["next_friday"]["target"], "2027-01-08")

    def test_clock_wakes_on_the_boundary(self):
        from ai_digital_service.sessions import next_boundary

        for stamp, expected in (
            ("08:59:59", "09:00"),
            ("09:00", "14:30"),
            ("14:29:59", "14:30"),
        ):
            self.assertEqual(
                next_boundary(local("2026-12-14 " + stamp)),
                local("2026-12-14 " + expected),
            )
        self.assertEqual(
            next_boundary(local("2026-12-13 14:30")), local("2026-12-14 00:00")
        )


class Model(unittest.TestCase):
    def test_lead_selects_the_return_on_the_target_date(self):
        # Alternating up and down. Close n+2 will have the same direction as n,
        # with a flat cumulative change. Close n+1 will have the opposite sign.
        values = [99, 100] * 210
        self.assertLess(forecast.predict(values, lead=1)["p_up"], 0.2)
        result = forecast.predict(values, lead=2)
        self.assertGreater(result["p_up"], 0.8)
        self.assertLess(result["evaluation"]["brier"], 0.04)
        self.assertGreater(forecast.predict(values, lead=10)["p_up"], 0.8)
        with self.assertRaises(ValueError):
            forecast.predict(values, lead=0)

    def test_walk_forward_only_trains_on_known_target_closes(self):
        import random

        rng = random.Random(17)
        data = [rng.uniform(95, 105) for _ in range(420)]
        lead = 7
        result = forecast.predict(data, lead=lead)
        losses = []
        intervals = []
        errors = []
        for offset in range(104, 0, -1):
            end = len(data) - offset
            original = forecast.predict(data[: end + 1 - lead], lead=lead)
            actual = float(data[end] > data[end - 1])
            losses.append((original["p_up"] - actual) ** 2)
            change = (data[end] / data[end - 1] - 1) * 100
            move = original["move"]
            intervals.append(move["p10_pct"] <= change <= move["p90_pct"])
            errors.append(abs(move["expected_pct"] - change))
        self.assertAlmostEqual(
            result["evaluation"]["coverage_80"], sum(intervals) / 104, places=5
        )
        self.assertAlmostEqual(
            result["evaluation"]["mae_pct"], sum(errors) / 104, places=5
        )
        self.assertAlmostEqual(
            result["evaluation"]["brier"], sum(losses) / 104, places=5
        )

    def test_shorter_weekly_series_does_not_invent_history(self):
        self.assertEqual(forecast.predict([5] * 356)["evaluation"]["n"], 91)
        with self.assertRaises(ValueError):
            forecast.predict([5] * 265)

    def test_data_gap_not_treated_as_partial_listing(self):
        days, _ = forecast.periods("sse", local("2026-12-14 09:00"))
        prices = {d: 101 for d in days}
        del prices[days[-4]]
        with self.assertRaises(ValueError):
            forecast.forecast("sse", "day", prices, days)


class Magnitude(unittest.TestCase):
    def test_interval_adapts_to_recent_volatility(self):
        values = [100]
        for i in range(410):
            mag = 0.01 if i < 398 else 0.03
            values.append(values[-1] * (1 + mag if i % 2 else 1 - mag))
        move = forecast.predict(values)["move"]
        self.assertLess(move["p10_pct"], -2.8)
        self.assertGreater(move["p90_pct"], 2.8)
        self.assertLess(abs(move["expected_pct"]), 1.2)

    def test_percent_and_price_are_distinct(self):
        days, _ = forecast.periods("gold", local("2026-12-14 09:00"))
        prices = {d: 100 * 1.01**i for i, d in enumerate(days)}
        r = forecast.forecast("gold", "today", prices, days)
        self.assertEqual(r["move"]["expected_pct"], 1.0)
        self.assertEqual(r["move"]["up_avg_pct"], 1.0)
        self.assertIsNone(r["move"]["down_avg_pct"])
        self.assertEqual(r["move"]["p10_pct"], 1.0)
        self.assertEqual(r["move"]["p90_pct"], 1.0)
        self.assertAlmostEqual(
            r["move"]["expected_close"], prices[days[-2]] * 1.01, places=4
        )
        self.assertAlmostEqual(
            r["move"]["expected_change"], prices[days[-2]] * 0.01, places=4
        )
        self.assertEqual(r["evaluation"]["mae_pct"], 0.0)
        self.assertEqual(r["evaluation"]["zero_mae_pct"], 1.0)

    def test_signed_downside_ties_and_multi_session_target(self):
        r = forecast.predict([99, 100] * 210, lead=2)
        self.assertGreater(r["move"]["expected_pct"], 0.6)
        self.assertAlmostEqual(r["move"]["down_avg_pct"], -1.0)
        self.assertAlmostEqual(r["move"]["up_avg_pct"], 100 / 99, places=4)
        self.assertLess(r["move"]["p10_pct"], 0)
        self.assertGreater(r["move"]["p90_pct"], 0)
        self.assertTrue(0 <= r["evaluation"]["coverage_80"] <= 1)
        flat = forecast.predict([99] * 410)
        self.assertEqual(flat["move"]["expected_pct"], 0)
        self.assertIsNone(flat["move"]["up_avg_pct"])
        self.assertIsNone(flat["move"]["down_avg_pct"])
        self.assertEqual(flat["evaluation"]["coverage_80"], 1)
