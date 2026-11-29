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
        file TEXT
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
    """
)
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


def record_activity(text: str, happened_at: str, file_path: str | None = None) -> dict:
    """Persist one user-visible action record and return its dashboard shape."""
    entry = {"text": text, "at": happened_at}
    if file_path:
        entry["file"] = file_path
    with _lock, _conn:
        _conn.execute(
            "INSERT INTO activity_log(text, happened_at, file) VALUES (?, ?, ?)",
            (text, happened_at, file_path),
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
            "SELECT text, happened_at, file FROM activity_log ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        {"text": text, "at": happened_at, **({"file": file_path} if file_path else {})}
        for text, happened_at, file_path in rows
    ]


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
