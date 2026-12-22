"""Natural-language time window parsing. Calendar words ("yesterday", "today") are interpreted in the configured timezone."""
from __future__ import annotations
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from app.models import TimeRange

_UNITS = {"m": "minutes", "min": "minutes", "mins": "minutes", "minute": "minutes", "minutes": "minutes",
          "h": "hours", "hr": "hours", "hrs": "hours", "hour": "hours", "hours": "hours",
          "d": "days", "day": "days", "days": "days", "w": "weeks", "wk": "weeks", "week": "weeks", "weeks": "weeks"}
_REL = re.compile(r"\b(?:last|past|previous|in the last|within the last)\s+(\d+)\s*(minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|wks?|w)\b", re.I)
_REL1 = re.compile(r"\b(?:last|past)\s+(minute|hour|day|week)\b", re.I)
_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}))?\b")


def _day_bounds(d: datetime, tz: ZoneInfo) -> tuple[datetime, datetime]:
    s = datetime(d.year, d.month, d.day, tzinfo=tz)
    return s, s + timedelta(days=1)


def _utc(x: datetime) -> datetime:
    return x.astimezone(timezone.utc)


def parse_time(text: str, now: datetime | None = None, tz_name: str = "UTC") -> TimeRange | None:
    tz = ZoneInfo(tz_name)
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    now_floor = now.replace(second=0, microsecond=0)   # stable cache keys for relative windows
    t = text.lower()

    m = _ISO.findall(text)
    if len(m) >= 2 and re.search(r"\b(between|from)\b", t):
        a, b = (_parse_iso(*x, tz) for x in m[:2])
        return TimeRange(_utc(a), _utc(b), f"{m[0][0]} to {m[1][0]}")
    if m and re.search(r"\b(since|after)\b", t):
        return TimeRange(_utc(_parse_iso(*m[0], tz)), _utc(now_floor), f"since {m[0][0]}")
    if m:
        s = _parse_iso(*m[0], tz)
        if m[0][1]:
            return TimeRange(_utc(s - timedelta(hours=1)), _utc(s + timedelta(hours=1)), f"around {m[0][0]} {m[0][1]}")
        return TimeRange(_utc(s), _utc(s + timedelta(days=1)), m[0][0])

    if "day before yesterday" in t:
        s, e = _day_bounds(now - timedelta(days=2), tz); return TimeRange(_utc(s), _utc(e), "day before yesterday")
    if "yesterday" in t:
        s, e = _day_bounds(now - timedelta(days=1), tz); return TimeRange(_utc(s), _utc(e), "yesterday")
    if re.search(r"\blast night\b", t):
        s, _ = _day_bounds(now - timedelta(days=1), tz)
        return TimeRange(_utc(s + timedelta(hours=18)), _utc(s + timedelta(hours=30)), "last night")
    if re.search(r"\b(today|so far today|this morning)\b", t):
        s, _ = _day_bounds(now, tz); return TimeRange(_utc(s), _utc(now_floor), "today")
    mm = _REL.search(t)
    if mm:
        n, unit = int(mm.group(1)), _UNITS[mm.group(2).lower()]
        return TimeRange(_utc(now_floor - timedelta(**{unit: n})), _utc(now_floor), f"last {n} {unit}")
    if "this week" in t:
        s, _ = _day_bounds(now - timedelta(days=now.weekday()), tz); return TimeRange(_utc(s), _utc(now_floor), "this week")
    if "last week" in t:
        mon, _ = _day_bounds(now - timedelta(days=now.weekday() + 7), tz)
        return TimeRange(_utc(mon), _utc(mon + timedelta(days=7)), "last week")
    if "this month" in t:
        s = datetime(now.year, now.month, 1, tzinfo=tz); return TimeRange(_utc(s), _utc(now_floor), "this month")
    if "last month" in t:
        first = datetime(now.year, now.month, 1, tzinfo=tz)
        prev = datetime((first - timedelta(days=1)).year, (first - timedelta(days=1)).month, 1, tzinfo=tz)
        return TimeRange(_utc(prev), _utc(first), "last month")
    mm = _REL1.search(t)
    if mm:
        unit = _UNITS[mm.group(1).lower()]
        return TimeRange(_utc(now_floor - timedelta(**{unit: 1})), _utc(now_floor), f"last {mm.group(1).lower()}")
    return None


def _parse_iso(date: str, hm: str, tz: ZoneInfo) -> datetime:
    y, mo, d = map(int, date.split("-"))
    h, mi = (map(int, hm.split(":")) if hm else (0, 0))
    return datetime(y, mo, d, h, mi, tzinfo=tz)


def default_window(hours: int, now: datetime | None = None) -> TimeRange:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0)
    return TimeRange(now - timedelta(hours=hours), now, f"last {hours} hours (default)")
