"""Short SQLite transactions, unique issues and bounded public reads."""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from math import isfinite
from pathlib import Path


def encode(item: dict) -> str:
    return json.dumps(item, allow_nan=False, separators=(",", ":"))


class Archive:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS forecasts (
                    asset TEXT, horizon TEXT, issue TEXT, model TEXT,
                    payload TEXT NOT NULL, result TEXT,
                    PRIMARY KEY(asset,horizon,issue,model)
                );
                CREATE TABLE IF NOT EXISTS books (
                    observed_at TEXT PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS books_by_target
                    ON books(json_extract(payload,'$.target'),observed_at);
                CREATE TABLE IF NOT EXISTS factors (
                    horizon TEXT, as_of TEXT, observed_at TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(horizon,as_of,observed_at)
                );
            """)

            # Daily/weekly issues are keyed by target. Timed issues can share a
            # target over a holiday, so their identity is the publication time.
            if any(
                row[1] == "target" for row in db.execute("PRAGMA table_info(forecasts)")
            ):
                db.execute("ALTER TABLE forecasts RENAME COLUMN target TO issue")

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=2)

    def save_forecast(self, item: dict) -> dict:
        key = (
            item["asset"],
            item["horizon"],
            item.get("scheduled_at", item["target"]),
            item["model"],
        )
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO forecasts VALUES(?,?,?,?,?,NULL)",
                (*key, encode(item)),
            )
            row = db.execute(
                "SELECT payload FROM forecasts WHERE asset=? AND horizon=? AND issue=? AND model=?",
                key,
            ).fetchone()
            return json.loads(row[0])

    def latest(self) -> dict[tuple[str, str], dict]:
        with closing(self.connect()) as db:
            return {
                (a, h): json.loads(payload)
                for a, h, payload in db.execute(
                    """SELECT asset,horizon,payload FROM forecasts
                   WHERE result IS NULL ORDER BY issue,rowid"""
                )
            }

    def settle(self, asset: str, prices: dict[date, float], now: datetime) -> None:
        with closing(self.connect()) as db, db:
            for key, payload in db.execute(
                "SELECT rowid,payload FROM forecasts WHERE asset=? AND result IS NULL",
                (asset,),
            ).fetchall():
                item = json.loads(payload)
                price = prices.get(date.fromisoformat(item["target"]))
                if (
                    now < datetime.fromisoformat(item["expires_at"])
                    or price is None
                    or not isfinite(price)
                    or price <= 0
                ):
                    continue
                base = item["reference_close"]
                if base is None:
                    base = prices.get(date.fromisoformat(item["comparison_date"]))
                    if base is None or not isfinite(base) or base <= 0:
                        continue
                change = 100 * (price / base - 1)
                actual = 1 if price > base else 0 if price < base else 0.5
                result = {
                    "close": price,
                    "reference_close": base,
                    "change_pct": round(change, 6),
                    "actual_up": actual,
                    "settled_at": now.isoformat(),
                    "brier": round((item["p_up"] - actual) ** 2, 8),
                    "base_brier": round((item["base_up"] - actual) ** 2, 8),
                }
                if "move" in item:
                    result["absolute_error_pct"] = round(
                        abs(change - item["move"]["expected_pct"]), 6
                    )
                if "risk" in item:
                    event = abs(change) >= 2
                    result["abs_move_ge_2pct"] = event
                    result["abs_move_brier"] = round(
                        (item["risk"]["probability_abs_move_ge_2pct"] - event) ** 2, 8
                    )
                db.execute(
                    "UPDATE forecasts SET result=? WHERE rowid=? AND result IS NULL",
                    (encode(result), key),
                )

    def forecasts(self, asset: str, horizon: str) -> list[dict]:
        with closing(self.connect()) as db:
            return [
                {
                    **json.loads(payload),
                    "result": json.loads(result) if result else None,
                }
                for payload, result in db.execute(
                    """SELECT payload,result FROM forecasts WHERE asset=? AND horizon=?
                   ORDER BY issue DESC,rowid DESC LIMIT 104""",
                    (asset, horizon),
                )
            ]

    def save_book(self, item: dict) -> None:
        stamp = item["observed_at"]
        cutoff = (datetime.fromisoformat(stamp) - timedelta(days=365)).isoformat()
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO books VALUES(?,?)", (stamp, encode(item)))
            db.execute("DELETE FROM books WHERE observed_at<?", (cutoff,))

    def books(self, target: str | None = None) -> list[dict]:
        with closing(self.connect()) as db:
            if target is None:
                rows = db.execute(
                    "SELECT payload FROM books ORDER BY observed_at DESC LIMIT 288"
                )
            else:
                rows = db.execute(
                    """SELECT payload FROM books WHERE json_extract(payload,'$.target')=?
                        ORDER BY observed_at DESC LIMIT 288""",
                    (target,),
                )
            return [json.loads(row[0]) for row in rows]

    def save_factors(self, horizon: str, values: dict, now: datetime) -> None:
        if not values:
            return
        as_of = max(row["date"] for row in values.values())
        with closing(self.connect()) as db, db:
            last = db.execute(
                """SELECT payload FROM factors WHERE horizon=? AND as_of=?
                   ORDER BY observed_at DESC LIMIT 1""",
                (horizon, as_of),
            ).fetchone()
            previous = json.loads(last[0]) if last else {}
            # Only append an observation when an input advances or first arrives.
            updated = previous.copy()
            for key, row in values.items():
                if key not in previous or row["date"] > previous[key]["date"]:
                    updated[key] = row
            if updated != previous:
                db.execute(
                    "INSERT INTO factors VALUES(?,?,?,?)",
                    (horizon, as_of, now.isoformat(), encode(updated)),
                )

    def factors(self, horizon: str) -> list[dict]:
        with closing(self.connect()) as db:
            return [
                {"as_of": d, "observed_at": stamp, **json.loads(payload)}
                for d, stamp, payload in db.execute(
                    """SELECT as_of,observed_at,payload FROM factors WHERE horizon=?
                   ORDER BY as_of DESC,observed_at DESC LIMIT 104""",
                    (horizon,),
                )
            ]
