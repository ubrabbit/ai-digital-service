"""Only scheduled collection can reach these fixed upstreams."""

import json
import os
from datetime import date, datetime, timezone
from math import isfinite

import httpx

from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers._series import Observation
from digital_oracle.providers.fred import FredProvider
from digital_oracle.providers.polymarket import PolymarketProvider

from .instruments import ASSETS

INDEX_URL = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketData.getKLineData"
GOLD_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
    "var%20xau=/GlobalFuturesService.getGlobalFuturesDailyKLine"
)
MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]


class FeedClient:
    """Shared egress for FRED, Polymarket and the Sina intraday batch."""

    def get_text(self, url: str, *, params=None, headers=None) -> str:
        response = httpx.get(
            url,
            params=params,
            headers=headers,
            proxy=os.getenv("DIGITAL_FEED_PROXY") or None,
            trust_env=False,
            timeout=20,
        )
        response.raise_for_status()
        return response.text

    def get_json(self, url: str, *, params=None):
        return json.loads(self.get_text(url, params=params))


def parse_daily(
    text: str, date_key: str = "date", close_key: str = "close"
) -> tuple[Observation, ...]:
    # The service returns a JavaScript assignment. Decode the JSON array only.
    _, marker, payload = text.strip().partition("var xau=(")
    if not marker or not payload.endswith(");"):
        raise ValueError("unexpected daily response")
    return daily_rows(json.loads(payload[:-2]), date_key, close_key)


def daily_rows(rows: list, date_key: str, close_key: str) -> tuple[Observation, ...]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
        raise ValueError("unexpected history size")
    result = []
    for row in rows:
        d = date.fromisoformat(row[date_key]).isoformat()
        close = float(row[close_key])
        if not isfinite(close) or close <= 0 or (result and result[-1].date >= d):
            raise ValueError("invalid daily series")
        result.append(Observation(d, close))
    return tuple(result)


def history(asset: str) -> dict[date, float]:
    if asset not in ASSETS:
        raise ValueError("unknown asset")
    instrument = ASSETS[asset]
    if instrument.calendar == "XNAS":
        rows = (
            FredProvider(FeedClient())
            .get_series(instrument.symbol, history_days=3650, allow_unlisted=True)
            .observations
        )
    else:
        client = UrllibJsonClient(timeout_seconds=8, retry_attempts=2)
        params = {"symbol": instrument.symbol}
        if instrument.calendar == "XSHG":
            # Request enough daily bars for the weekly training and evaluation windows.
            params.update(scale=240, ma="no", datalen=1970)
            rows = daily_rows(client.get_json(INDEX_URL, params=params), "day", "close")
        else:
            rows = parse_daily(client.get_text(GOLD_URL, params=params))
    return {date.fromisoformat(row.date): row.value for row in rows}


def market_book(
    provider: PolymarketProvider, target: str, now: datetime
) -> dict | None:
    """Independent Pyth-based daily market. Never use its quote as a model label."""
    day = date.fromisoformat(target)
    slug = f"xauusd-up-or-down-on-{MONTHS[day.month - 1]}-{day.day}-{day.year}"
    event = provider.get_event(slug)
    if not event or event.slug != slug or event.closed or len(event.markets) != 1:
        return None
    market = event.markets[0]
    if (
        event.raw.get("seriesSlug") != "gold-daily-up-or-down"
        or market.slug != slug
        or not market.active
        or market.closed
        or not market.accepting_orders
        or not market.end_date
        or market.end_date[:10] != target
        or {o.name for o in market.outcomes} != {"Up", "Down"}
    ):
        return None
    result = {
        "slug": slug,
        "target": target,
        "condition_id": market.condition_id,
        "quality": "ok",
        "p_up": None,
        "observed_at": now.isoformat(),
    }
    if not market.condition_id or len(market.outcomes) != 2:
        return None
    stamps = []
    for side in ("Up", "Down"):
        token = market.token_id_for(side)
        if not token:
            return None
        book = provider.get_order_book(token)
        if (
            not book.timestamp_ms
            or book.token_id != token
            or book.market_id != market.condition_id
        ):
            return None
        stamp = datetime.fromtimestamp(book.timestamp_ms / 1000, timezone.utc)
        stamps.append(stamp)
        bid, ask = book.best_bid, book.best_ask
        if any(not 0 < x < 1 for x in (bid, ask) if x is not None):
            return None
        if bid is not None and ask is not None and bid > ask:
            return None
        for label, levels in (("bid", book.bids), ("ask", book.asks)):
            key = f"{side.lower()}_{label}"
            size = levels[0].size if levels else None
            if size is not None and (not isfinite(size) or size <= 0):
                return None
            result[key] = bid if label == "bid" else ask
            result[key + "_size"] = size
        result[side.lower() + "_quoted_at"] = stamp.isoformat()
        if bid is None or ask is None:
            result["quality"] = "one_sided"
        elif round(ask - bid, 6) > 0.10 and result["quality"] == "ok":
            result["quality"] = "wide"
    result["quoted_at"] = min(stamps).isoformat()
    if any(not -5 <= (now - stamp).total_seconds() <= 900 for stamp in stamps):
        result["quality"] = "stale"
    if result["quality"] == "ok":
        result["p_up"] = round((result["up_bid"] + result["up_ask"]) / 2, 6)
    return result
