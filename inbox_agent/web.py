import asyncio
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Path as ApiPath, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from pydantic import BaseModel

from . import actions, store
from .config import settings
from .calendars.base import default_end, parse_dt
from .graph import build_graph
from .imap_client import fetch_unseen

log = logging.getLogger(__name__)
_THREAD_ID = re.compile(r"^[0-9a-f]{12}$")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_TRUSTED_HOSTS = _LOCAL_HOSTS | {
    value.strip().lower() for value in os.getenv("WEB_TRUSTED_HOSTS", "").split(",") if value.strip()
}
_TRUSTED_ORIGINS = {"http://localhost:3000", "http://127.0.0.1:3000", "http://[::1]:3000"} | {
    value.strip().rstrip("/").lower()
    for value in os.getenv("WEB_TRUSTED_ORIGINS", "").split(",")
    if value.strip()
}
_UI = Path(__file__).parent / "static" / "index.html"


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "skip"]
    text: str | None = None
    edit: dict[str, str | None] | None = None
    calendar_target: str | None = None


class SnoozeApproval(BaseModel):
    hours: Literal[4, 24, 72] = 4


class ReplyTemplate(BaseModel):
    name: str
    body: str
    tone: Literal["concise", "formal", "friendly"] = "friendly"


class ReplyTone(BaseModel):
    tone: Literal["concise", "formal", "friendly"]


_EDITABLE_FIELDS = {
    "task": {"title", "due", "notes"},
    "event": {"title", "start", "end", "location", "notes"},
}


def _calendar_choices() -> list[dict[str, str | None]]:
    """Return the explicitly configured, safe event destinations for the approval UI."""
    choices = [{"key": "default", "label": "Default calendar", "backend": settings.calendar_backend, "id": None}]
    for index, raw in enumerate(settings.calendar_choices.split(","), start=1):
        parts = [part.strip() for part in raw.split(":", 2)]
        if len(parts) < 2 or not parts[0] or parts[1].lower() not in {"google", "caldav", "ics"}:
            continue
        choices.append(
            {
                "key": f"choice-{index}",
                "label": parts[0],
                "backend": parts[1].lower(),
                "id": parts[2] if len(parts) == 3 and parts[2] else None,
            }
        )
    return choices


def _calendar_choice(key: str) -> dict[str, str | None]:
    for choice in _calendar_choices():
        if choice["key"] == key:
            return choice
    raise HTTPException(status_code=422, detail="Invalid calendar destination.")


def _validate_edit(kind: str, edit: dict[str, str | None]) -> dict[str, str | None]:
    allowed = _EDITABLE_FIELDS.get(kind)
    if allowed is None:
        raise HTTPException(status_code=422, detail="This suggestion cannot be edited.")
    if set(edit) - allowed:
        raise HTTPException(status_code=422, detail="Invalid editable field.")
    cleaned = {key: (value.strip() if value is not None else None) for key, value in edit.items()}
    if not cleaned.get("title"):
        raise HTTPException(status_code=422, detail="Title cannot be empty.")
    if kind == "task" and cleaned.get("due"):
        try:
            date.fromisoformat(cleaned["due"])
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Due date must be YYYY-MM-DD.") from exc
    if kind == "event":
        if not cleaned.get("start"):
            raise HTTPException(status_code=422, detail="Event start time is required.")
        try:
            start = parse_dt(cleaned["start"])
            end = parse_dt(cleaned["end"]) if cleaned.get("end") else default_end(start)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Event dates must use ISO 8601 format.") from exc
        if end <= start:
            raise HTTPException(status_code=422, detail="Event end must be after its start.")
        recurrence = cleaned.get("recurrence")
        if recurrence and not re.fullmatch(r"FREQ=(DAILY|WEEKLY|MONTHLY|YEARLY)(;[A-Z]+=[A-Z0-9,+=-]+)*", recurrence):
            raise HTTPException(status_code=422, detail="Recurrence must be a valid simple RRULE.")
    return cleaned


def _cfg(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


async def _pending(app: FastAPI, thread_id: str) -> dict | None:
    state = await app.state.graph.aget_state(_cfg(thread_id))
    for task in state.tasks:
        for interrupt in task.interrupts:
            item = dict(interrupt.value)
            if item.get("kind") == "event":
                item["calendar_choices"] = [
                    {"key": c["key"], "label": c["label"]} for c in _calendar_choices()
                ]
            return item
    return None


async def _all_pending(app: FastAPI) -> list[dict]:
    pending = []
    for thread_id in list(app.state.pending_threads):
        item = await _pending(app, thread_id)
        if item:
            item = dict(item)
            item["thread_id"] = thread_id
            pending.append(item)
        else:
            app.state.pending_threads.discard(thread_id)
    return pending


async def _discover_pending(app: FastAPI) -> None:
    thread_ids = set()
    async for checkpoint in app.state.saver.alist(None):
        thread_id = checkpoint.config.get("configurable", {}).get("thread_id")
        if thread_id:
            thread_ids.add(thread_id)
    for thread_id in thread_ids:
        if await _pending(app, thread_id):
            app.state.pending_threads.add(thread_id)
    log.info("restored %d pending approvals", len(app.state.pending_threads))


def _record_activity(app: FastAPI, text: str, file_path: str | None = None, **metadata) -> None:
    entry = store.record_activity(
        text, datetime.now(timezone.utc).isoformat(), Path(file_path).name if file_path else None,
        **metadata,
    )
    app.state.activity.insert(0, entry)
    del app.state.activity[50:]


async def _drive(app: FastAPI, payload: dict, thread_id: str) -> None:
    result = await app.state.graph.ainvoke(payload, _cfg(thread_id))
    if await _pending(app, thread_id):
        app.state.pending_threads.add(thread_id)
    else:
        app.state.pending_threads.discard(thread_id)
    for item in (result or {}).get("results", []):
        _record_activity(
            app, item["text"], item.get("file"), action_kind=item.get("kind"),
            subject=item.get("subject"), sender=item.get("sender"), status=item.get("status", "completed"),
        )


async def _poll_inbox(app: FastAPI) -> dict:
    try:
        messages = await asyncio.to_thread(fetch_unseen)
    except Exception as exc:
        app.state.last_error = type(exc).__name__
        log.exception("IMAP fetch failed")
        raise

    (settings.data_dir / "heartbeat").touch()
    app.state.last_poll = datetime.now(timezone.utc).isoformat()
    app.state.last_error = None
    fresh = []
    for message in messages:
        if len(fresh) >= settings.max_per_poll:
            break
        if store.claim_for_processing(message.uid):
            fresh.append(message)
    processed = 0
    for message in fresh:
        if message.bulk:
            store.record_triage("bulk", datetime.now(timezone.utc).isoformat())
            store.mark_processed(message.uid)
            continue
        if store.sender_rule(message.sender_addr)["skip"]:
            log.info("skipping uid=%s due to sender rule", message.uid)
            store.record_triage("sender_rule", datetime.now(timezone.utc).isoformat())
            store.mark_processed(message.uid)
            continue
        processed += 1
        thread_id = uuid.uuid4().hex[:12]
        try:
            async with app.state.graph_lock:
                await _drive(app, {"email": message.model_dump()}, thread_id)
            store.mark_processed(message.uid)
        except Exception as exc:
            delay = store.mark_failed(message.uid, exc)
            log.exception("Agent failed while processing email uid=%s", message.uid)
            _record_activity(
                app, f"Could not process an email; it will retry in {delay // 60} minute(s)."
            )
        await asyncio.sleep(5)
    return {"fetched": len(messages), "processed": processed}


async def _poll_loop(app: FastAPI) -> None:
    while True:
        try:
            async with app.state.poll_lock:
                await _poll_inbox(app)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Scheduled inbox poll failed")
        await asyncio.sleep(settings.poll_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cm = AsyncSqliteSaver.from_conn_string(str(settings.data_dir / "checkpoints.db"))
    saver = await cm.__aenter__()
    app.state.saver_cm = cm
    app.state.saver = saver
    actions.TOOLS.update(await actions.load_tools())
    app.state.graph = build_graph(saver)
    app.state.poll_lock = asyncio.Lock()
    app.state.graph_lock = asyncio.Lock()
    app.state.pending_threads = set()
    app.state.activity = store.recent_activity()
    app.state.last_poll = None
    app.state.last_error = None
    await _discover_pending(app)
    app.state.poll_task = asyncio.create_task(_poll_loop(app))
    log.info("web dashboard ready; tools=%s dry_run=%s", list(actions.TOOLS), settings.dry_run)
    try:
        yield
    finally:
        app.state.poll_task.cancel()
        try:
            await app.state.poll_task
        except asyncio.CancelledError:
            pass
        await cm.__aexit__(None, None, None)


app = FastAPI(title="Inbox Relay", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.middleware("http")
async def local_only(request: Request, call_next):
    hostname = (request.url.hostname or "").lower()
    if hostname not in _TRUSTED_HOSTS:
        return JSONResponse({"detail": "Dashboard is available on localhost only."}, status_code=403)

    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin:
            parsed = urlsplit(origin)
            # In production, Caddy authenticates the public dashboard and only the
            # Next service can reach this container. The configured HTTPS origin is
            # still checked here so a different website cannot issue approval POSTs.
            is_trusted_origin = origin.rstrip("/").lower() in _TRUSTED_ORIGINS
            if not is_trusted_origin and parsed.netloc.lower() != request.headers.get("host", "").lower():
                return JSONResponse({"detail": "Cross-origin requests are not allowed."}, status_code=403)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    return HTMLResponse(_UI.read_text(encoding="utf-8"))


@app.get("/api/dashboard")
async def dashboard_data(request: Request):
    async with request.app.state.graph_lock:
        pending = await _all_pending(request.app)
        snoozes = store.active_snoozes()
        visible_pending = [
            item for item in pending if (item["thread_id"], item["index"]) not in snoozes
        ]
        return {
            "pending": visible_pending,
            "snoozed_count": len(pending) - len(visible_pending),
            "activity": request.app.state.activity,
            "status": {
                "dry_run": settings.dry_run,
                "calendar_backend": settings.calendar_backend,
                "poll_seconds": settings.poll_seconds,
                "last_poll": request.app.state.last_poll,
                "last_error": request.app.state.last_error,
            },
        }


@app.get("/api/activity")
async def activity_search(
    q: str = "", kind: Literal["", "reply", "task", "event"] = "",
    status: Literal["", "completed", "skipped", "failed"] = "", sender: str = "",
    date_from: str = "", date_to: str = "",
):
    if date_to:
        try:
            date_to = (date.fromisoformat(date_to) + timedelta(days=1)).isoformat()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="End date must use YYYY-MM-DD.") from exc
    return {"activity": store.search_activity(q, kind, status, sender, date_from, date_to)}


@app.get("/api/reply-templates")
async def reply_templates():
    return {"templates": store.list_reply_templates(), "tone": store.get_preference("reply_tone", "friendly")}


@app.put("/api/reply-templates")
async def save_reply_template(body: ReplyTemplate):
    name, text = body.name.strip(), body.body.strip()
    if not name or len(name) > 80 or not text or len(text) > 4000:
        raise HTTPException(status_code=422, detail="Template name and body are required (80 / 4,000 character limits).")
    return store.save_reply_template(name, text, body.tone, datetime.now(timezone.utc).isoformat())


@app.delete("/api/reply-templates/{template_id}")
async def delete_reply_template(template_id: int = ApiPath(ge=1)):
    store.delete_reply_template(template_id)
    return {"ok": True}


@app.put("/api/reply-tone")
async def set_reply_tone(body: ReplyTone):
    store.set_preference("reply_tone", body.tone)
    return {"ok": True, "tone": body.tone}


@app.post("/api/check")
async def check_inbox(request: Request):
    async with request.app.state.poll_lock:
        try:
            result = await _poll_inbox(request.app)
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="Inbox check failed. See the server logs."
            ) from exc
        async with request.app.state.graph_lock:
            result["pending_count"] = len(await _all_pending(request.app))
        return result


@app.post("/api/approvals/{thread_id}/{index}")
async def decide(
    request: Request,
    thread_id: str = ApiPath(pattern=r"^[0-9a-f]{12}$"),
    index: int = ApiPath(ge=0, le=5),
    body: ApprovalDecision = ...,
):
    if not _THREAD_ID.fullmatch(thread_id):
        raise HTTPException(status_code=404, detail="Approval not found.")
    if body.text is not None and not body.text.strip():
        raise HTTPException(status_code=422, detail="Edited reply cannot be empty.")

    async with request.app.state.graph_lock:
        pending = await _pending(request.app, thread_id)
        if not pending or pending["index"] != index:
            raise HTTPException(status_code=409, detail="This approval was already handled.")
        store.clear_snooze(thread_id, index)
        if body.text is not None and pending["kind"] != "reply":
            raise HTTPException(status_code=422, detail="Only reply drafts can be edited.")
        if body.edit is not None and body.decision != "approve":
            raise HTTPException(status_code=422, detail="Edits can only be submitted with approval.")
        resume = {"decision": body.decision}
        if body.text is not None:
            resume["text"] = body.text
        if body.edit is not None:
            resume["edit"] = _validate_edit(pending["kind"], body.edit)
        if body.calendar_target is not None:
            if pending["kind"] != "event" or body.decision != "approve":
                raise HTTPException(status_code=422, detail="Calendar selection is only available for approved events.")
            choice = _calendar_choice(body.calendar_target)
            resume.setdefault("edit", {})["calendar_backend"] = choice["backend"]
            resume["edit"]["calendar_id"] = choice["id"]
        try:
            await _drive(request.app, Command(resume=resume), thread_id)
        except Exception as exc:
            log.exception("Could not resume approval for thread %s", thread_id)
            raise HTTPException(
                status_code=500, detail="Could not complete the approval. See server logs."
            ) from exc
        next_pending = await _pending(request.app, thread_id)
        return {"ok": True, "next_pending": next_pending is not None}


@app.post("/api/approvals/{thread_id}/{index}/snooze")
async def snooze(
    request: Request,
    body: SnoozeApproval,
    thread_id: str = ApiPath(pattern=r"^[0-9a-f]{12}$"),
    index: int = ApiPath(ge=0, le=5),
):
    if not _THREAD_ID.fullmatch(thread_id):
        raise HTTPException(status_code=404, detail="Approval not found.")
    async with request.app.state.graph_lock:
        pending = await _pending(request.app, thread_id)
        if not pending or pending["index"] != index:
            raise HTTPException(status_code=409, detail="This approval was already handled.")
        until = datetime.now(timezone.utc) + timedelta(hours=body.hours)
        store.snooze_approval(thread_id, index, until.timestamp())
    return {"ok": True, "until": until.isoformat()}


@app.get("/api/calendar/{filename}")
async def download_calendar_file(
    filename: str = ApiPath(pattern=r"^[A-Za-z0-9._-]+\.ics$")
):
    folder = (settings.data_dir / "calendar").resolve()
    path = (folder / filename).resolve()
    if path.parent != folder or not path.is_file():
        raise HTTPException(status_code=404, detail="Calendar file not found.")
    return FileResponse(path, media_type="text/calendar", filename=filename)
