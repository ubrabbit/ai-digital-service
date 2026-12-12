"""Fixed Sina instruments for the public market board, separate from XAU forecasts."""

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo

from digital_oracle.http import UrllibJsonClient
from digital_oracle.providers._series import Observation

from .forecast import NY
from .sources import GOLD_URL, parse_daily

LOG = logging.getLogger("uvicorn.error")
SHANGHAI = ZoneInfo("Asia/Shanghai")
INSTRUMENTS = {
    "DINIW": "DINIW",
    "GC": "hf_GC",
    "SI": "hf_SI",
    "CAD": "hf_CAD",
    "AHD": "hf_AHD",
    "OIL": "hf_OIL",
    "LC0": "nf_LC0",
}
DXY_URL = "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/var%20dxy=/NewForexService.getDayKLine"
LITHIUM_URL = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20xau=/InnerFuturesNewService.getDailyKLine"
QUOTE_URL = "https://hq.sinajs.cn/list=" + ",".join(INSTRUMENTS.values())


def parse_dxy(text: str) -> tuple[Observation, ...]:
    _, marker, payload = text.strip().partition("var dxy=(")
    if not marker or not payload.endswith(");"):
        raise ValueError("unexpected dollar index response")
    rows = json.loads(payload[:-2])
    if not isinstance(rows, str) or not rows:
        raise ValueError("invalid dollar index series")
    result = []
    for line in rows.split("|")[-1100:]:
        fields = line.split(",")
        if len(fields) < 5:
            raise ValueError("incomplete dollar index")
        d = date.fromisoformat(fields[0]).isoformat()
        price = float(fields[4])
        if not isfinite(price) or price <= 0 or (result and d <= result[-1].date):
            raise ValueError("invalid dollar index")
        result.append(Observation(d, price))
    return tuple(result)


def daily(symbol: str) -> dict[date, float]:
    if symbol not in INSTRUMENTS:
        raise ValueError("unsupported market")
    client = UrllibJsonClient(timeout_seconds=6, retry_attempts=1)
    params = {"symbol": symbol}
    if symbol == "DINIW":
        rows = parse_dxy(client.get_text(DXY_URL, params=params))
    elif symbol == "LC0":
        rows = parse_daily(client.get_text(LITHIUM_URL, params=params), "d", "c")
    else:
        rows = parse_daily(client.get_text(GOLD_URL, params=params))
    return {date.fromisoformat(row.date): row.value for row in rows}


def parse_quotes(text: str) -> dict[str, dict]:
    records = dict(re.findall(r'var hq_str_(\w+)="([^"]*)";', text))
    result = {}
    for symbol, code in INSTRUMENTS.items():
        if not records.get(code):
            continue
        fields = records[code].split(",")
        try:
            if code == "DINIW":
                price, d, t = fields[1], fields[10], fields[0]
            elif code == "nf_LC0":
                price, d, t = fields[8], fields[17], fields[1]
            else:
                price, d, t = fields[0], fields[12], fields[6]
            stamp = datetime.fromisoformat(d + "T" + t).replace(tzinfo=SHANGHAI)
            # International sessions cross midnight in China. Roll after the NY break.
            session = (
                stamp.date()
                if symbol == "LC0"
                else (stamp.astimezone(NY) + timedelta(hours=6)).date()
            )
            value = float(price)
            if not isfinite(value) or value <= 0 or session.weekday() > 4:
                raise ValueError("invalid quote")
            result[symbol] = {
                "price": value,
                "date": session.isoformat(),
                "quoted_at": stamp.astimezone(timezone.utc).isoformat(),
            }
        except (ValueError, IndexError):
            LOG.warning("Invalid quote for %s", symbol)
    return result


def quotes() -> dict[str, dict]:
    client = UrllibJsonClient(
        timeout_seconds=6,
        retry_attempts=1,
        headers={"Referer": "https://finance.sina.com.cn/"},
    )
    return parse_quotes(client.get_text(QUOTE_URL))


def market_series(
    symbol: str, prices: dict[date, float], quote: dict | None, now: datetime
) -> dict | None:
    today = now.astimezone(SHANGHAI).date()
    bars = {d: prices[d] for d in sorted(prices) if d <= today}
    if len(bars) < 2 or (today - max(bars)).days > 10:
        return None
    stamp = None
    if quote and datetime.fromisoformat(quote["quoted_at"]) <= now + timedelta(
        seconds=5
    ):
        session = date.fromisoformat(quote["date"])
        if session > max(bars) or (
            session == max(bars)
            and (now - datetime.fromisoformat(quote["quoted_at"])).total_seconds()
            < 3600
        ):
            bars[session] = quote["price"]
            stamp = quote["quoted_at"]
    return {
        "source": "Sina",
        "symbol": symbol,
        "currency": {"LC0": "CNY", "DINIW": "index"}.get(symbol, "USD"),
        "quoted_at": stamp,
        "history": [
            {"date": d.isoformat(), "price": p} for d, p in list(bars.items())[-300:]
        ],
    }
