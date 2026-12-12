"""Beijing publication dates and exchange session dates are distinct."""

from bisect import bisect_left, bisect_right
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars as xc

from .instruments import ASSETS

NY = ZoneInfo("America/New_York")
SHANGHAI = ZoneInfo("Asia/Shanghai")
MORNING = time(9)
AFTERNOON = time(14, 30)
DAY = timedelta(days=1)

# The current XSHG release ends in December 2026. Extend only the published
# State Council holidays, never weekend makeup days. Flag these dates explicitly.
# https://www.gov.cn/zhengce/content/202611/content_7085101.htm
CN_HOLIDAYS_2027 = {
    (1, 1),
    (2, 5),
    (2, 8),
    (2, 9),
    (2, 10),
    (2, 11),
    (2, 12),
    (4, 5),
    (5, 3),
    (5, 4),
    (5, 5),
    (6, 9),
    (9, 15),
    (10, 1),
    (10, 4),
    (10, 5),
    (10, 6),
    (10, 7),
}


@lru_cache(maxsize=9)
def sessions(name: str, year: int) -> dict[date, datetime]:
    calendar = xc.get_calendar(name)
    end = date(year + 1, 2, 1)
    rows = calendar.schedule.loc[f"{year - 9}-01-01" : end.isoformat()]
    result = {
        day.date(): datetime.combine(day.date(), time(17), NY)
        if name == "CMES"
        else close.to_pydatetime()
        for day, close in rows["close"].items()
    }
    if name == "XSHG" and calendar.last_session.year == 2026 and end.year >= 2027:
        d = date(2027, 1, 1)
        while d.year == 2027 and d <= end:
            if d.weekday() < 5 and (d.month, d.day) not in CN_HOLIDAYS_2027:
                result[d] = datetime.combine(d, time(15), SHANGHAI).astimezone(
                    timezone.utc
                )
            d += DAY
    return result


def schedule(asset: str, year: int) -> dict[date, datetime]:
    return sessions(ASSETS[asset].calendar, year)


def next_boundary(now: datetime) -> datetime:
    local = now.astimezone(SHANGHAI)
    for mark in (MORNING, AFTERNOON):
        if local.time() < mark:
            return datetime.combine(local.date(), mark, SHANGHAI)
    return datetime.combine(local.date() + DAY, time(), SHANGHAI)


def slots(asset: str, now: datetime) -> dict[str, dict]:
    today = now.astimezone(SHANGHAI).date()
    closes = schedule(asset, today.year)
    days = list(closes)
    if not days or days[-1] < today:
        raise ValueError("calendar coverage exhausted")
    monday = today + (7 - today.weekday()) * DAY
    friday = monday + 4 * DAY
    i = bisect_left(days, monday)
    first = days[i] if i < len(days) else None
    # A fully closed week moves both anchors to the next week with sessions.
    week_end = first + (4 - first.weekday()) * DAY if first else friday
    last = days[bisect_right(days, week_end) - 1] if first else None
    j = bisect_right(days, today)
    tomorrow = days[j] if j < len(days) else None
    # Weekly anchors refresh on completed sessions and roll at Monday midnight.
    boundary = datetime.combine(monday - 7 * DAY, time(), SHANGHAI)
    latest = next(d for d in reversed(days) if closes[d] <= now)
    weekly = max(boundary, closes[latest]).astimezone(SHANGHAI)
    targets = {
        "today": (
            today,
            today if today in closes else None,
            datetime.combine(today, MORNING, SHANGHAI),
        ),
        "tomorrow": (
            today + DAY,
            tomorrow,
            datetime.combine(today, AFTERNOON, SHANGHAI),
        ),
        "next_monday": (monday, first, weekly),
        "next_friday": (friday, last, weekly),
        "next_week": (friday, last, datetime.combine(today, AFTERNOON, SHANGHAI)),
    }
    result = {}
    for name, (requested, target, issue) in targets.items():
        slot = result[name] = {
            "asset": asset,
            "horizon": name,
            "requested_date": requested.isoformat(),
            "target": target.isoformat() if target else None,
            "scheduled_at": issue.isoformat(),
            "calendar_provisional": ASSETS[asset].calendar == "XSHG"
            and max(requested, target or requested).year
            > xc.get_calendar("XSHG").last_session.year,
        }
        if not target:
            slot["status"] = "closed" if name == "today" else "calendar_unavailable"
            continue
        idx = bisect_left(days, target)
        comparison = i - 1 if name == "next_week" else idx - 1
        prior = comparison
        if name == "next_week":
            # The current week's close can still be unknown at 14:30 on Friday.
            if closes[days[comparison]] > issue:
                prior = bisect_left(days, monday - 7 * DAY) - 1
            slot["lead_weeks"] = 1 if prior == comparison else 2
        else:
            while closes[days[prior]] > issue:
                prior -= 1
        slot.update(
            as_of=days[prior].isoformat(),
            comparison_date=days[comparison].isoformat(),
            lead_sessions=idx - prior,
            expires_at=closes[target].isoformat(),
            status="scheduled"
            if now < issue
            else "expired"
            if now >= closes[target]
            else "unavailable",
        )
    return result
