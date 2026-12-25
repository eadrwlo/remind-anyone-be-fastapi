from enum import Enum
from typing import List, Optional
from sqlmodel import Field, SQLModel
from sqlalchemy import Enum as SAEnum
from datetime import datetime, timezone

from app.auth import models as auth_models
from app.core.quotas import FriendshipLimitsRead


class FriendshipStatus(str, Enum):
    Pending = "Pending"
    Accepted = "Accepted"
    Removed = "Removed"


class FriendshipBase(SQLModel):
    user_id: int = Field(foreign_key="user.id", primary_key=True)
    friend_id: int = Field(foreign_key="user.id", primary_key=True)
    status: FriendshipStatus = Field(
        default=FriendshipStatus.Accepted,
        index=True,
        sa_type=SAEnum(FriendshipStatus, native_enum=False, length=16),
    )
    removed_by: Optional[int] = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Friendship(FriendshipBase, table=True):
    pass


class FriendshipCreate(SQLModel):
    friend_email_or_username: str


class FriendInvitationRead(SQLModel):
    user: auth_models.UserRead
    status: FriendshipStatus
    created_at: datetime


class FriendInvitationsResponse(SQLModel):
    incoming: List[FriendInvitationRead]
    outgoing: List[FriendInvitationRead]
    limits: Optional[FriendshipLimitsRead] = None
