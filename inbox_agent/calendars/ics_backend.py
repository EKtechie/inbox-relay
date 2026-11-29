"""Always-available backend (and the fallback): write an .ics file you can import anywhere."""
from datetime import datetime

from ..config import settings
from .base import Busy, build_ics


class IcsBackend:
    name = "ics"

    def add_event(self, title, start: datetime, end: datetime, location=None, notes=None, recurrence=None):
        folder = settings.data_dir / "calendar"
        folder.mkdir(exist_ok=True)
        ics = build_ics(title, start, end, location, notes, recurrence)
        uid = ics.split("UID:")[1][:6]
        path = folder / f"{start.strftime('%Y%m%d-%H%M')}-{uid}.ics"
        path.write_text(ics, encoding="utf-8")
        return str(path)

    def busy(self, start: datetime, end: datetime) -> list[Busy] | None:
        return None  # cannot check conflicts
