"""Google Calendar (free API). Needs a one-time OAuth login: python -m inbox_agent.google_auth

Requires:  pip install -e ".[google]"
Scope used: calendar.events (create events + read events for conflict checks).
"""
from datetime import date, datetime

from ..config import settings
from .base import Busy, as_aware, local_tz

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


def _gdt(s: str) -> datetime:
    """Google gives dateTime for timed events and date for all-day events."""
    return as_aware(datetime.fromisoformat(s)) if "T" in s else as_aware(date.fromisoformat(s))


class GoogleBackend:
    name = "google"

    def __init__(self, calendar_id: str | None = None):
        self.calendar_id = calendar_id or settings.google_cal_id

    def _service(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        token = settings.google_cal_token
        if not token.exists():
            raise RuntimeError(
                f"{token} missing - run `python -m inbox_agent.google_auth` once and "
                "copy the token file to the server if you host remotely."
            )
        creds = Credentials.from_authorized_user_file(str(token), SCOPES)
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
            token.write_text(creds.to_json())
        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    def add_event(self, title, start: datetime, end: datetime, location=None, notes=None, recurrence=None):
        tz = settings.timezone
        body = {
            "summary": title,
            "start": {"dateTime": start.isoformat(), "timeZone": tz},
            "end": {"dateTime": end.isoformat(), "timeZone": tz},
        }
        if location:
            body["location"] = location
        if notes:
            body["description"] = notes
        if recurrence:
            body["recurrence"] = [f"RRULE:{recurrence}"]
        self._service().events().insert(calendarId=self.calendar_id, body=body).execute()
        return None

    def busy(self, start: datetime, end: datetime) -> list[Busy] | None:
        resp = (
            self._service()
            .events()
            .list(
                calendarId=self.calendar_id,
                timeMin=start.astimezone(local_tz()).isoformat(),
                timeMax=end.astimezone(local_tz()).isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=50,
            )
            .execute()
        )
        out: list[Busy] = []
        for it in resp.get("items", []):
            if it.get("status") == "cancelled" or it.get("transparency") == "transparent":
                continue
            s = it["start"].get("dateTime") or it["start"].get("date")
            e = it["end"].get("dateTime") or it["end"].get("date")
            out.append(Busy(_gdt(s), _gdt(e), it.get("summary", "busy")))
        return out
