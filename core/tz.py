"""Everything time-related is IST. Store TIMESTAMPTZ, compare in IST."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")

DATE_CODE_RE = re.compile(r"^\d{8}$")
# BMS renders showtimes as "07:20 PM" / "12:00 AM"; some payloads use "19:20".
_TIME_12H_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*([AaPp])\.?[Mm]\.?\s*$")
_TIME_24H_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def now_ist() -> datetime:
    return datetime.now(IST)


def to_ist(dt: datetime) -> datetime:
    """Normalise any datetime to IST; naive input is assumed to be IST."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def date_code(day: date) -> str:
    """`date(2026, 7, 20)` -> `"20260720"` (BMS's dateCode format)."""
    return day.strftime("%Y%m%d")


def parse_date_code(code: str) -> date:
    if not DATE_CODE_RE.match(code or ""):
        raise ValueError(f"not a YYYYMMDD date code: {code!r}")
    return datetime.strptime(code, "%Y%m%d").date()


def parse_clock(value: str) -> time:
    """Parse "07:20 PM" or "19:20" into a `time`."""
    m = _TIME_12H_RE.match(value or "")
    if m:
        hour, minute, meridiem = int(m.group(1)), int(m.group(2)), m.group(3).upper()
        if hour == 12:
            hour = 0
        if meridiem == "P":
            hour += 12
        return time(hour=hour, minute=minute)
    m = _TIME_24H_RE.match(value or "")
    if m:
        return time(hour=int(m.group(1)), minute=int(m.group(2)))
    raise ValueError(f"unparseable showtime: {value!r}")


def show_datetime(day_code: str, clock: str) -> datetime:
    """Combine a BMS dateCode and a rendered showtime into an aware IST datetime.

    Late-night shows (a "12:15 AM" listed under the 20th) belong to the
    *following* calendar day in wall-clock terms, but BMS files them under the
    show date the audience thinks of, so we keep the given date as-is.
    """
    return datetime.combine(parse_date_code(day_code), parse_clock(clock), tzinfo=IST)


def date_range(start: date, days: int) -> list[date]:
    return [start + timedelta(days=i) for i in range(max(days, 0))]


def in_window(moment: time, start: time, end: time) -> bool:
    """Inclusive window test that also handles windows wrapping midnight."""
    if start <= end:
        return start <= moment <= end
    return moment >= start or moment <= end


def parse_hhmm(value: str) -> time:
    hh, _, mm = value.partition(":")
    return time(hour=int(hh), minute=int(mm or 0))
