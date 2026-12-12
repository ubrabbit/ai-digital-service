"""Calendar-aware forecasts from finalized daily observations."""

from datetime import date, datetime, time
from functools import lru_cache
from itertools import pairwise
from math import isfinite
from statistics import fmean
from zoneinfo import ZoneInfo

import exchange_calendars as xc

NY = ZoneInfo("America/New_York")
SOURCES = {"gold": "Sina XAU spot", "ndx": "FRED NASDAQ100"}
TRAIN = 252
TEST = 104
LOOKBACK = 12
HISTORY = TRAIN + TEST + LOOKBACK + 1


@lru_cache(maxsize=4)
def schedule(asset: str, year: int) -> dict[date, datetime]:
    name = {"ndx": "XNAS", "gold": "CMES"}[asset]
    calendar = xc.get_calendar(name)
    sessions = calendar.schedule.loc[f"{year - 9}-01-01" : f"{year + 1}-02-01"]
    return {
        day.date(): close.to_pydatetime()
        if asset == "ndx"
        else datetime.combine(day.date(), time(17), NY)
        for day, close in sessions["close"].items()
    }


def periods(asset: str, now: datetime) -> tuple[list[date], list[date]]:
    """Return complete session dates plus exactly one future target per horizon."""
    closes = schedule(asset, now.astimezone(NY).year)
    week_ends = {}
    for d in closes:
        week_ends[d.isocalendar()[:2]] = d

    def through_target(days: list[date]) -> list[date]:
        index = next(i for i, d in enumerate(days) if closes[d] > now)
        return days[index - HISTORY : index + 1]

    return through_target(list(closes)), through_target(list(week_ends.values()))


def predict(values: list[float]) -> dict:
    """Estimate direction conditional on the last move versus recent typical moves."""
    if len(values) < HISTORY or any(not isfinite(x) or x <= 0 for x in values):
        raise ValueError("missing or invalid close history")
    returns = [b / a - 1 for a, b in pairwise(values)]
    # A tie has half credit, matching a 50/50 settlement.
    labels = [1.0 if r > 0 else 0.0 if r < 0 else 0.5 for r in returns]
    states = []
    for i in range(LOOKBACK - 1, len(returns)):
        scale = fmean(abs(r) for r in returns[i - LOOKBACK + 1 : i + 1])
        move = returns[i]
        states.append((move > 0, abs(move) > scale))

    def estimate(i: int) -> tuple[float, float, int]:
        # State j is known at close j. Its label is known only at close j+1.
        outcomes = labels[LOOKBACK + i - TRAIN : LOOKBACK + i]
        base = (sum(outcomes) + 1) / (TRAIN + 2)
        similar = [
            y for state, y in zip(states[i - TRAIN : i], outcomes) if state == states[i]
        ]
        return (sum(similar) + 40 * base) / (len(similar) + 40), base, len(similar)

    model_loss, base_loss = [], []
    for i in range(len(states) - 1 - TEST, len(states) - 1):
        p, base, _ = estimate(i)
        actual = labels[LOOKBACK + i]
        model_loss.append((p - actual) ** 2)
        base_loss.append((base - actual) ** 2)
    p, base, n = estimate(len(states) - 1)
    return {
        "model": "conditional-frequency-v1",
        "p_up": round(p, 6),
        "p_down": round(1 - p, 6),
        "matched": n,
        "train_n": TRAIN,
        "base_up": round(base, 6),
        "evaluation": {
            "n": TEST,
            "brier": round(fmean(model_loss), 6),
            "base_brier": round(fmean(base_loss), 6),
        },
    }


def forecast(
    asset: str, horizon: str, prices: dict[date, float], dates: list[date]
) -> dict:
    origin, target = dates[-2:]
    closes = schedule(asset, target.year)
    try:
        values = [prices[d] for d in dates[:-1]]
    except KeyError as error:
        raise ValueError(f"missing close for {error.args[0]}") from error
    return {
        "asset": asset,
        "source": SOURCES[asset],
        "horizon": horizon,
        "as_of": origin.isoformat(),
        "reference_close": values[-1],
        "target": target.isoformat(),
        "as_of_close": closes[origin].isoformat(),
        "expires_at": closes[target].isoformat(),
        **predict(values),
    }
