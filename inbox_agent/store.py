"""Durable inbox-processing state and Telegram message mappings."""
import sqlite3
import threading
import time

from .config import settings

_conn = sqlite3.connect(settings.data_dir / "state.db", check_same_thread=False)
_lock = threading.Lock()
_conn.executescript(
    """
    -- Kept for compatibility with installations created before retry support.
    CREATE TABLE IF NOT EXISTS processed (uid TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS email_jobs (
        uid TEXT PRIMARY KEY,
        state TEXT NOT NULL CHECK(state IN ('processing', 'failed', 'complete')),
        attempts INTEGER NOT NULL,
        retry_at REAL NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL,
        last_error TEXT
    );
    CREATE INDEX IF NOT EXISTS email_jobs_retry_idx ON email_jobs(state, retry_at);
    CREATE TABLE IF NOT EXISTS msgmap (
        msg_id INTEGER PRIMARY KEY, thread_id TEXT NOT NULL, idx INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS activity_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        text TEXT NOT NULL,
        happened_at TEXT NOT NULL,
        file TEXT,
        action_kind TEXT,
        subject TEXT,
        sender TEXT,
        status TEXT NOT NULL DEFAULT 'completed'
    );
    CREATE INDEX IF NOT EXISTS activity_log_happened_at_idx ON activity_log(happened_at DESC);
    CREATE TABLE IF NOT EXISTS approval_snoozes (
        thread_id TEXT NOT NULL,
        approval_index INTEGER NOT NULL,
        until_at REAL NOT NULL,
        PRIMARY KEY(thread_id, approval_index)
    );
    CREATE INDEX IF NOT EXISTS approval_snoozes_until_idx ON approval_snoozes(until_at);
    CREATE TABLE IF NOT EXISTS telegram_edits (
        thread_id TEXT NOT NULL,
        approval_index INTEGER NOT NULL,
        text TEXT NOT NULL,
        PRIMARY KEY(thread_id, approval_index)
    );
    CREATE TABLE IF NOT EXISTS reply_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        body TEXT NOT NULL,
        tone TEXT NOT NULL DEFAULT 'friendly',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS preferences (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """
)
_conn.commit()

# Existing installations predate searchable activity metadata.
_ACTIVITY_COLUMNS = {row[1] for row in _conn.execute("PRAGMA table_info(activity_log)")}
for _name, _definition in {
    "action_kind": "TEXT",
    "subject": "TEXT",
    "sender": "TEXT",
    "status": "TEXT NOT NULL DEFAULT 'completed'",
}.items():
    if _name not in _ACTIVITY_COLUMNS:
        _conn.execute(f"ALTER TABLE activity_log ADD COLUMN {_name} {_definition}")
_conn.commit()

_RETRY_BASE_SECONDS = 60
_RETRY_MAX_SECONDS = 3600
_PROCESSING_LEASE_SECONDS = 15 * 60


def is_processed(uid: str) -> bool:
    with _lock:
        if _conn.execute("SELECT 1 FROM processed WHERE uid=?", (uid,)).fetchone():
            return True
        row = _conn.execute("SELECT state FROM email_jobs WHERE uid=?", (uid,)).fetchone()
        return row is not None and row[0] == "complete"


def mark_processed(uid: str) -> None:
    """Record a completed email. Call only after graph processing succeeds."""
    with _lock, _conn:
        _conn.execute("INSERT OR IGNORE INTO processed(uid) VALUES (?)", (uid,))
        _conn.execute(
            """INSERT INTO email_jobs(uid, state, attempts, retry_at, updated_at, last_error)
               VALUES (?, 'complete', 1, 0, ?, NULL)
               ON CONFLICT(uid) DO UPDATE SET state='complete', retry_at=0,
                   updated_at=excluded.updated_at, last_error=NULL""",
            (uid, time.time()),
        )


def claim_for_processing(uid: str) -> bool:
    """Atomically claim an email when it is due for processing.

    Failed emails are retried after exponential backoff. A processing lease lets a
    later poll recover work left behind by a crashed process.
    """
    now = time.time()
    with _lock, _conn:
        if _conn.execute("SELECT 1 FROM processed WHERE uid=?", (uid,)).fetchone():
            return False
        row = _conn.execute(
            "SELECT state, attempts, retry_at, updated_at FROM email_jobs WHERE uid=?", (uid,)
        ).fetchone()
        if row is None:
            _conn.execute(
                "INSERT INTO email_jobs(uid, state, attempts, retry_at, updated_at) "
                "VALUES (?, 'processing', 1, 0, ?)",
                (uid, now),
            )
            return True

        state, attempts, retry_at, updated_at = row
        if state == "complete" or (state == "failed" and retry_at > now):
            return False
        if state == "processing" and updated_at + _PROCESSING_LEASE_SECONDS > now:
            return False
        _conn.execute(
            "UPDATE email_jobs SET state='processing', attempts=?, retry_at=0, "
            "updated_at=?, last_error=NULL WHERE uid=?",
            (attempts + 1, now, uid),
        )
        return True


def mark_failed(uid: str, error: BaseException) -> int:
    """Schedule an automatic retry and return its delay in seconds."""
    now = time.time()
    detail = f"{type(error).__name__}: {error}"[:1000]
    with _lock, _conn:
        row = _conn.execute("SELECT attempts FROM email_jobs WHERE uid=?", (uid,)).fetchone()
        attempts = row[0] if row else 1
        delay = min(_RETRY_BASE_SECONDS * (2 ** min(max(attempts - 1, 0), 6)), _RETRY_MAX_SECONDS)
        _conn.execute(
            """INSERT INTO email_jobs(uid, state, attempts, retry_at, updated_at, last_error)
               VALUES (?, 'failed', ?, ?, ?, ?)
               ON CONFLICT(uid) DO UPDATE SET state='failed', retry_at=excluded.retry_at,
                   updated_at=excluded.updated_at, last_error=excluded.last_error""",
            (uid, attempts, now + delay, now, detail),
        )
    return delay


def map_message(msg_id: int, thread_id: str, idx: int) -> None:
    with _lock, _conn:
        _conn.execute(
            "INSERT OR REPLACE INTO msgmap(msg_id, thread_id, idx) VALUES (?,?,?)",
            (msg_id, thread_id, idx),
        )


def lookup_message(msg_id: int):
    with _lock:
        row = _conn.execute(
            "SELECT thread_id, idx FROM msgmap WHERE msg_id=?", (msg_id,)
        ).fetchone()
    return (row[0], row[1]) if row else None


def record_activity(
    text: str,
    happened_at: str,
    file_path: str | None = None,
    *,
    action_kind: str | None = None,
    subject: str | None = None,
    sender: str | None = None,
    status: str = "completed",
) -> dict:
    """Persist one user-visible action record and return its dashboard shape."""
    entry = {
        "text": text, "at": happened_at, "kind": action_kind,
        "subject": subject, "sender": sender, "status": status,
    }
    if file_path:
        entry["file"] = file_path
    with _lock, _conn:
        _conn.execute(
            """INSERT INTO activity_log(text, happened_at, file, action_kind, subject, sender, status)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (text, happened_at, file_path, action_kind, subject, sender, status),
        )
        _conn.execute(
            "DELETE FROM activity_log WHERE id NOT IN ("
            "SELECT id FROM activity_log ORDER BY id DESC LIMIT 200)"
        )
    return entry


def recent_activity(limit: int = 50) -> list[dict]:
    """Return newest dashboard activity first, including entries from prior runs."""
    with _lock:
        rows = _conn.execute(
            """SELECT text, happened_at, file, action_kind, subject, sender, status
               FROM activity_log ORDER BY id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [
        {
            "text": text, "at": happened_at, "kind": kind, "subject": subject,
            "sender": sender, "status": status,
            **({"file": file_path} if file_path else {}),
        }
        for text, happened_at, file_path, kind, subject, sender, status in rows
    ]


def search_activity(
    query: str = "", kind: str = "", status: str = "", sender: str = "",
    date_from: str = "", date_to: str = "", limit: int = 200,
) -> list[dict]:
    """Search persisted activity using only bound parameters."""
    clauses, values = [], []
    if query:
        clauses.append("(text LIKE ? OR subject LIKE ? OR sender LIKE ?)")
        values.extend([f"%{query}%"] * 3)
    if kind:
        clauses.append("action_kind = ?")
        values.append(kind)
    if status:
        clauses.append("status = ?")
        values.append(status)
    if sender:
        clauses.append("sender LIKE ?")
        values.append(f"%{sender}%")
    if date_from:
        clauses.append("happened_at >= ?")
        values.append(date_from)
    if date_to:
        clauses.append("happened_at < ?")
        values.append(date_to)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with _lock:
        rows = _conn.execute(
            "SELECT text, happened_at, file, action_kind, subject, sender, status FROM activity_log"
            + where + " ORDER BY id DESC LIMIT ?",
            (*values, min(max(limit, 1), 200)),
        ).fetchall()
    return [
        {"text": text, "at": happened_at, "kind": row_kind, "subject": row_subject,
         "sender": row_sender, "status": row_status,
         **({"file": file_path} if file_path else {})}
        for text, happened_at, file_path, row_kind, row_subject, row_sender, row_status in rows
    ]


def list_reply_templates() -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT id, name, body, tone FROM reply_templates ORDER BY name COLLATE NOCASE"
        ).fetchall()
    return [{"id": row_id, "name": name, "body": body, "tone": tone} for row_id, name, body, tone in rows]


def save_reply_template(name: str, body: str, tone: str, created_at: str) -> dict:
    with _lock, _conn:
        _conn.execute(
            """INSERT INTO reply_templates(name, body, tone, created_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET body=excluded.body, tone=excluded.tone""",
            (name, body, tone, created_at),
        )
        row = _conn.execute("SELECT id, name, body, tone FROM reply_templates WHERE name=?", (name,)).fetchone()
    return {"id": row[0], "name": row[1], "body": row[2], "tone": row[3]}


def delete_reply_template(template_id: int) -> None:
    with _lock, _conn:
        _conn.execute("DELETE FROM reply_templates WHERE id=?", (template_id,))


def get_preference(key: str, default: str = "") -> str:
    with _lock:
        row = _conn.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_preference(key: str, value: str) -> None:
    with _lock, _conn:
        _conn.execute(
            "INSERT INTO preferences(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def snooze_approval(thread_id: str, approval_index: int, until_at: float) -> None:
    with _lock, _conn:
        _conn.execute(
            "INSERT INTO approval_snoozes(thread_id, approval_index, until_at) VALUES (?, ?, ?) "
            "ON CONFLICT(thread_id, approval_index) DO UPDATE SET until_at=excluded.until_at",
            (thread_id, approval_index, until_at),
        )


def clear_snooze(thread_id: str, approval_index: int) -> None:
    with _lock, _conn:
        _conn.execute(
            "DELETE FROM approval_snoozes WHERE thread_id=? AND approval_index=?",
            (thread_id, approval_index),
        )


def active_snoozes(now: float | None = None) -> dict[tuple[str, int], float]:
    now = time.time() if now is None else now
    with _lock, _conn:
        _conn.execute("DELETE FROM approval_snoozes WHERE until_at <= ?", (now,))
        rows = _conn.execute(
            "SELECT thread_id, approval_index, until_at FROM approval_snoozes"
        ).fetchall()
    return {(thread_id, approval_index): until_at for thread_id, approval_index, until_at in rows}


def save_telegram_edit(thread_id: str, approval_index: int, text: str) -> None:
    with _lock, _conn:
        _conn.execute(
            "INSERT INTO telegram_edits(thread_id, approval_index, text) VALUES (?, ?, ?) "
            "ON CONFLICT(thread_id, approval_index) DO UPDATE SET text=excluded.text",
            (thread_id, approval_index, text),
        )


def get_telegram_edit(thread_id: str, approval_index: int) -> str | None:
    with _lock:
        row = _conn.execute(
            "SELECT text FROM telegram_edits WHERE thread_id=? AND approval_index=?",
            (thread_id, approval_index),
        ).fetchone()
    return row[0] if row else None


def clear_telegram_edit(thread_id: str, approval_index: int) -> None:
    with _lock, _conn:
        _conn.execute(
            "DELETE FROM telegram_edits WHERE thread_id=? AND approval_index=?",
            (thread_id, approval_index),
        )
