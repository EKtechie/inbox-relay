from ..config import settings
from .base import CalendarBackend


def get_backend() -> CalendarBackend:
    name = settings.calendar_backend.strip().lower()
    if name == "caldav":
        from .caldav_backend import CalDavBackend
        return CalDavBackend()
    if name == "google":
        from .google_backend import GoogleBackend
        return GoogleBackend()
    if name == "microsoft":
        from .microsoft_backend import MicrosoftBackend
        return MicrosoftBackend()
    from .ics_backend import IcsBackend
    return IcsBackend()
