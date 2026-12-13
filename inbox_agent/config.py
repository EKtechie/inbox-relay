import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

_DATA_DIR = Path(os.getenv("DATA_DIR", "data")).resolve()


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    timezone: str = os.getenv("TIMEZONE", "UTC")
    user_name: str = os.getenv("USER_NAME", "me")

    imap_host: str = os.getenv("IMAP_HOST", "imap.gmail.com")
    imap_user: str = os.getenv("IMAP_USER", "")
    imap_password: str = os.getenv("IMAP_PASSWORD", "")
    smtp_host: str = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port: int = int(os.getenv("SMTP_PORT", "465"))

    telegram_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: int = int(os.getenv("TELEGRAM_CHAT_ID", "0") or 0)
    interface: str = os.getenv("INBOX_INTERFACE", "web").strip().lower()

    web_host: str = os.getenv("WEB_HOST", "127.0.0.1")
    web_port: int = int(os.getenv("WEB_PORT", "8000"))
    poll_seconds: int = int(os.getenv("POLL_SECONDS", "120"))
    digest_hour: int = int(os.getenv("DIGEST_HOUR", "18"))
    telegram_attachment_max_bytes: int = int(os.getenv("TELEGRAM_ATTACHMENT_MAX_BYTES", str(20 * 1024 * 1024)))
    telegram_attachment_max_count: int = int(os.getenv("TELEGRAM_ATTACHMENT_MAX_COUNT", "5"))
    max_per_poll: int = int(os.getenv("MAX_PER_POLL", "5"))
    lookback_days: int = int(os.getenv("LOOKBACK_DAYS", "2"))
    dry_run: bool = _bool("DRY_RUN", True)
    send_ics_copy: bool = _bool("SEND_ICS_COPY", False)

    # calendar
    calendar_backend: str = os.getenv("CALENDAR_BACKEND", "ics")
    # Comma-separated labels shown on event approval cards, for example:
    # CALENDAR_CHOICES="Personal:google:primary,Work:google:work@example.com,File:ics"
    calendar_choices: str = os.getenv("CALENDAR_CHOICES", "")
    busy_lookahead_days: int = int(os.getenv("BUSY_LOOKAHEAD_DAYS", "14"))
    caldav_url: str = os.getenv("CALDAV_URL", "")
    caldav_user: str = os.getenv("CALDAV_USER", "")
    caldav_password: str = os.getenv("CALDAV_PASSWORD", "")
    caldav_calendar: str = os.getenv("CALDAV_CALENDAR", "Inbox Relay")
    google_cal_id: str = os.getenv("GOOGLE_CAL_ID", "primary")
    google_cal_credentials: Path = Path(
        os.getenv("GOOGLE_CAL_CREDENTIALS", str(_DATA_DIR / "google_credentials.json"))
    )
    google_cal_token: Path = Path(
        os.getenv("GOOGLE_CAL_TOKEN", str(_DATA_DIR / "google_token.json"))
    )

    data_dir: Path = _DATA_DIR


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
