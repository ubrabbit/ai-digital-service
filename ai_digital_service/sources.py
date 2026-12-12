"""Only scheduled collection can reach these fixed upstreams."""

import json
from datetime import date, datetime, timezone
from math import isfinite

from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers._series import Observation
from digital_oracle.providers.fred import FredProvider
from digital_oracle.providers.polymarket import PolymarketProvider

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


def parse_gold(text: str) -> tuple[Observation, ...]:
    # The service returns a JavaScript assignment. Decode the JSON array only.
    _, marker, payload = text.strip().partition("var xau=(")
    if not marker or not payload.endswith(");"):
        raise ValueError("unexpected XAU response")
    rows = json.loads(payload[:-2])
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
        raise ValueError("unexpected history size")
    result = []
    for row in rows:
        d = date.fromisoformat(row["date"]).isoformat()
        close = float(row["close"])
        if not isfinite(close) or close <= 0 or (result and result[-1].date >= d):
            raise ValueError("invalid XAU series")
        result.append(Observation(d, close))
    return tuple(result)


def history(asset: str) -> dict[date, float]:
    client = UrllibJsonClient(timeout_seconds=8, retry_attempts=2)
    if asset == "ndx":
        rows = (
            FredProvider(client)
            .get_series("NASDAQ100", history_days=3650, allow_unlisted=True)
            .observations
        )
    elif asset == "gold":
        rows = parse_gold(client.get_text(GOLD_URL, params={"symbol": "XAU"}))
    else:
        raise ValueError("unknown asset")
    return {date.fromisoformat(row.date): row.value for row in rows}


def market_quote(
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
    token = market.token_id_for("Up")
    if not token:
        return None
    book = provider.get_order_book(token)
    bid, ask = book.best_bid, book.best_ask
    if (
        not book.timestamp_ms
        or book.token_id != token
        or book.market_id != market.condition_id
        or bid is None
        or ask is None
        or not 0 < bid <= ask < 1
        or round(ask - bid, 6) > 0.10
    ):
        return None
    stamp = datetime.fromtimestamp(book.timestamp_ms / 1000, timezone.utc)
    if not -5 <= (now - stamp).total_seconds() <= 900:
        return None
    return {
        "slug": slug,
        "up_bid": bid,
        "up_ask": ask,
        "p_up": round((bid + ask) / 2, 6),
        "quoted_at": stamp.isoformat(),
    }
