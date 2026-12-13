from typing import Literal, Optional

from pydantic import BaseModel, Field


class EmailMsg(BaseModel):
    uid: str
    message_id: str = ""
    sender: str  # display string, e.g. "Alice <alice@x.com>"
    sender_addr: str  # address to reply to
    subject: str = ""
    date: str = ""
    recipient: str = ""
    attachments: list[str] = Field(default_factory=list)
    attachment_signals: list[str] = Field(
        default_factory=list,
        description="Safe labels inferred from attachment filenames; never attachment contents",
    )
    body: str = ""
    bulk: bool = False  # newsletter / automated mail (List-Unsubscribe etc.)


class Classification(BaseModel):
    category: Literal[
        "needs_reply", "task", "event", "fyi", "newsletter", "spam"
    ] = Field(description="Best single category for the email")
    urgency: Literal["low", "medium", "high"]
    summary: str = Field(description="One sentence summary of the email")
    needs_reply: bool = Field(description="True only if a human reply is expected")
    has_tasks: bool = Field(description="True if the user has something to do")
    has_events: bool = Field(description="True if a meeting/event with a date is mentioned")


class TaskItem(BaseModel):
    title: str = Field(description="Short imperative task title")
    due: Optional[str] = Field(default=None, description="YYYY-MM-DD or null")
    notes: Optional[str] = None


class EventItem(BaseModel):
    title: str
    start: str = Field(description="ISO 8601 datetime, with timezone offset if known")
    end: Optional[str] = Field(default=None, description="ISO 8601 datetime or null")
    location: Optional[str] = None
    notes: Optional[str] = None
    recurrence: Optional[str] = Field(
        default=None, description="Optional iCalendar RRULE, for example FREQ=WEEKLY;COUNT=8"
    )


class Extraction(BaseModel):
    tasks: list[TaskItem] = []
    events: list[EventItem] = []
    reply_draft: Optional[str] = Field(
        default=None, description="Draft reply body, or null if no reply needed"
    )
