"""Outlook / Microsoft 365 via Microsoft Graph - NOT IMPLEMENTED YET.

Until it exists, selecting CALENDAR_BACKEND=microsoft simply falls back to .ics files
(tools_impl catches the error). To implement: Azure app registration, MSAL device-code
login, POST /me/events and GET /me/calendarView. Same two methods as the other backends.
"""
from datetime import datetime

from .base import Busy


class MicrosoftBackend:
    name = "microsoft"

    def add_event(self, title, start: datetime, end: datetime, location=None, notes=None):
        raise NotImplementedError("Microsoft Graph backend not implemented yet")

    def busy(self, start: datetime, end: datetime) -> list[Busy] | None:
        return None
