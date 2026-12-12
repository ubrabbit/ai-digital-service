"""A dependency-free signal adapter for Futu strategy jobs."""

import json
from collections.abc import Mapping
from datetime import datetime
from math import isclose
from urllib.request import urlopen

from .instruments import ASSETS, HORIZONS, MODEL


def fetch_factor(base_url: str, asset: str, horizon: str, now: datetime) -> float:
    """Call once per decision batch using a trusted service base URL."""
    if asset not in ASSETS or horizon not in HORIZONS:
        raise ValueError("unsupported forecast")
    url = f"{base_url.rstrip('/')}/v1/forecast/{asset}/{horizon}"
    with urlopen(url, timeout=2) as response:
        record = json.loads(response.read(16384))
    return strategy_factor(record, asset, horizon, now)


def strategy_factor(record: Mapping, asset: str, horizon: str, now: datetime) -> float:
    """A signed research feature in [-1,1]. Reject stale or future information."""
    if (
        asset not in ASSETS
        or horizon not in HORIZONS
        or record["asset"] != asset
        or record["horizon"] != horizon
        or record.get("model") != MODEL
    ):
        raise ValueError("forecast mismatch")
    origin = datetime.fromisoformat(record["as_of_close"])
    published = datetime.fromisoformat(record["generated_at"])
    expires = datetime.fromisoformat(record["expires_at"])
    if (
        origin.date().isoformat() != record["as_of"]
        or expires.date().isoformat() != record["target"]
        or not origin <= published <= now < expires
    ):
        raise ValueError("forecast outside its validity interval")
    up, down = record["p_up"], record["p_down"]
    if not (0 <= up <= 1 and 0 <= down <= 1 and isclose(up + down, 1)):
        raise ValueError("invalid probabilities")
    return up - down
