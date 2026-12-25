from typing import Optional
from sqlalchemy import case, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel, or_, select

from app.auth import models as auth_models
from app.core.config import settings


class FriendshipLimitsRead(SQLModel):
    tier: str = "free"
    pending_outgoing_used: int
    pending_outgoing_limit: int
    friends_used: int
    friends_limit: Optional[int] = None
    upgrade_available: bool = False


class QuotaService:
    """Centralized quota and limit queries for friendships and invitations."""

    @staticmethod
    async def count_pending_outgoing(session: AsyncSession, user_id: int) -> int:
        from app.friends.models import Friendship, FriendshipStatus

        result = await session.execute(
            select(func.count())
            .select_from(Friendship)
            .where(
                Friendship.user_id == user_id,
                Friendship.status == FriendshipStatus.Pending,
            )
        )
        return int(result.scalar_one() or 0)

    @staticmethod
    async def count_friends(session: AsyncSession, user_id: int) -> int:
        from app.friends.models import Friendship, FriendshipStatus

        counterparty_expr = case(
            (Friendship.user_id == user_id, Friendship.friend_id),
            else_=Friendship.user_id,
        )
        result = await session.execute(
            select(func.count(func.distinct(counterparty_expr)))
            .select_from(Friendship)
            .where(
                Friendship.status == FriendshipStatus.Accepted,
                or_(
                    Friendship.user_id == user_id,
                    Friendship.friend_id == user_id,
                ),
            )
        )
        return int(result.scalar_one() or 0)

    @classmethod
    async def get_friendship_limits(
        cls, session: AsyncSession, user: auth_models.User
    ) -> FriendshipLimitsRead:
        pending_outgoing_used = await cls.count_pending_outgoing(session, user.id)
        friends_used = await cls.count_friends(session, user.id)
        return FriendshipLimitsRead(
            tier="free",
            pending_outgoing_used=pending_outgoing_used,
            pending_outgoing_limit=settings.FREE_MAX_PENDING_OUTGOING_INVITATIONS,
            friends_used=friends_used,
            friends_limit=None,
            upgrade_available=False,
        )


async def get_friendship_limits(
    session: AsyncSession, user: auth_models.User
) -> FriendshipLimitsRead:
    return await QuotaService.get_friendship_limits(session, user)
