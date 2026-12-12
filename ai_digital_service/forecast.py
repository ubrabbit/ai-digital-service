"""Calendar-aware forecasts from finalized daily observations."""

from datetime import date, datetime
from itertools import pairwise
from math import isfinite
from statistics import fmean

from .instruments import ASSETS, MODEL
from .sessions import SHANGHAI, schedule

TRAIN = 252
TEST = 104
LOOKBACK = 12
HISTORY = TRAIN + TEST + LOOKBACK + 1


def weekly_dates(days: list[date]) -> list[date]:
    week_ends = {}
    for d in days:
        week_ends[d.isocalendar()[:2]] = d
    return list(week_ends.values())


def periods(asset: str, now: datetime) -> tuple[list[date], list[date]]:
    """Return complete session dates plus exactly one future target per horizon."""
    closes = schedule(asset, now.astimezone(SHANGHAI).year)

    def through_target(days: list[date]) -> list[date]:
        index = next(i for i, d in enumerate(days) if closes[d] > now)
        return days[index - HISTORY : index + 1]

    days = list(closes)
    return through_target(days), through_target(weekly_dates(days))


def _estimate(outcomes: list[float], states: list, current: tuple) -> dict:
    """Shrink the conditional distribution toward the same 252-session pool."""
    state, scale = current
    ranked = []
    matched = 0
    wins = prior_wins = positive = negative = positive_weight = negative_weight = 0.0
    for r, (past, past_scale) in zip(outcomes, states, strict=True):
        label = _label(r)
        prior_wins += label
        same = past == state
        if same:
            matched += 1
            wins += label
        weight = same + 40 / TRAIN
        # Scale only the interval. Each historical volatility estimate ends
        # at its own issue date, before its target return was observed.
        adjusted = r * scale / past_scale if scale and past_scale else r
        ranked.append((max(-100.0, adjusted), weight))
        if r > 0:
            positive += weight * r
            positive_weight += weight
        elif r < 0:
            negative += weight * r
            negative_weight += weight
    base = (prior_wins + 1) / (TRAIN + 2)
    total = matched + 40
    p = (wins + 40 * base) / total
    large_moves = sum(w for change, w in ranked if abs(change) >= 2)
    cumulative = 0.0
    low = None
    for high, weight in sorted(ranked):
        cumulative += weight
        if low is None and cumulative >= 0.1 * total:
            low = high
        if cumulative >= 0.9 * total:
            break
    return {
        "p_up": round(p, 6),
        "p_down": round(1 - round(p, 6), 6),
        "matched": matched,
        "base_up": round(base, 6),
        "risk": {"probability_abs_move_ge_2pct": round(large_moves / total, 6)},
        "move": {
            "expected_pct": round((positive + negative) / total, 6),
            "up_avg_pct": round(positive / positive_weight, 6)
            if positive_weight
            else None,
            "down_avg_pct": round(negative / negative_weight, 6)
            if negative_weight
            else None,
            "p10_pct": round(low, 6),
            "p90_pct": round(high, 6),
        },
    }


def _label(r: float) -> float:
    return 1.0 if r > 0 else 0.0 if r < 0 else 0.5


def predict(values: list[float], *, lead: int = 1) -> dict:
    """Estimate direction conditional on the last move versus recent typical moves."""
    # At issue i, labels for the last lead-1 states are still unknown.
    # The final lead-1 historical issues cannot be evaluated either.
    gap = lead - 1
    n_test = min(TEST, len(values) - LOOKBACK - 1 - TRAIN - 2 * gap)
    if lead < 1 or n_test < 1 or any(not isfinite(x) or x <= 0 for x in values):
        raise ValueError("missing or invalid close history")
    returns = [100 * (b / a - 1) for a, b in pairwise(values)]
    states = []
    for i in range(LOOKBACK - 1, len(returns)):
        scale = fmean(abs(r) for r in returns[i - LOOKBACK + 1 : i + 1])
        move = returns[i]
        states.append(((move > 0, abs(move) > scale), scale))

    def estimate(i: int) -> dict:
        # The last training outcome is known at close i even for longer leads.
        return _estimate(
            returns[LOOKBACK + i - TRAIN : LOOKBACK + i],
            states[i - TRAIN - gap : i - gap],
            states[i],
        )

    model_loss, base_loss, errors, sizes, covered = [], [], [], [], []
    stop = len(states) - 1 - gap
    for i in range(stop - n_test, stop):
        sample = estimate(i)
        change = returns[LOOKBACK + i + gap]
        actual = _label(change)
        model_loss.append((sample["p_up"] - actual) ** 2)
        base_loss.append((sample["base_up"] - actual) ** 2)
        move = sample["move"]
        sizes.append(abs(change))
        errors.append(abs(move["expected_pct"] - change))
        covered.append(move["p10_pct"] <= round(change, 6) <= move["p90_pct"])
    return {
        "model": MODEL,
        "train_n": TRAIN,
        **estimate(len(states) - 1),
        "evaluation": {
            "n": n_test,
            "brier": round(fmean(model_loss), 6),
            "base_brier": round(fmean(base_loss), 6),
            "mae_pct": round(fmean(errors), 6),
            "zero_mae_pct": round(fmean(sizes), 6),
            "coverage_80": round(fmean(covered), 6),
        },
    }


def forecast(
    asset: str,
    horizon: str,
    prices: dict[date, float],
    dates: list[date],
    *,
    lead: int = 1,
) -> dict:
    origin, target = dates[-2:]
    closes = schedule(asset, target.year)
    history = dates[:-1]
    if horizon in ("week", "next_week") and prices:
        # Young indices can have fewer weekly observations. Never skip a gap.
        first = min(prices)
        history = [d for d in history if d >= first]
    elif len(history) < HISTORY + 2 * (lead - 1):
        raise ValueError("incomplete daily history")
    try:
        values = [prices[d] for d in history]
    except KeyError as error:
        raise ValueError(f"missing close for {error.args[0]}") from error
    prediction = predict(values, lead=lead)
    reference = values[-1] if lead == 1 else None
    move = prediction["move"]
    for name in ("expected", "p10", "p90"):
        change = move[f"{name}_pct"] / 100
        move[f"{name}_close"] = (
            round(reference * (1 + change), 6) if reference else None
        )
    move["expected_change"] = (
        round(reference * move["expected_pct"] / 100, 6) if reference else None
    )
    return {
        "asset": asset,
        **ASSETS[asset]._asdict(),
        "horizon": horizon,
        "as_of": origin.isoformat(),
        "reference_close": reference,
        "as_of_price": values[-1],
        "target": target.isoformat(),
        "as_of_close": closes[origin].isoformat(),
        "expires_at": closes[target].isoformat(),
        **prediction,
    }


def timed_forecast(slot: dict, prices: dict[date, float]) -> dict:
    """Predict a single target session or a whole week from closed bars only."""
    asset = slot["asset"]
    as_of = date.fromisoformat(slot["as_of"])
    target = date.fromisoformat(slot["target"])
    history = [d for d in schedule(asset, target.year) if d <= as_of]
    if slot["horizon"] == "next_week":
        history = weekly_dates(history)
        lead = slot["lead_weeks"]
    else:
        lead = slot["lead_sessions"]
    dates = history[-(HISTORY + 2 * (lead - 1)) :] + [target]
    return {
        **slot,
        **forecast(asset, slot["horizon"], prices, dates, lead=lead),
        "status": "ready",
    }
