import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from ai_digital_service.api import create_app
from ai_digital_service.archive import Archive
from ai_digital_service.collector import Collector
from ai_digital_service.forecast import predict
from ai_digital_service.sessions import SHANGHAI, schedule
from service_tests.redis_case import RedisCase


def local(stamp):
    return datetime.fromisoformat(stamp).replace(tzinfo=SHANGHAI)


def emotion(code="SH.513100"):
    return {
        "stock_code": code,
        "emotions": [
            {
                "ktype": "K_DAY",
                "time": "2026-12-11T00:00:00",
                "date_key": "2026-12-14",
                "update_at": "2026-12-14T13:30:29",
                "emotion": -3,
                "emotion_score": -0.851,
                "previous_emotion": -5,
                "previous_time": "2026-12-10T00:00:00",
            }
        ],
    }


class Risk(RedisCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = local("2026-12-14 14:28")
        self.store = Archive(Path(folder.name) / "archive.sqlite3")
        self.c = Collector(self.store, clock=lambda: self.now)
        self.client = self.http(
            create_app(self.c.records, clock=lambda: self.now, archive=self.store)
        )
        self.c.prices["ndx"] = {
            d: 100 + n % 9
            for n, d in enumerate(schedule("ndx", 2026))
            if d <= date(2026, 12, 11)
        }

    def collect_inputs(self, rows, vix=26):
        with (
            patch("httpx.post") as post,
            patch(
                "ai_digital_service.collector.fred_series",
                return_value={
                    date(2026, 12, 1) + timedelta(days=i): vix - 10 + i
                    for i in range(11)
                },
            ),
        ):
            post.return_value.json.return_value = {"success": True, "data": rows}
            self.c.collect_risk()
            self.assertEqual(post.call_args.kwargs["json"], {"ktypes": ["K_DAY"]})
            self.assertFalse(post.call_args.kwargs["follow_redirects"])
        self.now = local("2026-12-14 14:30:02")
        self.c.publish()
        return self.client.get("/v1/forecast/ndx/tomorrow").json()["risk"]

    def test_paired_risk_is_immutable_and_week_settles_against_actual_friday(self):
        risk = self.collect_inputs([emotion()])
        self.assertEqual(risk["emotion_level"], -3)
        self.assertEqual(risk["emotion_trend"], "recovering")
        self.assertEqual(risk["emotion_change"], 2)
        self.assertEqual(risk["emotion_as_of"], "2026-12-11")
        self.assertEqual(risk["emotion_source"], "SH.513100")
        self.assertEqual(risk["vix"]["value"], 26)
        self.assertIn("acceleration", risk["vix"])
        self.assertEqual(risk["volatility_risk"], "high")
        p = risk["probability_abs_move_ge_2pct"]
        self.assertTrue(0 <= p <= 1)
        saved = self.client.get("/v1/forecast/ndx/next_week").json()
        self.assertEqual(saved["risk"]["emotion_level"], -3)
        self.assertEqual(saved["comparison_date"], "2026-12-18")
        self.c.prices["ndx"][date(2026, 12, 18)] = 9999
        self.c.publish()
        self.assertEqual(Collector(self.store).records["ndx", "next_week"], saved)
        self.store.settle(
            "ndx",
            {
                date(2026, 12, 18): 100,
                date(2026, 12, 23): 110,
                date(2026, 12, 24): 102,
            },
            local("2026-12-25 07:00"),
        )
        past = self.client.get("/v1/history/ndx/next_week").json()["items"][0]
        self.assertEqual(past["risk"], saved["risk"])
        self.assertEqual(past["result"]["change_pct"], 2)
        self.assertTrue(past["result"]["abs_move_ge_2pct"])
        self.assertAlmostEqual(
            past["result"]["abs_move_brier"],
            (1 - saved["risk"]["probability_abs_move_ge_2pct"]) ** 2,
        )

    def test_future_partial_or_stale_emotion_cannot_become_current(self):
        for field, val in (
            ("time", "2026-12-14T00:00:00"),
            ("time", "2026-12-10T00:00:00"),
            ("update_at", "2026-12-14T14:33:00"),
            ("emotion", 6),
        ):
            with self.subTest(field=field, val=val):
                row = emotion()
                row["emotions"][0][field] = val
                from ai_digital_service.risk import emotion_snapshot

                self.assertIsNone(
                    emotion_snapshot(row["emotions"][0], self.now, self.now)
                )
        risk = self.collect_inputs([emotion("SH.518880")], vix=24)
        self.assertIsNone(risk["emotion_level"])
        self.assertIsNone(risk["emotion_trend"])
        self.assertNotEqual(risk["volatility_risk"], "high")

    def test_missing_inputs_are_not_neutral_and_cannot_veto_forecast(self):
        self.now = local("2026-12-14 14:31")
        self.c.publish()
        item = self.c.records["ndx", "tomorrow"]
        self.assertIsNone(item["risk"]["vix"])
        self.assertIsNone(item["risk"]["emotion_level"])
        self.assertEqual(item["risk"]["volatility_risk"], "unknown")
        self.assertEqual(
            item["p_up"],
            predict(list(self.c.prices["ndx"].values())[-371:], lead=2)["p_up"],
        )

    def test_late_start_does_not_backdate_risk_to_the_scheduled_issue(self):
        self.now = local("2026-12-14 14:30:01")
        risk = self.collect_inputs([emotion()])
        self.assertIsNone(risk["emotion_level"])
        self.assertIsNone(risk["vix"])
        self.assertEqual(risk["volatility_risk"], "unknown")
        self.c.publish_rolling("ndx", {})
        current = self.c.records["ndx", "day"]["risk"]
        self.assertEqual(current["emotion_level"], -3)
        self.assertEqual(current["vix"]["value"], 26)

    def test_missing_previous_time_only_removes_the_trend(self):
        row = emotion()
        del row["emotions"][0]["previous_time"]
        risk = self.collect_inputs([row])
        self.assertEqual(risk["emotion_level"], -3)
        self.assertIsNone(risk["emotion_change"])
        self.assertIsNone(risk["emotion_trend"])

    def test_large_move_probability_uses_target_distribution(self):
        for magnitude, expected in ((0.005, 0), (0.03, 1)):
            prices = [100]
            for i in range(400):
                prices.append(prices[-1] * (1 + magnitude * (-1) ** i))
            self.assertEqual(
                predict(prices)["risk"]["probability_abs_move_ge_2pct"], expected
            )
