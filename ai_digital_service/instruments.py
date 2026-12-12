"""The allowlist is shared by collection, read-only HTTP and the stdlib client."""

from typing import NamedTuple


class Instrument(NamedTuple):
    name: str
    symbol: str
    calendar: str
    source: str
    unit: str = "points"


ASSETS = {
    "gold": Instrument("黄金现货", "XAU", "CMES", "Sina XAU spot", "USD/troy_oz"),
    "silver": Instrument("白银现货", "XAG", "CMES", "Sina XAG spot", "USD/troy_oz"),
    "ndx": Instrument("纳斯达克100", "NASDAQ100", "XNAS", "FRED NASDAQ100"),
    "sse": Instrument("上证综指", "sh000001", "XSHG", "Sina sh000001"),
    "chinext": Instrument("创业板指", "sz399006", "XSHG", "Sina sz399006"),
    "star50": Instrument("科创50", "sh000688", "XSHG", "Sina sh000688"),
    "dividend": Instrument("红利ETF", "sh510880", "XSHG", "Sina sh510880", "CNY"),
}
SLOTS = ("today", "tomorrow", "next_monday", "next_friday", "next_week")
HORIZONS = ("day", "week", *SLOTS)
MODEL = "conditional-frequency-v3"
