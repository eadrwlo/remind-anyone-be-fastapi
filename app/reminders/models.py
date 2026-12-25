import base64
import binascii
import re
from typing import Optional
from datetime import datetime, timezone
from enum import Enum
from pydantic import field_validator
from sqlmodel import Field, SQLModel
from sqlalchemy import Column, DateTime, Text

MAX_REMINDER_PHOTO_BYTES = 512_000
_REMINDER_PHOTO_DATA_URI_RE = re.compile(
    r"^data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/]+={0,2})$"
)


def _validate_reminder_photo(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if len(value.encode("utf-8")) > MAX_REMINDER_PHOTO_BYTES:
        raise ValueError(
            f"Reminder photo exceeds maximum size of {MAX_REMINDER_PHOTO_BYTES} bytes"
        )
    match = _REMINDER_PHOTO_DATA_URI_RE.fullmatch(value)
    if not match:
        raise ValueError(
            "Reminder photo must be a valid base64 Data URI for jpeg, png, or webp"
        )
    try:
        raw_bytes = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Reminder photo contains invalid base64 data") from exc
    if not raw_bytes:
        raise ValueError("Reminder photo payload cannot be empty")
    return value


class Severity(str, Enum):
    Low = "Low"
    Medium = "Medium"
    High = "High"

class ReminderStatus(str, Enum):
    Created = "Created"
    Completed = "Completed"

class ReminderBase(SQLModel):
    title: str = Field(index=True)
    description: Optional[str] = None
    due_date: datetime = Field(sa_column=Column(DateTime(timezone=True)))
    severity: Severity = Severity.Medium
    status: ReminderStatus = ReminderStatus.Created

class Reminder(ReminderBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    creator_id: int = Field(foreign_key="user.id")
    recipient_id: int = Field(foreign_key="user.id")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True))
    )
    last_reminded_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    attachment_photo: Optional[str] = Field(
        default=None,
        sa_column=Column(Text, nullable=True)
    )
    completion_photo: Optional[str] = Field(
        default=None,
        sa_column=Column(Text, nullable=True)
    )

class ReminderCreate(SQLModel):
    title: str
    description: Optional[str] = None
    due_date: datetime
    severity: Severity = Severity.Medium
    recipient_id: int
    attachment_photo: Optional[str] = None

    @field_validator("attachment_photo")
    @classmethod
    def validate_attachment_photo(cls, v: Optional[str]) -> Optional[str]:
        return _validate_reminder_photo(v)

class ReminderUpdate(SQLModel):
    title: Optional[str] = None
    description: Optional[str] = None
    due_date: Optional[datetime] = None
    severity: Optional[Severity] = None
    status: Optional[ReminderStatus] = None
    completion_photo: Optional[str] = None

    @field_validator("completion_photo")
    @classmethod
    def validate_completion_photo(cls, v: Optional[str]) -> Optional[str]:
        return _validate_reminder_photo(v)

class ReminderUserSummary(SQLModel):
    id: int
    username: str
    full_name: Optional[str] = None
    picture: Optional[str] = None

class ReminderRead(ReminderBase):
    id: int
    creator_id: int
    recipient_id: int
    created_at: datetime
    last_reminded_at: Optional[datetime] = None
    has_attachment_photo: bool = False
    has_completion_photo: bool = False
    creator: Optional[ReminderUserSummary] = None
    recipient: Optional[ReminderUserSummary] = None

class ReminderPhotoRead(SQLModel):
    photo: str
