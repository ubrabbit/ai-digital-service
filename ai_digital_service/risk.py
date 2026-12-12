"""Risk context is frozen with each issue. Neither input changes direction."""

from datetime import datetime, timedelta
from math import isfinite

import httpx

from .factors import WINDOWS, feature
from .sessions import NY, SHANGHAI, schedule

# No commodity-equity or CSI 300 proxy for silver or the Shanghai Composite.
ETF = {
    "gold": "SH.518880",
    "ndx": "SH.513100",
    "chinext": "SZ.159915",
    "star50": "SH.588000",
    "dividend": "SH.510880",
}


def daily_emotions() -> dict:
    response = httpx.post(
        "http://futu-gateway:8080/api/v1/emotions/market_trace/",
        json={"ktypes": ["K_DAY"]},
        timeout=3,
        follow_redirects=False,
        trust_env=False,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("success") is not True:
        raise ValueError("Futu daily emotions unavailable")
    return {
        stock["stock_code"]: row
        for stock in payload["data"]
        if stock["stock_code"] in ETF.values()
        for row in stock["emotions"]
        if row["ktype"] == "K_DAY"
    }


def _shanghai(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    return (
        stamp.astimezone(SHANGHAI) if stamp.tzinfo else stamp.replace(tzinfo=SHANGHAI)
    )


def emotion_snapshot(row: dict, observed: datetime, cutoff: datetime) -> dict | None:
    """The daily bar's timestamp, not the trace key, identifies the observation."""
    closes = schedule("sse", cutoff.astimezone(SHANGHAI).year)
    completed = (d for d in reversed(closes) if closes[d] <= cutoff)
    last, previous = next(completed), next(completed)
    try:
        bar = _shanghai(row["time"]).date()
        updated = _shanghai(row["update_at"])
        level = row["emotion"]
        score = row["emotion_score"]
        if (
            bar != last
            or not closes[last] <= updated <= observed
            or type(level) is not int
            or not -5 <= level <= 5
            or type(score) not in (int, float)
            or not isfinite(score)
        ):
            return None
        old = row.get("previous_emotion")
        change = trend = None
        if (
            type(old) is int
            and -5 <= old <= 5
            and row.get("previous_time")
            and _shanghai(row["previous_time"]).date() == previous
        ):
            change = level - old
            if old <= -2 and change > 0:
                trend = "recovering"
            elif level <= -2 and change < 0:
                trend = "worsening"
            else:
                trend = (
                    "rising" if change > 0 else "falling" if change < 0 else "steady"
                )
        return {
            "emotion_level": level,
            "emotion_score": score,
            "emotion_as_of": bar.isoformat(),
            "emotion_updated_at": updated.isoformat(),
            "emotion_observed_at": observed.isoformat(),
            "emotion_change": change,
            "emotion_trend": trend,
        }
    except (KeyError, TypeError, ValueError):
        return None


def risk_context(
    asset: str, cutoff: datetime, published: datetime, inputs: dict
) -> dict:
    code = ETF.get(asset)
    result = {
        "emotion_source": code,
        "emotion_level": None,
        "emotion_score": None,
        "emotion_as_of": None,
        "emotion_updated_at": None,
        "emotion_observed_at": None,
        "emotion_change": None,
        "emotion_trend": None,
        "vix": None,
    }
    if code and "emotion" in inputs:
        observed, rows = inputs["emotion"]
        if observed <= cutoff <= published and code in rows:
            result.update(emotion_snapshot(rows[code], observed, cutoff) or {})
    if "VIXCLS" in inputs:
        observed, prices = inputs["VIXCLS"]
        # The provider reports a US session label, not a Beijing calendar date.
        if observed <= cutoff <= published and published - observed < timedelta(
            hours=3
        ):
            last = (observed.astimezone(NY) - timedelta(hours=17)).date()
            vix = feature("VIXCLS", prices, last, WINDOWS["day"])
            if vix:
                result["vix"] = {**vix, "observed_at": observed.isoformat()}
    level, vix = result["emotion_level"], result["vix"]
    high = (level is not None and level <= -2) or (vix and vix["value"] > 25)
    result["volatility_risk"] = (
        "high" if high else "normal" if vix or level is not None else "unknown"
    )
    return result
