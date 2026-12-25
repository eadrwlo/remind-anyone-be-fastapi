from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel, select

from app.auth import models as auth_models
from app.core.config import settings


class ReminderLimitsRead(SQLModel):
    tier: str = "free"
    active_reminders_used: int
    active_reminders_limit: int
    total_reminders_created: int
    upgrade_available: bool = False


class QuotaService:
    """Centralized quota and limit queries for reminders, extensible for future tiers and ad bonus slots."""

    @staticmethod
    async def count_active_reminders(session: AsyncSession, user_id: int) -> int:
        from app.reminders.models import Reminder, ReminderStatus

        result = await session.execute(
            select(func.count())
            .select_from(Reminder)
            .where(
                Reminder.creator_id == user_id,
                Reminder.status == ReminderStatus.Created,
            )
        )
        return int(result.scalar_one() or 0)

    @staticmethod
    async def count_total_reminders_created(session: AsyncSession, user_id: int) -> int:
        from app.reminders.models import Reminder

        result = await session.execute(
            select(func.count())
            .select_from(Reminder)
            .where(Reminder.creator_id == user_id)
        )
        return int(result.scalar_one() or 0)

    @staticmethod
    def resolve_active_reminders_limit(user: auth_models.User) -> int:
        # Foundation for future paid tiers and rewarded-ad bonus slots.
        return settings.FREE_MAX_ACTIVE_REMINDERS

    @classmethod
    async def get_reminder_limits(
        cls, session: AsyncSession, user: auth_models.User
    ) -> ReminderLimitsRead:
        active_reminders_used = await cls.count_active_reminders(session, user.id)
        total_reminders_created = await cls.count_total_reminders_created(
            session, user.id
        )
        return ReminderLimitsRead(
            tier="free",
            active_reminders_used=active_reminders_used,
            active_reminders_limit=cls.resolve_active_reminders_limit(user),
            total_reminders_created=total_reminders_created,
            upgrade_available=False,
        )


async def get_reminder_limits(
    session: AsyncSession, user: auth_models.User
) -> ReminderLimitsRead:
    return await QuotaService.get_reminder_limits(session, user)
