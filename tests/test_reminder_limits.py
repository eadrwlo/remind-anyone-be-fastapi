from datetime import datetime, timedelta, timezone

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from app.auth import models as auth_models
from app.core import database as core_database
from app.core import security
from app.core.config import settings
from app.friends import models as friend_models


def _auth_headers_for(user: auth_models.User) -> dict:
    token = security.create_access_token(subject=user.id)
    return {"Authorization": f"Bearer {token}"}


async def _create_user(
    session: AsyncSession, email: str, username: str, full_name: str
) -> auth_models.User:
    user = auth_models.User(email=email, username=username, full_name=full_name)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _make_accepted_friends(
    session: AsyncSession, user_a: auth_models.User, user_b: auth_models.User
) -> None:
    session.add(
        friend_models.Friendship(
            user_id=user_a.id,
            friend_id=user_b.id,
            status=friend_models.FriendshipStatus.Accepted,
        )
    )
    await session.commit()


def _reminder_payload(recipient_id: int, title: str) -> dict:
    return {
        "title": title,
        "description": "Test description",
        "due_date": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
        "severity": "Medium",
        "recipient_id": recipient_id,
    }


def test_default_active_reminders_limit_is_100():
    assert settings.FREE_MAX_ACTIVE_REMINDERS == 100


async def test_active_reminder_limit_and_completion_frees_slot(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
    monkeypatch,
):
    monkeypatch.setattr(settings, "FREE_MAX_ACTIVE_REMINDERS", 2)

    friend = await _create_user(session, "friend1@example.com", "friend1", "Friend One")
    friend_headers = _auth_headers_for(friend)
    await _make_accepted_friends(session, test_user, friend)

    initial_limits = await client.get("/reminders/limits", headers=auth_headers)
    assert initial_limits.status_code == 200
    assert initial_limits.json() == {
        "tier": "free",
        "active_reminders_used": 0,
        "active_reminders_limit": 2,
        "total_reminders_created": 0,
        "upgrade_available": False,
    }

    r1 = await client.post(
        "/reminders/",
        json=_reminder_payload(friend.id, "Reminder 1"),
        headers=auth_headers,
    )
    assert r1.status_code == 200
    r1_id = r1.json()["id"]

    r2 = await client.post(
        "/reminders/",
        json=_reminder_payload(friend.id, "Reminder 2"),
        headers=auth_headers,
    )
    assert r2.status_code == 200

    limits_at_cap = await client.get("/reminders/limits", headers=auth_headers)
    assert limits_at_cap.status_code == 200
    assert limits_at_cap.json() == {
        "tier": "free",
        "active_reminders_used": 2,
        "active_reminders_limit": 2,
        "total_reminders_created": 2,
        "upgrade_available": False,
    }

    # 3rd reminder is blocked with 429 and structured payload
    r3 = await client.post(
        "/reminders/",
        json=_reminder_payload(friend.id, "Reminder 3"),
        headers=auth_headers,
    )
    assert r3.status_code == 429
    assert r3.json()["detail"] == {
        "message": "You have reached the limit of 2 active reminders.",
        "code": "ACTIVE_REMINDER_LIMIT_REACHED",
        "resource": "active_reminders",
        "used": 2,
        "limit": 2,
        "upgrade_available": False,
    }

    # Recipient marks 1 reminder Completed -> frees a slot for creator
    complete_resp = await client.put(
        f"/reminders/{r1_id}",
        json={"status": "Completed"},
        headers=friend_headers,
    )
    assert complete_resp.status_code == 200

    limits_after_complete = await client.get("/reminders/limits", headers=auth_headers)
    assert limits_after_complete.status_code == 200
    assert limits_after_complete.json() == {
        "tier": "free",
        "active_reminders_used": 1,
        "active_reminders_limit": 2,
        "total_reminders_created": 2,
        "upgrade_available": False,
    }

    # Creator can now create a new reminder
    r4 = await client.post(
        "/reminders/",
        json=_reminder_payload(friend.id, "Reminder 4"),
        headers=auth_headers,
    )
    assert r4.status_code == 200

    final_limits = await client.get("/reminders/limits", headers=auth_headers)
    assert final_limits.status_code == 200
    assert final_limits.json() == {
        "tier": "free",
        "active_reminders_used": 2,
        "active_reminders_limit": 2,
        "total_reminders_created": 3,
        "upgrade_available": False,
    }


async def test_deleting_active_reminder_frees_slot(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
    monkeypatch,
):
    monkeypatch.setattr(settings, "FREE_MAX_ACTIVE_REMINDERS", 2)

    friend = await _create_user(session, "friend2@example.com", "friend2", "Friend Two")
    await _make_accepted_friends(session, test_user, friend)

    r1 = await client.post(
        "/reminders/",
        json=_reminder_payload(friend.id, "Delete Target"),
        headers=auth_headers,
    )
    assert r1.status_code == 200
    r1_id = r1.json()["id"]

    r2 = await client.post(
        "/reminders/",
        json=_reminder_payload(friend.id, "Keep Me"),
        headers=auth_headers,
    )
    assert r2.status_code == 200

    delete_resp = await client.delete(f"/reminders/{r1_id}", headers=auth_headers)
    assert delete_resp.status_code == 200

    limits_after_delete = await client.get("/reminders/limits", headers=auth_headers)
    assert limits_after_delete.status_code == 200
    assert limits_after_delete.json()["active_reminders_used"] == 1
    assert limits_after_delete.json()["total_reminders_created"] == 1

    r3 = await client.post(
        "/reminders/",
        json=_reminder_payload(friend.id, "Replacement"),
        headers=auth_headers,
    )
    assert r3.status_code == 200


async def test_friend_can_send_reminder_to_capped_user(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
    monkeypatch,
):
    monkeypatch.setattr(settings, "FREE_MAX_ACTIVE_REMINDERS", 2)

    friend = await _create_user(session, "friend3@example.com", "friend3", "Friend Three")
    friend_headers = _auth_headers_for(friend)
    await _make_accepted_friends(session, test_user, friend)

    for idx in range(2):
        resp = await client.post(
            "/reminders/",
            json=_reminder_payload(friend.id, f"Outgoing {idx}"),
            headers=auth_headers,
        )
        assert resp.status_code == 200

    # Friend sending a reminder TO the capped user succeeds
    incoming_resp = await client.post(
        "/reminders/",
        json=_reminder_payload(test_user.id, "Incoming to capped user"),
        headers=friend_headers,
    )
    assert incoming_resp.status_code == 200

    capped_limits = await client.get("/reminders/limits", headers=auth_headers)
    assert capped_limits.status_code == 200
    assert capped_limits.json()["active_reminders_used"] == 2

    friend_limits = await client.get("/reminders/limits", headers=friend_headers)
    assert friend_limits.status_code == 200
    assert friend_limits.json()["active_reminders_used"] == 1


async def test_friend_invitations_have_no_cap(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    monkeypatch,
):
    monkeypatch.setattr(settings, "FREE_MAX_ACTIVE_REMINDERS", 2)

    for idx in range(4):
        target = await _create_user(
            session, f"invitee{idx}@example.com", f"invitee{idx}", f"Invitee {idx}"
        )
        resp = await client.post(
            "/friends/invitations",
            json={"friend_email_or_username": target.email},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "Pending"

    inv_resp = await client.get("/friends/invitations", headers=auth_headers)
    assert inv_resp.status_code == 200
    assert len(inv_resp.json()["outgoing"]) == 4
    assert "limits" not in inv_resp.json()

    removed_limits = await client.get("/friends/limits", headers=auth_headers)
    assert removed_limits.status_code in (404, 405)


async def test_init_db_creates_composite_indexes_idempotently(monkeypatch):
    sqlite_engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        echo=False,
        future=True,
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(core_database, "engine", sqlite_engine)
    try:
        await core_database.init_db()
        await core_database.init_db()

        async with sqlite_engine.connect() as conn:
            friendship_res = await conn.execute(text("PRAGMA index_list('friendship')"))
            friendship_indexes = {row[1] for row in friendship_res.fetchall()}

            reminder_res = await conn.execute(text("PRAGMA index_list('reminder')"))
            reminder_indexes = {row[1] for row in reminder_res.fetchall()}

        assert "ix_friendship_user_status_created" in friendship_indexes
        assert "ix_friendship_friend_status_created" in friendship_indexes
        assert "ix_reminder_creator_status_due" in reminder_indexes
        assert "ix_reminder_recipient_status_due" in reminder_indexes
    finally:
        await sqlite_engine.dispose()
