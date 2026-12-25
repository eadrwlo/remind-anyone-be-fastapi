from datetime import datetime, timezone
import math
from typing import Annotated, Any, List, Literal, Optional
import httpx
import logging
from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import select, or_, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_session
from app.core.quotas import QuotaService, ReminderLimitsRead, get_reminder_limits
from app.auth import models as auth_models
from app.auth import dependencies as auth_deps
from app.friends import models as friend_models
from app.reminders import models

router = APIRouter(prefix="/reminders", tags=["reminders"])

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
REMIND_COOLDOWN_SECONDS = 300


def _format_due_date_utc(due_date: datetime) -> str:
    if due_date.tzinfo is None:
        utc_dt = due_date.replace(tzinfo=timezone.utc)
    else:
        utc_dt = due_date.astimezone(timezone.utc)
    return utc_dt.isoformat().replace("+00:00", "Z")


def _build_reminder_push_data(
    event_type: str,
    reminder: models.Reminder,
    creator_username: Optional[str] = None,
) -> dict[str, Any]:
    severity = (
        reminder.severity.value
        if isinstance(reminder.severity, models.Severity)
        else str(reminder.severity)
    )
    reminder_status = (
        reminder.status.value
        if isinstance(reminder.status, models.ReminderStatus)
        else str(reminder.status)
    )
    data: dict[str, Any] = {
        "type": event_type,
        "reminderId": reminder.id,
        "title": reminder.title,
        "due_date": _format_due_date_utc(reminder.due_date),
        "severity": severity,
        "status": reminder_status,
        "creator_id": reminder.creator_id,
        "recipient_id": reminder.recipient_id,
    }
    if reminder.description is not None:
        data["description"] = reminder.description
    if creator_username is not None:
        data["creatorUsername"] = creator_username
    return data


async def _send_expo_data_push(
    recipient: Optional[auth_models.User],
    data: dict[str, Any],
) -> None:
    if not recipient or not recipient.expo_push_token:
        return
    message = {
        "to": recipient.expo_push_token,
        "priority": "high",
        "data": data,
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(EXPO_PUSH_URL, json=message)
            response.raise_for_status()
            logging.info(
                f"Push notification sent to {recipient.username}: {response.json()}"
            )
    except Exception as e:
        logging.error(f"Failed to send push notification: {e}")


def _to_user_summary(user: Optional[auth_models.User]) -> Optional[models.ReminderUserSummary]:
    if user is None or user.id is None:
        return None
    return models.ReminderUserSummary(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        picture=user.picture,
    )


def _build_reminder_read(
    reminder: models.Reminder,
    users_by_id: dict[int, auth_models.User],
) -> models.ReminderRead:
    return models.ReminderRead(
        id=reminder.id,
        title=reminder.title,
        description=reminder.description,
        due_date=reminder.due_date,
        severity=reminder.severity,
        status=reminder.status,
        creator_id=reminder.creator_id,
        recipient_id=reminder.recipient_id,
        created_at=reminder.created_at,
        last_reminded_at=reminder.last_reminded_at,
        has_attachment_photo=bool(reminder.attachment_photo),
        has_completion_photo=bool(reminder.completion_photo),
        creator=_to_user_summary(users_by_id.get(reminder.creator_id)),
        recipient=_to_user_summary(users_by_id.get(reminder.recipient_id)),
    )


async def _enrich_reminders(
    reminders: List[models.Reminder],
    session: AsyncSession,
) -> List[models.ReminderRead]:
    if not reminders:
        return []
    user_ids = {r.creator_id for r in reminders} | {r.recipient_id for r in reminders}
    user_result = await session.execute(
        select(auth_models.User).where(auth_models.User.id.in_(user_ids))
    )
    users_by_id = {u.id: u for u in user_result.scalars().all() if u.id is not None}
    return [_build_reminder_read(r, users_by_id) for r in reminders]

@router.post("/", response_model=models.ReminderRead)
async def create_reminder(
    reminder_data: models.ReminderCreate,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    # Check if recipient is an accepted friend in either direction
    friend_query = select(friend_models.Friendship).where(
        friend_models.Friendship.status == friend_models.FriendshipStatus.Accepted,
        or_(
            and_(
                friend_models.Friendship.user_id == current_user.id,
                friend_models.Friendship.friend_id == reminder_data.recipient_id,
            ),
            and_(
                friend_models.Friendship.user_id == reminder_data.recipient_id,
                friend_models.Friendship.friend_id == current_user.id,
            ),
        ),
    )
    result = await session.execute(friend_query)
    if not result.scalars().first():
         raise HTTPException(status_code=400, detail="You can only send reminders to friends")

    used = await QuotaService.count_active_reminders(session, current_user.id)
    limit = settings.FREE_MAX_ACTIVE_REMINDERS
    if used >= limit:
        raise HTTPException(
            status_code=429,
            detail={
                "message": f"You have reached the limit of {limit} active reminders.",
                "code": "ACTIVE_REMINDER_LIMIT_REACHED",
                "resource": "active_reminders",
                "used": used,
                "limit": limit,
                "upgrade_available": False,
            },
        )

    reminder = models.Reminder(
        **reminder_data.dict(),
        creator_id=current_user.id,
        status=models.ReminderStatus.Created
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)

    # Send high-priority headless data-only Push Notification if recipient has a token
    recipient_result = await session.execute(
        select(auth_models.User).where(auth_models.User.id == reminder_data.recipient_id)
    )
    recipient = recipient_result.scalars().first()

    await _send_expo_data_push(
        recipient,
        _build_reminder_push_data(
            "reminder_created",
            reminder,
            creator_username=current_user.username,
        ),
    )

    users_by_id: dict[int, auth_models.User] = {}
    if current_user.id is not None:
        users_by_id[current_user.id] = current_user
    if recipient and recipient.id is not None:
        users_by_id[recipient.id] = recipient

    return _build_reminder_read(reminder, users_by_id)

@router.get("/", response_model=List[models.ReminderRead])
async def list_reminders(
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    # List sent and received
    query = select(models.Reminder).where(
        or_(
            models.Reminder.creator_id == current_user.id,
            models.Reminder.recipient_id == current_user.id
        )
    )
    result = await session.execute(query)
    reminders = list(result.scalars().all())
    return await _enrich_reminders(reminders, session)


@router.get("/limits", response_model=ReminderLimitsRead)
async def get_limits(
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    return await get_reminder_limits(session, current_user)


@router.put("/{reminder_id}", response_model=models.ReminderRead)
async def update_reminder(
    reminder_id: int,
    reminder_update: models.ReminderUpdate,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    query = select(models.Reminder).where(models.Reminder.id == reminder_id)
    result = await session.execute(query)
    reminder = result.scalars().first()
    
    if not reminder:
        raise HTTPException(status_code=404, detail="Reminder not found")
        
    is_creator = reminder.creator_id == current_user.id
    is_recipient = reminder.recipient_id == current_user.id
    
    if not (is_creator or is_recipient):
        raise HTTPException(status_code=403, detail="Not authorized to update this reminder")
        
    update_data = reminder_update.dict(exclude_unset=True)

    # Logic:
    # - Status and completion_photo updates allowed ONLY if recipient
    # - Other updates allowed ONLY if creator
    if "status" in update_data and update_data["status"] != reminder.status:
        if not is_recipient:
            raise HTTPException(status_code=403, detail="Only recipient can update status")

    if "completion_photo" in update_data:
        if not is_recipient:
            raise HTTPException(
                status_code=403,
                detail="Only recipient can attach completion proof photo",
            )
        effective_status = update_data.get("status", reminder.status)
        if effective_status != models.ReminderStatus.Completed:
            raise HTTPException(
                status_code=400,
                detail="Completion proof photo requires Completed status",
            )

    non_recipient_fields = [
        k for k in update_data.keys() if k not in {"status", "completion_photo"}
    ]
    if non_recipient_fields:
        if not is_creator:
            raise HTTPException(status_code=403, detail="Only creator can update reminder details")
    
    for key, value in update_data.items():
        setattr(reminder, key, value)
        
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)

    recipient_result = await session.execute(
        select(auth_models.User).where(auth_models.User.id == reminder.recipient_id)
    )
    recipient = recipient_result.scalars().first()
    await _send_expo_data_push(
        recipient,
        _build_reminder_push_data("reminder_updated", reminder),
    )

    return (await _enrich_reminders([reminder], session))[0]


@router.get("/{reminder_id}/photo/{kind}", response_model=models.ReminderPhotoRead)
async def get_reminder_photo(
    reminder_id: int,
    kind: Literal["attachment", "completion"],
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    query = select(models.Reminder).where(models.Reminder.id == reminder_id)
    result = await session.execute(query)
    reminder = result.scalars().first()

    if not reminder:
        raise HTTPException(status_code=404, detail="Reminder not found")

    if current_user.id not in (reminder.creator_id, reminder.recipient_id):
        raise HTTPException(status_code=403, detail="Not authorized to view this photo")

    photo = (
        reminder.attachment_photo
        if kind == "attachment"
        else reminder.completion_photo
    )
    if photo is None:
        raise HTTPException(status_code=404, detail="Photo not found")

    return models.ReminderPhotoRead(photo=photo)


@router.post("/{reminder_id}/remind", response_model=models.ReminderRead)
async def remind_again(
    reminder_id: int,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    query = select(models.Reminder).where(models.Reminder.id == reminder_id)
    result = await session.execute(query)
    reminder = result.scalars().first()

    if not reminder:
        raise HTTPException(status_code=404, detail="Reminder not found")

    if reminder.creator_id != current_user.id:
        raise HTTPException(status_code=403, detail="Only creator can re-remind")

    if reminder.status == models.ReminderStatus.Completed:
        raise HTTPException(
            status_code=409,
            detail="Cannot re-remind a completed reminder",
        )

    now = datetime.now(timezone.utc)
    if reminder.last_reminded_at is not None:
        last_reminded_at = (
            reminder.last_reminded_at
            if reminder.last_reminded_at.tzinfo is not None
            else reminder.last_reminded_at.replace(tzinfo=timezone.utc)
        )
        elapsed_seconds = (now - last_reminded_at).total_seconds()
        if elapsed_seconds < REMIND_COOLDOWN_SECONDS:
            remaining_seconds = max(
                1, math.ceil(REMIND_COOLDOWN_SECONDS - elapsed_seconds)
            )
            raise HTTPException(
                status_code=429,
                detail="Reminder was already sent recently",
                headers={"Retry-After": str(remaining_seconds)},
            )

    reminder.last_reminded_at = now
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)

    recipient_result = await session.execute(
        select(auth_models.User).where(auth_models.User.id == reminder.recipient_id)
    )
    recipient = recipient_result.scalars().first()
    await _send_expo_data_push(
        recipient,
        _build_reminder_push_data(
            "reminder_nudged",
            reminder,
            creator_username=current_user.username,
        ),
    )

    return (await _enrich_reminders([reminder], session))[0]


@router.delete("/{reminder_id}")
async def delete_reminder(
    reminder_id: int,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    query = select(models.Reminder).where(models.Reminder.id == reminder_id)
    result = await session.execute(query)
    reminder = result.scalars().first()
    
    if not reminder:
         raise HTTPException(status_code=404, detail="Reminder not found")
         
    is_creator = reminder.creator_id == current_user.id
    is_recipient_of_completed = (
        reminder.recipient_id == current_user.id
        and reminder.status == models.ReminderStatus.Completed
    )
    if not (is_creator or is_recipient_of_completed):
        raise HTTPException(
            status_code=403,
            detail="Only creator or recipient of a completed reminder can delete it",
        )
         
    deleted_reminder_id = reminder.id
    recipient_id = reminder.recipient_id

    await session.delete(reminder)
    await session.commit()

    recipient_result = await session.execute(
        select(auth_models.User).where(auth_models.User.id == recipient_id)
    )
    recipient = recipient_result.scalars().first()
    await _send_expo_data_push(
        recipient,
        {
            "type": "reminder_deleted",
            "reminderId": deleted_reminder_id,
        },
    )

    return {"ok": True}
