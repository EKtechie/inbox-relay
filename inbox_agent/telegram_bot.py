import asyncio
from io import BytesIO
import logging
import uuid
from datetime import datetime, time as clock_time, timedelta, timezone
from email.utils import parseaddr
from zoneinfo import ZoneInfo

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from . import actions, store
from .config import settings
from .graph import build_graph
from .imap_client import fetch_attachments, fetch_unseen

log = logging.getLogger(__name__)
ICON = {"reply": "✉️", "task": "☑️", "event": "📅"}


def _cfg(tid: str) -> dict:
    return {"configurable": {"thread_id": tid}}


def _sender_arg(ctx: ContextTypes.DEFAULT_TYPE) -> str | None:
    """Parse one exact email address from a sender-rule command."""
    raw = " ".join(ctx.args).strip()
    address = parseaddr(raw)[1].lower()
    return address if address and "@" in address and " " not in address else None


async def pending(app: Application, tid: str):
    """Payload of the interrupt the graph is currently waiting on, or None."""
    st = await app.bot_data["graph"].aget_state(_cfg(tid))
    for task in st.tasks:
        for itr in task.interrupts:
            return itr.value
    return None


async def thread_email(app: Application, tid: str) -> dict | None:
    """Return the original email state for an approved graph thread."""
    state = await app.bot_data["graph"].aget_state(_cfg(tid))
    email = state.values.get("email")
    return email if isinstance(email, dict) else None


async def _legacy_send_approval(app: Application, tid: str, p: dict) -> None:
    urg = {"high": "🔴", "medium": "🟡", "low": "🟢"}[p["urgency"]]
    text = (
        f"{urg} {p['subject']}\nFrom: {p['sender']}\n{p['summary']}\n\n"
        f"{ICON[p['kind']]} Action {p['index'] + 1}/{p['total']} - {p['kind'].upper()}\n"
        f"{'-' * 24}\n{p['preview'][:3000]}"
    )
    row = [
        InlineKeyboardButton("✅ Approve", callback_data=f"approve|{tid}|{p['index']}"),
        InlineKeyboardButton("⏭ Skip", callback_data=f"skip|{tid}|{p['index']}"),
    ]
    if p["kind"] == "reply":
        row.insert(1, InlineKeyboardButton("✏️ Edit", callback_data=f"edit|{tid}|{p['index']}"))
    msg = await app.bot.send_message(
        settings.telegram_chat_id, text, reply_markup=InlineKeyboardMarkup([row])
    )
    store.map_message(msg.message_id, tid, p["index"])


def _approval_text(p: dict) -> str:
    priority = (p.get("urgency") or "normal").upper()
    kind = (p.get("kind") or "action").upper()
    lines = [
        f"{priority} · {kind}",
        p.get("subject") or p.get("title") or "Inbox action",
        f"From: {p.get('sender') or 'Unknown sender'}",
    ]
    if p.get("proposed_to"):
        lines.append(f"Reply to: {p['proposed_to']}")
    if p.get("received_at"):
        lines.append(f"Received: {p['received_at']}")
    if p.get("attachments"):
        lines.append(f"Attachments: {', '.join(p['attachments'])}")
    if p.get("attachment_signals"):
        lines.append(f"Attachment hints: {', '.join(p['attachment_signals'])}")
    lines.extend([
        "",
        f"Why: {p.get('summary') or 'No summary available.'}",
        "",
        "Suggested action",
        (p.get("preview") or "").strip()[:1400],
    ])
    return "\n".join(lines)[:3800]


async def send_approval(app: Application, tid: str, p: dict) -> None:
    """Send a compact, decision-focused approval card."""
    main_row = [InlineKeyboardButton("Approve", callback_data=f"approve|{tid}|{p['index']}")]
    if p["kind"] == "reply":
        main_row.append(InlineKeyboardButton("Edit", callback_data=f"edit|{tid}|{p['index']}"))
    main_row.append(InlineKeyboardButton("Skip", callback_data=f"skip|{tid}|{p['index']}"))
    controls = [
        main_row,
        [
            InlineKeyboardButton("View original", callback_data=f"details|{tid}|{p['index']}"),
            InlineKeyboardButton("Snooze 4h", callback_data=f"snooze|{tid}|{p['index']}|4"),
        ],
        [
            InlineKeyboardButton("Tomorrow", callback_data=f"snooze|{tid}|{p['index']}|24"),
            InlineKeyboardButton("Next week", callback_data=f"snooze|{tid}|{p['index']}|168"),
        ],
    ]
    if p.get("attachments"):
        controls.insert(1, [InlineKeyboardButton("View attachments", callback_data=f"attachments|{tid}|{p['index']}")])
    msg = await app.bot.send_message(
        settings.telegram_chat_id,
        _approval_text(p),
        reply_markup=InlineKeyboardMarkup(controls),
    )
    store.map_message(msg.message_id, tid, p["index"])


async def drive(app: Application, payload, tid: str) -> bool:
    """Run/resume the graph, then report: next approval request or final results."""
    graph = app.bot_data["graph"]
    try:
        result = await graph.ainvoke(payload, _cfg(tid))
    except Exception:
        log.exception("graph failed for thread %s", tid)
        await app.bot.send_message(settings.telegram_chat_id, "⚠️ Agent error, see logs.")
        return False
    nxt = await pending(app, tid)
    if nxt:
        await send_approval(app, tid, nxt)
        return True
    for r in (result or {}).get("results", []):
        store.record_activity(
            r["text"], datetime.now(timezone.utc).isoformat(),
            action_kind=r.get("kind"), subject=r.get("subject"), sender=r.get("sender"),
            status=r.get("status", "completed"),
        )
        await app.bot.send_message(settings.telegram_chat_id, r["text"][:4000])
        if r.get("file"):
            with open(r["file"], "rb") as f:
                await app.bot.send_document(settings.telegram_chat_id, f)
    return True


async def poll_inbox(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    try:
        msgs = await asyncio.to_thread(fetch_unseen)
    except Exception:
        log.exception("IMAP fetch failed")
        return
    (settings.data_dir / "heartbeat").touch()  # used by the Docker healthcheck
    fresh = []
    for message in msgs:
        if len(fresh) >= settings.max_per_poll:
            break
        if store.claim_for_processing(message.uid):
            fresh.append(message)
    for m in fresh:
        if m.bulk:  # skip newsletters/automated mail without spending LLM quota
            store.record_triage("bulk", datetime.now(timezone.utc).isoformat())
            store.mark_processed(m.uid)
            continue
        if store.sender_rule(m.sender_addr)["skip"]:
            log.info("skipping uid=%s due to sender rule", m.uid)
            store.record_triage("sender_rule", datetime.now(timezone.utc).isoformat())
            store.mark_processed(m.uid)
            continue
        log.info("processing uid=%s subject=%r", m.uid, m.subject)
        succeeded = await drive(app, {"email": m.model_dump()}, uuid.uuid4().hex[:12])
        if succeeded:
            store.mark_processed(m.uid)
        else:
            delay = store.mark_failed(m.uid, RuntimeError("agent graph failed"))
            log.warning("email uid=%s will retry in %s seconds", m.uid, delay)
        await asyncio.sleep(5)  # stay under free-tier requests/minute


# ---------------- handlers ----------------
def _is_owner(update: Update) -> bool:
    return bool(update.effective_chat) and update.effective_chat.id == settings.telegram_chat_id


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _is_owner(update):
        await update.message.reply_text("Inbox Relay is running. Use /check to poll, /queue to review, or /status for health.")
    else:  # lets you discover your chat id; nothing else is exposed
        await update.message.reply_text(
            f"Your chat id is {update.effective_chat.id}. Put it in TELEGRAM_CHAT_ID."
        )


async def cmd_check(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _is_owner(update):
        await update.message.reply_text("Checking inbox...")
        await poll_inbox(ctx)


async def _legacy_on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not _is_owner(update):
        await q.answer()
        return
    try:
        decision, tid, idx = q.data.split("|")
        idx = int(idx)
    except ValueError:
        await q.answer()
        return
    p = await pending(ctx.application, tid)
    if not p or p["index"] != idx:
        await q.answer("Already handled.")
        return
    await q.answer()
    if decision == "edit":
        m = await q.message.reply_text(
            "✏️ Reply to this message with your revised text; I'll use that instead."
        )
        store.map_message(m.message_id, tid, idx)
        return
    await q.edit_message_reply_markup(reply_markup=None)
    await drive(ctx.application, Command(resume={"decision": decision}), tid)


async def _legacy_on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    ref = update.message.reply_to_message
    hit = store.lookup_message(ref.message_id) if ref else None
    if not hit:
        await update.message.reply_text("To edit a draft, tap ✏️ Edit and reply to the prompt.")
        return
    tid, idx = hit
    p = await pending(ctx.application, tid)
    if not p or p["index"] != idx or p["kind"] != "reply":
        await update.message.reply_text("That draft was already handled.")
        return
    await drive(
        ctx.application,
        Command(resume={"decision": "approve", "text": update.message.text}),
        tid,
    )


async def _set_card_status(q, status: str) -> None:
    text = (q.message.text or "Inbox Relay action")[:3400]
    try:
        await q.edit_message_text(f"{text}\n\nStatus: {status}")
    except Exception:
        log.debug("could not update Telegram approval card", exc_info=True)


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not _is_owner(update):
        await q.answer()
        return
    parts = (q.data or "").split("|")
    if len(parts) < 3:
        await q.answer("Invalid action.")
        return
    decision, tid, raw_idx = parts[:3]
    try:
        idx = int(raw_idx)
    except ValueError:
        await q.answer("Invalid action.")
        return
    p = await pending(ctx.application, tid)
    if not p or p["index"] != idx:
        await q.answer("Already handled.")
        return

    if decision == "details":
        await q.answer()
        original = p.get("source_excerpt") or "The original email body is unavailable."
        await q.message.reply_text(f"Original email\n\n{original[:3500]}")
        return

    if decision == "attachments":
        email = await thread_email(ctx.application, tid)
        uid = (email or {}).get("uid")
        if not uid:
            await q.answer("Original email is unavailable.", show_alert=True)
            return
        await q.answer("Fetching attachments…")
        try:
            attachments = await asyncio.to_thread(fetch_attachments, str(uid))
        except Exception:
            log.exception("could not fetch attachments for thread %s", tid)
            await q.message.reply_text("Could not retrieve the original attachments. They may no longer be in the inbox.")
            return
        if not attachments:
            await q.message.reply_text("No downloadable attachments were found on the original email.")
            return
        maximum = max(1, min(settings.telegram_attachment_max_count, 10))
        max_bytes = max(1, settings.telegram_attachment_max_bytes)
        sent = 0
        skipped = []
        for name, payload in attachments[:maximum]:
            if len(payload) > max_bytes:
                skipped.append(f"{name} (over {max_bytes // (1024 * 1024)} MB limit)")
                continue
            document = BytesIO(payload)
            document.name = name
            try:
                await ctx.application.bot.send_document(
                    settings.telegram_chat_id, document=document, filename=name
                )
                sent += 1
            except Exception:
                log.exception("could not send attachment %r", name)
                skipped.append(name)
        if len(attachments) > maximum:
            skipped.append(f"{len(attachments) - maximum} additional attachment(s) over the {maximum}-file limit")
        summary = f"Sent {sent} attachment(s)."
        if skipped:
            summary += " Not sent: " + ", ".join(skipped)[:250]
        await q.message.reply_text(summary)
        return

    if decision == "snooze":
        try:
            hours = int(parts[3])
        except (IndexError, ValueError):
            await q.answer("Invalid snooze duration.")
            return
        if hours not in {4, 24, 168}:
            await q.answer("Invalid snooze duration.")
            return
        until = datetime.now(timezone.utc) + timedelta(hours=hours)
        store.snooze_approval(tid, idx, until.timestamp())
        await q.answer(f"Snoozed for {hours}h")
        await _set_card_status(q, f"Snoozed until {until.astimezone().strftime('%b %d, %H:%M')}")
        return

    if decision == "edit":
        if p["kind"] != "reply":
            await q.answer("Only reply drafts can be edited.")
            return
        await q.answer()
        await q.edit_message_reply_markup(reply_markup=None)
        current_draft = (p.get("preview") or "").strip()[:3500]
        prompt = await q.message.reply_text(
            "Current drafted reply:\n\n"
            f"{current_draft}\n\n"
            "Copy this text, change only the wording you want, then send the complete revised reply "
            "as a reply to this message. I will show a final preview before it is approved."
        )
        store.map_message(prompt.message_id, tid, idx)
        return

    if decision == "cancel":
        store.clear_telegram_edit(tid, idx)
        await q.answer("Edit discarded.")
        await _set_card_status(q, "Edited draft discarded. It remains in the approval queue.")
        return

    if decision == "confirm":
        edited_text = store.get_telegram_edit(tid, idx)
        if not edited_text:
            await q.answer("That edited draft is no longer available.")
            return
        await q.answer()
        await q.edit_message_reply_markup(reply_markup=None)
        await _set_card_status(q, "Revised reply approved")
        store.clear_telegram_edit(tid, idx)
        await drive(ctx.application, Command(resume={"decision": "approve", "text": edited_text}), tid)
        return

    if decision not in {"approve", "skip"}:
        await q.answer("Invalid action.")
        return
    await q.answer()
    await q.edit_message_reply_markup(reply_markup=None)
    await _set_card_status(q, "Approved" if decision == "approve" else "Skipped")
    store.clear_telegram_edit(tid, idx)
    store.clear_snooze(tid, idx)
    await drive(ctx.application, Command(resume={"decision": decision}), tid)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    ref = update.message.reply_to_message
    hit = store.lookup_message(ref.message_id) if ref else None
    text = (update.message.text or "").strip()
    if not hit:
        await update.message.reply_text("Tap Edit on a reply draft, then reply to the edit prompt.")
        return
    if not text or len(text) > 4000:
        await update.message.reply_text("Use a non-empty reply of up to 4,000 characters.")
        return
    tid, idx = hit
    p = await pending(ctx.application, tid)
    if not p or p["index"] != idx or p["kind"] != "reply":
        await update.message.reply_text("That draft was already handled.")
        return
    store.save_telegram_edit(tid, idx, text)
    preview = text[:3500]
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Send revised", callback_data=f"confirm|{tid}|{idx}"),
            InlineKeyboardButton("Edit again", callback_data=f"edit|{tid}|{idx}"),
        ],
        [InlineKeyboardButton("Cancel", callback_data=f"cancel|{tid}|{idx}")],
    ])
    await update.message.reply_text(
        f"Revised reply preview\n\n{preview}\n\nApprove this version?",
        reply_markup=keyboard,
    )


async def _all_pending(app: Application) -> list[tuple[str, dict]]:
    thread_ids = set()
    async for checkpoint in app.bot_data["saver"].alist(None):
        thread_id = checkpoint.config.get("configurable", {}).get("thread_id")
        if thread_id:
            thread_ids.add(thread_id)
    items = []
    for thread_id in thread_ids:
        item = await pending(app, thread_id)
        if item:
            items.append((thread_id, item))
    return items


async def cmd_queue(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_owner(update):
        return
    items = await _all_pending(ctx.application)
    snoozes = store.active_snoozes()
    visible = [(tid, p) for tid, p in items if (tid, p["index"]) not in snoozes]
    if not visible:
        await update.message.reply_text("Your approval queue is clear.")
        return
    lines = [f"{len(visible)} approval(s) need review:"]
    lines.extend(f"• {p['kind'].title()}: {p['title']}" for _, p in visible[:10])
    if len(visible) > 10:
        lines.append(f"• and {len(visible) - 10} more")
    await update.message.reply_text("\n".join(lines))


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_owner(update):
        return
    mode = "DRY RUN" if settings.dry_run else "LIVE MODE"
    await update.message.reply_text(
        f"Inbox Relay status\nMode: {mode}\nCalendar: {settings.calendar_backend}\nPolling: every {settings.poll_seconds} seconds"
    )


async def _digest_text(app: Application) -> str:
    """Build a privacy-preserving 24-hour inbox summary for the owner."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=1)).isoformat()
    triage = store.triage_counts_since(since)
    activity = store.search_activity(date_from=since, limit=20)
    completed = [item for item in activity if item.get("status") == "completed"]
    pending_items = await _all_pending(app)
    snoozes = store.active_snoozes()
    visible = [(tid, item) for tid, item in pending_items if (tid, item["index"]) not in snoozes]
    proposed = [item for _, item in visible if item.get("kind") in {"task", "event"}]

    lines = ["Inbox Relay daily digest", "Last 24 hours"]
    lines.append(
        "Automatic triage: "
        f"{triage['bulk']} newsletter/automated email(s), "
        f"{triage['sender_rule']} sender-rule email(s) skipped."
    )
    lines.append(f"Completed actions: {len(completed)}.")
    for item in completed[:5]:
        lines.append(f"• {item.get('text', 'Completed action')[:180]}")
    if len(completed) > 5:
        lines.append(f"• and {len(completed) - 5} more")
    lines.append(f"Needs review: {len(visible)} approval(s).")
    for _, item in visible[:5]:
        lines.append(f"• {item['kind'].title()}: {item.get('title') or item.get('subject', 'Inbox action')}")
    if len(visible) > 5:
        lines.append(f"• and {len(visible) - 5} more — use /queue")
    if proposed:
        lines.append(f"Task/event proposals awaiting review: {len(proposed)}.")
    if snoozes:
        lines.append(f"Snoozed approvals: {len(snoozes)}.")
    return "\n".join(lines)[:4000]


async def daily_digest(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    if settings.telegram_chat_id:
        await app.bot.send_message(settings.telegram_chat_id, await _digest_text(app))


async def cmd_digest(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _is_owner(update):
        await update.message.reply_text(await _digest_text(ctx.application))


async def _set_rule(update: Update, ctx: ContextTypes.DEFAULT_TYPE, rule: str, label: str) -> None:
    if not _is_owner(update):
        return
    address = _sender_arg(ctx)
    if not address:
        await update.message.reply_text(f"Usage: /{rule} sender@example.com")
        return
    store.set_sender_rule(address, rule, True)
    await update.message.reply_text(f"{label} enabled for {address}.")


async def cmd_vip(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_rule(update, ctx, "vip", "VIP priority")


async def cmd_skip_sender(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_rule(update, ctx, "skip", "Always-skip")


async def cmd_no_reply(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_rule(update, ctx, "no_reply", "No-reply drafts")


async def cmd_unrule(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_owner(update):
        return
    address = _sender_arg(ctx)
    if not address:
        await update.message.reply_text("Usage: /unrule sender@example.com")
        return
    if store.clear_sender_rules(address):
        await update.message.reply_text(f"Removed all sender rules for {address}.")
    else:
        await update.message.reply_text(f"No sender rules are set for {address}.")


async def cmd_rules(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_owner(update):
        return
    rules = store.list_sender_rules()
    if not rules:
        await update.message.reply_text("No sender rules yet. Try /vip sender@example.com.")
        return
    lines = ["Sender rules:"]
    for item in rules[:50]:
        labels = [label for key, label in (("vip", "VIP"), ("skip", "skip"), ("no_reply", "no reply")) if item[key]]
        lines.append(f"• {item['sender_addr']} — {', '.join(labels)}")
    await update.message.reply_text("\n".join(lines))


# ---------------- lifecycle ----------------
async def post_init(app: Application) -> None:
    cm = AsyncSqliteSaver.from_conn_string(str(settings.data_dir / "checkpoints.db"))
    saver = await cm.__aenter__()
    app.bot_data["saver_cm"] = cm
    app.bot_data["saver"] = saver
    actions.TOOLS.update(await actions.load_tools())
    app.bot_data["graph"] = build_graph(saver)
    if settings.telegram_chat_id and 0 <= settings.digest_hour <= 23:
        app.job_queue.run_daily(
            daily_digest,
            time=clock_time(hour=settings.digest_hour, tzinfo=ZoneInfo(settings.timezone)),
            name="daily_digest",
        )
    elif settings.digest_hour != -1:
        log.warning("DIGEST_HOUR must be 0-23, or -1 to disable the daily digest")
    log.info("ready; tools=%s dry_run=%s", list(actions.TOOLS), settings.dry_run)


async def post_shutdown(app: Application) -> None:
    cm = app.bot_data.get("saver_cm")
    if cm:
        await cm.__aexit__(None, None, None)


def build_app() -> Application:
    app = (
        Application.builder()
        .token(settings.telegram_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler("queue", cmd_queue))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("digest", cmd_digest))
    app.add_handler(CommandHandler("vip", cmd_vip))
    app.add_handler(CommandHandler("skip_sender", cmd_skip_sender))
    app.add_handler(CommandHandler("no_reply", cmd_no_reply))
    app.add_handler(CommandHandler("unrule", cmd_unrule))
    app.add_handler(CommandHandler("rules", cmd_rules))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND & filters.Chat(settings.telegram_chat_id), on_text)
    )
    if settings.telegram_chat_id:
        app.job_queue.run_repeating(poll_inbox, interval=settings.poll_seconds, first=5)
    else:
        log.warning(
            "TELEGRAM_CHAT_ID is not set; send /start to the bot to obtain it, then restart."
        )
    return app
