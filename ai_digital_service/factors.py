"""Cross-market features. No intraday quotes or interpolated closes."""

from datetime import date
from math import isfinite, log

from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers.fred import FredProvider

WINDOWS = {"day": 5, "week": 20}
FRED_SERIES = ("DFII10", "DGS10", "VIXCLS")


def fred_series(name: str) -> dict[date, float]:
    if name not in FRED_SERIES:
        raise ValueError("unknown series")
    source = FredProvider(UrllibJsonClient(timeout_seconds=6, retry_attempts=1))
    rows = source.get_series(name, history_days=1100, allow_unlisted=True).observations
    return {date.fromisoformat(r.date): r.value for r in rows}


def feature(
    name: str, prices: dict[date, float], cutoff: date, window: int
) -> dict | None:
    days = sorted(d for d in prices if d <= cutoff)
    if len(days) < 2 * window + 1 or (cutoff - days[-1]).days > 7:
        return None
    a, b, c = (prices[days[-1 - i * window]] for i in (2, 1, 0))
    if not all(isfinite(x) for x in (a, b, c)):
        return None
    if name in ("DFII10", "DGS10"):
        trend, prior, unit = 100 * (c - b), 100 * (b - a), "bp"
    else:
        if min(a, b, c) <= 0:
            return None
        trend, prior, unit = log(c / b), log(b / a), "log_return"
    return {
        "date": days[-1].isoformat(),
        "value": c,
        "window": window,
        "unit": unit,
        "trend": round(trend, 8),
        "acceleration": round(trend - prior, 8),
    }


def features(series: dict, cutoff: date, horizon: str) -> dict:
    return {
        name: row
        for name, prices in series.items()
        if (row := feature(name, prices, cutoff, WINDOWS[horizon])) is not None
    }
