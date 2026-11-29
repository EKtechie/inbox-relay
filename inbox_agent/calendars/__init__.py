from ..config import settings
from .base import CalendarBackend


def get_backend(name: str | None = None, calendar_id: str | None = None) -> CalendarBackend:
    name = (name or settings.calendar_backend).strip().lower()
    if name == "caldav":
        from .caldav_backend import CalDavBackend
        return CalDavBackend(calendar_id)
    if name == "google":
        from .google_backend import GoogleBackend
        return GoogleBackend(calendar_id)
    if name == "microsoft":
        from .microsoft_backend import MicrosoftBackend
        return MicrosoftBackend()
    from .ics_backend import IcsBackend
    return IcsBackend()
