"""Side effects. Only ever called AFTER a human approved the action
(list_busy is read-only and used while drafting)."""
import asyncio
import json
import logging
import os
import smtplib
import sys
from email.message import EmailMessage

from langchain_mcp_adapters.client import MultiServerMCPClient

from .config import settings

log = logging.getLogger(__name__)
TOOLS: dict = {}  # filled at startup by load_tools()

# The MCP stdio subprocess does not inherit the full environment, so pass what it needs.
_ENV_PREFIXES = ("CALENDAR_", "CALDAV_", "GOOGLE_CAL_", "TIMEZONE", "DATA_DIR")


def _subprocess_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k.startswith(_ENV_PREFIXES)}
    env["DATA_DIR"] = str(settings.data_dir)
    env["TIMEZONE"] = settings.timezone
    return env


async def load_tools() -> dict:
    client = MultiServerMCPClient(
        {
            "inbox": {
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-m", "inbox_agent.mcp_server"],
                "env": _subprocess_env(),
            }
        }
    )
    return {t.name: t for t in await client.get_tools()}


def _text(res) -> str:
    """MCP adapters return str or a list of content blocks depending on version."""
    if isinstance(res, str):
        return res
    if isinstance(res, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in res)
    return str(res)


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


async def list_busy(start_iso: str, end_iso: str) -> list[dict] | None:
    """Busy slots, or None if the backend can't tell (ics) or the call failed."""
    tool = TOOLS.get("list_busy")
    if tool is None:
        return None
    try:
        data = json.loads(_text(await tool.ainvoke({"start": start_iso, "end": end_iso})))
    except Exception:
        log.exception("list_busy failed")
        return None
    if data.get("error"):
        log.warning("list_busy backend error: %s", data["error"])
    return data["busy"] if data.get("supported") else None


def _send_smtp(p: dict) -> None:
    msg = EmailMessage()
    msg["From"] = settings.imap_user
    msg["To"] = p["to"]
    msg["Subject"] = p["subject"]
    if p.get("in_reply_to"):
        msg["In-Reply-To"] = p["in_reply_to"]
        msg["References"] = p["in_reply_to"]
    msg.set_content(p["body"])
    with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port) as s:
        s.login(settings.imap_user, settings.imap_password)
        s.send_message(msg)


async def run(action: dict, override_text: str | None = None) -> dict:
    kind, p = action["kind"], dict(action["payload"])
    if kind == "reply":
        if override_text:
            p["body"] = override_text
        if settings.dry_run:
            return {"text": f"🧪 DRY_RUN: reply to {p['to']} was NOT sent.\n\n{p['body']}"}
        await asyncio.to_thread(_send_smtp, p)
        return {"text": f"📤 Reply sent to {p['to']}"}
    if kind == "task":
        await TOOLS["create_task"].ainvoke(_clean(p))
        return {"text": f"✅ Task saved: {p['title']}"}
    if kind == "event":
        data = json.loads(_text(await TOOLS["add_calendar_event"].ainvoke(_clean(p))))
        path = data.get("path")
        if data.get("fallback_error"):
            txt = (
                f"⚠️ Calendar backend failed ({data['fallback_error'][:200]}).\n"
                f"Saved as .ics instead - open the file to import: {p['title']}"
            )
        elif data.get("backend") == "ics":
            txt = f"📅 Saved .ics (open to import): {p['title']}"
        else:
            txt = f"📅 Added to {data.get('backend')} calendar: {p['title']}"
            if data.get("ics_copy"):
                txt += "\n📎 Backup .ics file attached. Do not import it unless needed, or it will duplicate the event."
        return {"text": txt, "file": path}
    raise ValueError(f"unknown action kind {kind}")
