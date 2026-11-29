"""Shared types/helpers for calendar backends.

A backend implements:
    name: str
    add_event(title, start, end, location, notes) -> str | None   (may return a file path)
    busy(start, end) -> list[Busy] | None                         (None = not supported)
"""
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo

from ..config import settings


def local_tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def parse_dt(s: str) -> datetime:
    """ISO 8601 string -> aware datetime (naive input is assumed to be in TIMEZONE)."""
    dt = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz())
    return dt


def as_aware(x) -> datetime:
    """Accept datetime or date (all-day) and return an aware datetime."""
    if isinstance(x, datetime):
        return x if x.tzinfo else x.replace(tzinfo=local_tz())
    if isinstance(x, date):
        return datetime.combine(x, time.min, tzinfo=local_tz())
    raise TypeError(f"unsupported date value: {x!r}")


@dataclass
class Busy:
    start: datetime
    end: datetime
    title: str = "busy"

    def to_dict(self) -> dict:
        tz = local_tz()
        return {
            "start": self.start.astimezone(tz).isoformat(timespec="minutes"),
            "end": self.end.astimezone(tz).isoformat(timespec="minutes"),
            "title": self.title,
        }


class CalendarBackend(Protocol):
    name: str

    def add_event(
        self, title: str, start: datetime, end: datetime,
        location: str | None, notes: str | None,
    ) -> str | None: ...

    def busy(self, start: datetime, end: datetime) -> list[Busy] | None: ...


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def build_ics(title, start: datetime, end: datetime, location=None, notes=None, recurrence=None) -> str:
    fmt = "%Y%m%dT%H%M%SZ"
    utc = timezone.utc
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//inbox-agent//EN",
        "BEGIN:VEVENT",
        f"UID:{uuid.uuid4().hex}@inbox-agent",
        f"DTSTAMP:{datetime.now(utc).strftime(fmt)}",
        f"DTSTART:{start.astimezone(utc).strftime(fmt)}",
        f"DTEND:{end.astimezone(utc).strftime(fmt)}",
        f"SUMMARY:{_esc(title)}",
    ]
    if location:
        lines.append(f"LOCATION:{_esc(location)}")
    if notes:
        lines.append(f"DESCRIPTION:{_esc(notes)}")
    if recurrence:
        lines.append(f"RRULE:{recurrence}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


def default_end(start: datetime) -> datetime:
    return start + timedelta(hours=1)
