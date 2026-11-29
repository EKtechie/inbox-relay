import re
from datetime import date, timedelta

from imap_tools import AND, MailBox

from .config import settings
from .models import EmailMsg

_TAG = re.compile(r"<[^>]+>")


def _body(m) -> str:
    text = m.text or ""
    if not text.strip() and m.html:
        text = re.sub(r"\s+", " ", _TAG.sub(" ", m.html))
    return text.strip()


def _is_bulk(m) -> bool:
    h = m.headers  # dict: lowercase header -> tuple of values
    if "list-unsubscribe" in h or "list-id" in h:
        return True
    auto = " ".join(h.get("auto-submitted", ())).lower()
    prec = " ".join(h.get("precedence", ())).lower()
    return (auto not in ("", "no")) or prec in {"bulk", "list", "junk"}


def _attachment_names(m) -> list[str]:
    """Extract filenames without retaining attachment contents in dashboard state."""
    return [
        str(getattr(attachment, "filename", ""))
        for attachment in (getattr(m, "attachments", None) or ())
        if getattr(attachment, "filename", "")
    ]


def fetch_unseen(limit: int = 50) -> list[EmailMsg]:
    """Newest unseen mail from the last LOOKBACK_DAYS. Does NOT mark anything as read."""
    since = date.today() - timedelta(days=settings.lookback_days)
    out: list[EmailMsg] = []
    with MailBox(settings.imap_host).login(
        settings.imap_user, settings.imap_password, initial_folder="INBOX"
    ) as mb:
        crit = AND(seen=False, date_gte=since)
        for m in mb.fetch(crit, limit=limit, reverse=True, mark_seen=False, bulk=True):
            reply_to = (m.headers.get("reply-to") or (m.from_,))[0]
            addr = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", reply_to or m.from_)
            name = m.from_values.name if m.from_values else ""
            out.append(
                EmailMsg(
                    uid=str(m.uid),
                    message_id=(m.headers.get("message-id") or ("",))[0],
                    sender=f"{name} <{m.from_}>" if name else m.from_,
                    sender_addr=addr.group(0) if addr else m.from_,
                    subject=m.subject or "",
                    date=m.date.isoformat() if m.date else "",
                    recipient=str(getattr(m, "to", "") or ""),
                    attachments=_attachment_names(m),
                    body=_body(m),
                    bulk=_is_bulk(m),
                )
            )
    return out
