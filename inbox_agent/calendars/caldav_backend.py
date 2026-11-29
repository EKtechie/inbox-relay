"""CalDAV: iCloud, Fastmail, Nextcloud, Synology, Radicale (local server), ...

Requires:  pip install -e ".[caldav]"
"""
from datetime import datetime, timedelta

from ..config import settings
from .base import Busy, as_aware, build_ics


class CalDavBackend:
    name = "caldav"

    def __init__(self, calendar_name: str | None = None):
        self.calendar_name = calendar_name

    def _calendar(self):
        import caldav  # imported lazily so ics-only installs don't need it

        client = caldav.DAVClient(
            url=settings.caldav_url,
            username=settings.caldav_user,
            password=settings.caldav_password,
        )
        principal = client.principal()
        cals = principal.calendars()
        name = self.calendar_name or settings.caldav_calendar
        wanted = name.strip().lower()
        if wanted:
            for c in cals:
                if (c.name or "").strip().lower() == wanted:
                    return c
            return principal.make_calendar(name=name)
        return cals[0] if cals else principal.make_calendar(name="Inbox Relay")

    def add_event(self, title, start: datetime, end: datetime, location=None, notes=None, recurrence=None):
        self._calendar().save_event(build_ics(title, start, end, location, notes, recurrence))
        return None

    def busy(self, start: datetime, end: datetime) -> list[Busy] | None:
        cal = self._calendar()
        try:
            events = cal.search(start=start, end=end, event=True, expand=True)
        except (AttributeError, TypeError):  # older caldav versions
            events = cal.date_search(start=start, end=end, expand=True)
        out: list[Busy] = []
        for ev in events:
            comp = ev.icalendar_component
            if str(comp.get("transp", "")).upper() == "TRANSPARENT":
                continue
            ds = comp.get("dtstart")
            if ds is None:
                continue
            s = as_aware(ds.dt)
            de = comp.get("dtend")
            e = as_aware(de.dt) if de is not None else s + timedelta(hours=1)
            if s < end and e > start:
                out.append(Busy(s, e, str(comp.get("summary", "busy"))))
        return sorted(out, key=lambda b: b.start)
