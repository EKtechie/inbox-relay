import re
from datetime import date, timedelta

from imap_tools import AND, MailBox

from .config import settings
from .models import EmailMsg

_TAG = re.compile(r"<[^>]+>")
_ATTACHMENT_WORDS = {
    "invoice": ("invoice", "bill", "receipt", "statement"),
    "resume": ("resume", "curriculum vitae", "cv"),
    "meeting document": ("agenda", "minutes", "meeting", "invite", "proposal"),
}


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


def attachment_signals(names: list[str]) -> list[str]:
    """Label likely document types from filenames without opening attachments.

    Filenames are untrusted mail data. These labels are only review hints, never an
    instruction to act and never a claim about the document's actual contents.
    """
    labels: list[str] = []
    for name in names:
        normalized = re.sub(r"[_-]+", " ", name.lower())
        is_pdf = normalized.endswith(".pdf")
        kind = next(
            (label for label, words in _ATTACHMENT_WORDS.items() if any(word in normalized for word in words)),
            None,
        )
        if kind:
            label = f"Likely {kind}" + (" (PDF)" if is_pdf else "")
            if label not in labels:
                labels.append(label)
        if is_pdf and any(word in normalized for word in ("action required", "action-needed", "sign", "approval", "due")):
            label = "Action-required PDF"
            if label not in labels:
                labels.append(label)
    return labels


def fetch_attachments(uid: str) -> list[tuple[str, bytes]]:
    """Fetch an email's attachment bytes on demand without saving them to disk."""
    with MailBox(settings.imap_host).login(
        settings.imap_user, settings.imap_password, initial_folder="INBOX"
    ) as mb:
        messages = list(mb.fetch(uid_list=[str(uid)], mark_seen=False, bulk=True))
        if not messages:
            raise LookupError("The source email is no longer available in the inbox.")
        items: list[tuple[str, bytes]] = []
        for index, attachment in enumerate(getattr(messages[0], "attachments", None) or (), start=1):
            payload = getattr(attachment, "payload", b"")
            if not isinstance(payload, bytes):
                continue
            name = str(getattr(attachment, "filename", "") or f"attachment-{index}")
            # Telegram receives this as a filename, not a filesystem path.
            name = re.sub(r"[\\/:\x00-\x1f]", "_", name)[:200] or f"attachment-{index}"
            items.append((name, payload))
    return items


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
            names = _attachment_names(m)
            out.append(
                EmailMsg(
                    uid=str(m.uid),
                    message_id=(m.headers.get("message-id") or ("",))[0],
                    sender=f"{name} <{m.from_}>" if name else m.from_,
                    sender_addr=addr.group(0) if addr else m.from_,
                    subject=m.subject or "",
                    date=m.date.isoformat() if m.date else "",
                    recipient=str(getattr(m, "to", "") or ""),
                    attachments=names,
                    attachment_signals=attachment_signals(names),
                    body=_body(m),
                    bulk=_is_bulk(m),
                )
            )
    return out
