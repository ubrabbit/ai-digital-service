"""Walk forward over finalized index closes without querying or writing live forecasts.

Run from the service root with python -m scripts.roundtable_risk_study DIRECTORY.
Inputs are {sse,chinext,star50}.json maps of ISO trading dates to raw closes.
The end date must be a complete exchange week. Do not substitute future closes
for gaps or treat this market-level diagnostic as a strategy return series.
"""

import argparse
import json
from datetime import date
from itertools import pairwise
from math import isfinite, log, sqrt
from pathlib import Path
from statistics import fmean

import pandas as pd

from ai_digital_service.forecast import HISTORY, LOOKBACK, TRAIN, predict, weekly_dates
from ai_digital_service.sessions import schedule

ASSETS = ("sse", "chinext", "star50")


def load(root: Path, asset: str) -> dict[date, float]:
    raw = json.loads((root / f"{asset}.json").read_text())
    prices = {date.fromisoformat(k): v for k, v in raw.items()}
    if not prices or any(
        type(v) not in (int, float) or not isfinite(v) or v <= 0
        for v in prices.values()
    ):
        raise ValueError(f"{asset}: invalid close")
    sessions = schedule(asset, max(prices).year)
    if set(prices) != {d for d in sessions if min(prices) <= d <= max(prices)}:
        raise ValueError(f"{asset}: prices do not match exchange sessions")
    if max(prices) not in weekly_dates(list(sessions)):
        raise ValueError(f"{asset}: last week is incomplete")
    return prices


def rms(series: list[dict], dates: list[date]) -> float:
    return 100 * sqrt(
        fmean(log(p[b] / p[a]) ** 2 for p in series for a, b in pairwise(dates))
    )


def evaluate(root: Path) -> list[dict]:
    prices = [load(root, a) for a in ASSETS]
    days = sorted(set.intersection(*(set(p) for p in prices)))
    weeks = weekly_dates(days)
    rows = []
    for start, end in pairwise(weeks[TRAIN + LOOKBACK + 1 :]):
        i, j = days.index(start), days.index(end)
        # Allow for the first day's close before measuring the remaining week.
        if j - i < 2:
            continue
        weak = 0
        risks, losses, benchmarks = [], [], []
        for p in prices:
            history = weekly_dates(sorted(d for d in p if d <= start))
            values = [p[d] for d in history[-HISTORY:]]
            prediction = predict(values)
            risk = prediction["risk"]["probability_abs_move_ge_2pct"]
            risks.append(risk)
            weak += (
                prediction["p_up"] < prediction["base_up"]
                and prediction["move"]["expected_pct"] < 0
            )
            event = abs(p[end] / p[start] - 1) >= 0.02
            prior = fmean(
                abs(b / a - 1) >= 0.02 for a, b in pairwise(values[-TRAIN - 1 :])
            )
            losses.append((risk - event) ** 2)
            benchmarks.append((prior - event) ** 2)
        rows.append(
            {
                "issue": str(start),
                "target": str(end),
                "weak": weak >= 2,
                "elevated": sum(r >= 0.5 for r in risks) >= 2,
                "risk": fmean(risks),
                "brier": fmean(losses),
                "base_brier": fmean(benchmarks),
                "trailing_rms": rms(prices, days[i - 20 : i + 1]),
                "realized_rms": rms(prices, days[i + 1 : j + 1]),
                "return_pct": 100 * fmean(p[end] / p[days[i + 1]] - 1 for p in prices),
            }
        )
    if len(rows) < 4:
        raise ValueError("insufficient complete weeks")
    return rows


def report(rows: list[dict]) -> dict:
    data = pd.DataFrame(rows)
    out = {"weeks": len(rows), "from": rows[0]["issue"], "through": rows[-1]["target"]}
    for flag, outcome in (("weak", "return_pct"), ("elevated", "realized_rms")):
        out[flag] = {}
        for value, group in data.groupby(flag):
            out[flag]["on" if value else "off"] = {
                "n": len(group),
                outcome: round(group[outcome].mean(), 4),
            }
    for score in ("risk", "trailing_rms"):
        rho = data[score].rank().corr(data["realized_rms"].rank())
        out[score + "_rho"] = round(rho, 4) if isfinite(rho) else None
    for score in ("brier", "base_brier"):
        out[score] = round(data[score].mean(), 5)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    sample = evaluate(parser.parse_args().directory)
    mid = len(sample) // 2
    print(
        json.dumps(
            [report(part) for part in (sample, sample[:mid], sample[mid:])], indent=2
        )
    )
