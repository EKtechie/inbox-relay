"""Pure-Python tool logic (no MCP imports, easy to unit test)."""
import json

from .calendars import get_backend
from .calendars.base import default_end, parse_dt
from .calendars.ics_backend import IcsBackend
from .config import settings


def create_task(title: str, due: str | None = None, notes: str | None = None) -> str:
    line = f"- [ ] {title}" + (f" (due {due})" if due else "")
    with open(settings.data_dir / "tasks.md", "a", encoding="utf-8") as f:
        f.write(line + "\n")
        if notes:
            f.write(f"  - {notes}\n")
    return json.dumps({"ok": True})


def add_calendar_event(
    title: str,
    start: str,
    end: str | None = None,
    location: str | None = None,
    notes: str | None = None,
    recurrence: str | None = None,
    calendar_backend: str | None = None,
    calendar_id: str | None = None,
) -> str:
    s = parse_dt(start)
    e = parse_dt(end) if end else default_end(s)
    backend = get_backend(calendar_backend, calendar_id)
    err = None
    if backend.name != "ics":
        try:
            backend.add_event(title, s, e, location, notes, recurrence)
            out = {"ok": True, "backend": backend.name}
            if settings.send_ics_copy:
                out["path"] = IcsBackend().add_event(title, s, e, location, notes, recurrence)
                out["ics_copy"] = True
            return json.dumps(out)
        except Exception as ex:  # never lose an approved event
            err = f"{type(ex).__name__}: {ex}"
    path = IcsBackend().add_event(title, s, e, location, notes, recurrence)
    out = {"ok": True, "backend": "ics", "path": path}
    if err:
        out["fallback_error"] = err
    return json.dumps(out)


def list_busy(start: str, end: str) -> str:
    try:
        busy = get_backend().busy(parse_dt(start), parse_dt(end))
    except Exception as ex:
        return json.dumps({"supported": False, "busy": [], "error": f"{type(ex).__name__}: {ex}"})
    if busy is None:
        return json.dumps({"supported": False, "busy": []})
    return json.dumps({"supported": True, "busy": [b.to_dict() for b in busy]})
