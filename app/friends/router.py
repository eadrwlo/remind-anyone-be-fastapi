from typing import Annotated, List
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_session
from app.core.quotas import FriendshipLimitsRead, QuotaService, get_friendship_limits
from app.auth import models as auth_models
from app.auth import dependencies as auth_deps
from app.friends import models

router = APIRouter(prefix="/friends", tags=["friends"])


async def _find_pair_rows(
    session: AsyncSession, a_id: int, b_id: int
) -> List[models.Friendship]:
    query = select(models.Friendship).where(
        or_(
            and_(
                models.Friendship.user_id == a_id,
                models.Friendship.friend_id == b_id,
            ),
            and_(
                models.Friendship.user_id == b_id,
                models.Friendship.friend_id == a_id,
            ),
        )
    )
    result = await session.execute(query)
    return list(result.scalars().all())


def _to_invitation_read(
    user: auth_models.User, row: models.Friendship
) -> models.FriendInvitationRead:
    return models.FriendInvitationRead(
        user=auth_models.UserRead.model_validate(user),
        status=row.status,
        created_at=row.created_at,
    )


async def _create_or_accept_invitation(
    friend_data: models.FriendshipCreate,
    current_user: auth_models.User,
    session: AsyncSession,
) -> models.FriendInvitationRead:
    query = select(auth_models.User).where(
        or_(
            auth_models.User.email == friend_data.friend_email_or_username,
            auth_models.User.username == friend_data.friend_email_or_username,
        )
    )
    result = await session.execute(query)
    target_user = result.scalars().first()

    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    if target_user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot invite yourself")

    pair_rows = await _find_pair_rows(session, current_user.id, target_user.id)

    if any(r.status == models.FriendshipStatus.Accepted for r in pair_rows):
        raise HTTPException(status_code=400, detail="Already friends")

    if any(
        r.user_id == current_user.id
        and r.friend_id == target_user.id
        and r.status == models.FriendshipStatus.Pending
        for r in pair_rows
    ):
        raise HTTPException(status_code=409, detail="Invitation already sent")

    reverse_pending = next(
        (
            r
            for r in pair_rows
            if r.user_id == target_user.id
            and r.friend_id == current_user.id
            and r.status == models.FriendshipStatus.Pending
        ),
        None,
    )
    if reverse_pending is not None:
        reverse_pending.status = models.FriendshipStatus.Accepted
        reverse_pending.removed_by = None
        session.add(reverse_pending)
        await session.commit()
        await session.refresh(reverse_pending)
        return _to_invitation_read(target_user, reverse_pending)

    used = await QuotaService.count_pending_outgoing(session, current_user.id)
    limit = settings.FREE_MAX_PENDING_OUTGOING_INVITATIONS
    if used >= limit:
        raise HTTPException(
            status_code=429,
            detail={
                "message": f"You have reached the limit of {limit} pending invitations.",
                "code": "PENDING_INVITATION_LIMIT_REACHED",
                "resource": "pending_outgoing",
                "used": used,
                "limit": limit,
                "upgrade_available": False,
            },
        )

    removed_rows = [
        r for r in pair_rows if r.status == models.FriendshipStatus.Removed
    ]
    if removed_rows:
        for row in removed_rows:
            await session.delete(row)
        await session.flush()

    invitation = models.Friendship(
        user_id=current_user.id,
        friend_id=target_user.id,
        status=models.FriendshipStatus.Pending,
        removed_by=None,
    )
    session.add(invitation)
    await session.commit()
    await session.refresh(invitation)
    return _to_invitation_read(target_user, invitation)


@router.post("/invitations", response_model=models.FriendInvitationRead)
async def send_invitation(
    friend_data: models.FriendshipCreate,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    return await _create_or_accept_invitation(friend_data, current_user, session)


@router.post("/", response_model=models.FriendInvitationRead)
async def add_friend(
    friend_data: models.FriendshipCreate,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    return await _create_or_accept_invitation(friend_data, current_user, session)


@router.get("/invitations", response_model=models.FriendInvitationsResponse)
async def list_invitations(
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    incoming_result = await session.execute(
        select(models.Friendship)
        .where(
            models.Friendship.friend_id == current_user.id,
            models.Friendship.status == models.FriendshipStatus.Pending,
        )
        .order_by(models.Friendship.created_at.desc())
    )
    incoming_rows = list(incoming_result.scalars().all())

    outgoing_result = await session.execute(
        select(models.Friendship)
        .where(
            models.Friendship.user_id == current_user.id,
            models.Friendship.status == models.FriendshipStatus.Pending,
        )
        .order_by(models.Friendship.created_at.desc())
    )
    outgoing_rows = list(outgoing_result.scalars().all())

    user_ids = {r.user_id for r in incoming_rows} | {r.friend_id for r in outgoing_rows}
    users_by_id: dict[int, auth_models.User] = {}
    if user_ids:
        users_result = await session.execute(
            select(auth_models.User).where(auth_models.User.id.in_(user_ids))
        )
        users_by_id = {
            u.id: u for u in users_result.scalars().all() if u.id is not None
        }

    incoming = [
        _to_invitation_read(users_by_id[row.user_id], row)
        for row in incoming_rows
        if row.user_id in users_by_id
    ]
    outgoing = [
        _to_invitation_read(users_by_id[row.friend_id], row)
        for row in outgoing_rows
        if row.friend_id in users_by_id
    ]
    limits = await get_friendship_limits(session, current_user)
    return models.FriendInvitationsResponse(
        incoming=incoming, outgoing=outgoing, limits=limits
    )


@router.get("/limits", response_model=FriendshipLimitsRead)
async def get_limits(
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    return await get_friendship_limits(session, current_user)


@router.post("/invitations/{sender_id}/accept", response_model=models.FriendInvitationRead)
async def accept_invitation(
    sender_id: int,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    result = await session.execute(
        select(models.Friendship).where(
            models.Friendship.user_id == sender_id,
            models.Friendship.friend_id == current_user.id,
            models.Friendship.status == models.FriendshipStatus.Pending,
        )
    )
    row = result.scalars().first()
    if not row:
        raise HTTPException(status_code=404, detail="Pending invitation not found")

    sender = await session.get(auth_models.User, sender_id)
    if not sender:
        raise HTTPException(status_code=404, detail="User not found")

    row.status = models.FriendshipStatus.Accepted
    row.removed_by = None
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _to_invitation_read(sender, row)


@router.post("/invitations/{sender_id}/decline")
async def decline_invitation(
    sender_id: int,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    result = await session.execute(
        select(models.Friendship).where(
            models.Friendship.user_id == sender_id,
            models.Friendship.friend_id == current_user.id,
            models.Friendship.status == models.FriendshipStatus.Pending,
        )
    )
    row = result.scalars().first()
    if not row:
        raise HTTPException(status_code=404, detail="Pending invitation not found")

    await session.delete(row)
    await session.commit()
    return {"ok": True}


@router.delete("/invitations/{recipient_id}")
async def cancel_invitation(
    recipient_id: int,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    result = await session.execute(
        select(models.Friendship).where(
            models.Friendship.user_id == current_user.id,
            models.Friendship.friend_id == recipient_id,
            models.Friendship.status == models.FriendshipStatus.Pending,
        )
    )
    row = result.scalars().first()
    if not row:
        raise HTTPException(status_code=404, detail="Pending invitation not found")

    await session.delete(row)
    await session.commit()
    return {"ok": True}


@router.get("/", response_model=List[auth_models.UserRead])
async def list_friends(
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    result = await session.execute(
        select(models.Friendship).where(
            models.Friendship.status == models.FriendshipStatus.Accepted,
            or_(
                models.Friendship.user_id == current_user.id,
                models.Friendship.friend_id == current_user.id,
            ),
        )
    )
    rows = result.scalars().all()
    counterparty_ids = list(
        dict.fromkeys(
            row.friend_id if row.user_id == current_user.id else row.user_id
            for row in rows
        )
    )
    if not counterparty_ids:
        return []

    users_result = await session.execute(
        select(auth_models.User).where(auth_models.User.id.in_(counterparty_ids))
    )
    return list(users_result.scalars().all())


@router.delete("/{friend_id}")
async def remove_friend(
    friend_id: int,
    current_user: Annotated[auth_models.User, Depends(auth_deps.get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
):
    pair_rows = await _find_pair_rows(session, current_user.id, friend_id)
    accepted_rows = [
        r for r in pair_rows if r.status == models.FriendshipStatus.Accepted
    ]
    if not accepted_rows:
        raise HTTPException(status_code=404, detail="Friendship not found")

    for row in accepted_rows:
        row.status = models.FriendshipStatus.Removed
        row.removed_by = current_user.id
        session.add(row)

    await session.commit()
    return {"ok": True}
