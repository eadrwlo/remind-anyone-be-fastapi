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


def test_default_pending_invitation_limit_is_100():
    assert settings.FREE_MAX_PENDING_OUTGOING_INVITATIONS == 100


async def test_pending_outgoing_limit_enforcement_and_cancel_frees_slot(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    monkeypatch,
):
    monkeypatch.setattr(settings, "FREE_MAX_PENDING_OUTGOING_INVITATIONS", 2)

    u1 = await _create_user(session, "u1@example.com", "u1", "User 1")
    u2 = await _create_user(session, "u2@example.com", "u2", "User 2")
    u3 = await _create_user(session, "u3@example.com", "u3", "User 3")
    u4 = await _create_user(session, "u4@example.com", "u4", "User 4")

    # Initial limits
    limits_resp = await client.get("/friends/limits", headers=auth_headers)
    assert limits_resp.status_code == 200
    assert limits_resp.json() == {
        "tier": "free",
        "pending_outgoing_used": 0,
        "pending_outgoing_limit": 2,
        "friends_used": 0,
        "friends_limit": None,
        "upgrade_available": False,
    }

    # 1st and 2nd invitation succeed
    r1 = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": u1.email},
        headers=auth_headers,
    )
    assert r1.status_code == 200

    r2 = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": u2.email},
        headers=auth_headers,
    )
    assert r2.status_code == 200

    inv_resp = await client.get("/friends/invitations", headers=auth_headers)
    assert inv_resp.status_code == 200
    inv_data = inv_resp.json()
    assert len(inv_data["outgoing"]) == 2
    assert inv_data["limits"] == {
        "tier": "free",
        "pending_outgoing_used": 2,
        "pending_outgoing_limit": 2,
        "friends_used": 0,
        "friends_limit": None,
        "upgrade_available": False,
    }

    # 3rd invitation returns 429 with structured detail
    r3 = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": u3.email},
        headers=auth_headers,
    )
    assert r3.status_code == 429
    assert r3.json()["detail"] == {
        "message": "You have reached the limit of 2 pending invitations.",
        "code": "PENDING_INVITATION_LIMIT_REACHED",
        "resource": "pending_outgoing",
        "used": 2,
        "limit": 2,
        "upgrade_available": False,
    }

    # Legacy POST /friends/ also enforces the limit
    r3_legacy = await client.post(
        "/friends/",
        json={"friend_email_or_username": u3.username},
        headers=auth_headers,
    )
    assert r3_legacy.status_code == 429
    assert r3_legacy.json()["detail"]["code"] == "PENDING_INVITATION_LIMIT_REACHED"

    # Cancelling one outgoing invitation frees a slot
    cancel_resp = await client.delete(
        f"/friends/invitations/{u1.id}",
        headers=auth_headers,
    )
    assert cancel_resp.status_code == 200

    limits_after_cancel = await client.get("/friends/limits", headers=auth_headers)
    assert limits_after_cancel.status_code == 200
    assert limits_after_cancel.json()["pending_outgoing_used"] == 1

    # Sending new invitation now succeeds
    r4 = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": u4.email},
        headers=auth_headers,
    )
    assert r4.status_code == 200
    assert r4.json()["status"] == "Pending"

    final_limits = await client.get("/friends/limits", headers=auth_headers)
    assert final_limits.json()["pending_outgoing_used"] == 2


async def test_mutual_auto_accept_succeeds_at_pending_limit(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
    monkeypatch,
):
    monkeypatch.setattr(settings, "FREE_MAX_PENDING_OUTGOING_INVITATIONS", 2)

    u1 = await _create_user(session, "m1@example.com", "m1", "M1")
    u2 = await _create_user(session, "m2@example.com", "m2", "M2")
    incoming_sender = await _create_user(
        session, "incoming@example.com", "incoming_sender", "Incoming Sender"
    )
    incoming_headers = _auth_headers_for(incoming_sender)

    # incoming_sender invites test_user first
    in_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": test_user.email},
        headers=incoming_headers,
    )
    assert in_resp.status_code == 200

    # test_user reaches their outgoing pending limit of 2
    for target in (u1, u2):
        resp = await client.post(
            "/friends/invitations",
            json={"friend_email_or_username": target.email},
            headers=auth_headers,
        )
        assert resp.status_code == 200

    # test_user invites incoming_sender -> mutual auto-accept must STILL succeed!
    mutual_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": incoming_sender.email},
        headers=auth_headers,
    )
    assert mutual_resp.status_code == 200
    assert mutual_resp.json()["status"] == "Accepted"
    assert mutual_resp.json()["user"]["id"] == incoming_sender.id

    # Limits show 2 pending outgoing and 1 accepted friend
    limits_resp = await client.get("/friends/limits", headers=auth_headers)
    assert limits_resp.status_code == 200
    assert limits_resp.json() == {
        "tier": "free",
        "pending_outgoing_used": 2,
        "pending_outgoing_limit": 2,
        "friends_used": 1,
        "friends_limit": None,
        "upgrade_available": False,
    }


async def test_limits_deduplicates_legacy_friends_and_ignores_removed(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
    monkeypatch,
):
    monkeypatch.setattr(settings, "FREE_MAX_PENDING_OUTGOING_INVITATIONS", 5)

    legacy_friend = await _create_user(session, "leg@example.com", "leg", "Legacy")
    normal_friend = await _create_user(session, "norm@example.com", "norm", "Normal")
    removed_user = await _create_user(session, "rem@example.com", "rem", "Removed")
    pending_out = await _create_user(session, "pout@example.com", "pout", "Pending Out")
    pending_in = await _create_user(session, "pin@example.com", "pin", "Pending In")

    # Legacy 2-row accepted friendship -> should count as 1 friend
    session.add(
        friend_models.Friendship(
            user_id=test_user.id,
            friend_id=legacy_friend.id,
            status=friend_models.FriendshipStatus.Accepted,
        )
    )
    session.add(
        friend_models.Friendship(
            user_id=legacy_friend.id,
            friend_id=test_user.id,
            status=friend_models.FriendshipStatus.Accepted,
        )
    )
    # Single-row accepted friendship (reverse direction) -> +1 friend
    session.add(
        friend_models.Friendship(
            user_id=normal_friend.id,
            friend_id=test_user.id,
            status=friend_models.FriendshipStatus.Accepted,
        )
    )
    # Removed row -> should count toward neither friends nor pending
    session.add(
        friend_models.Friendship(
            user_id=test_user.id,
            friend_id=removed_user.id,
            status=friend_models.FriendshipStatus.Removed,
            removed_by=test_user.id,
        )
    )
    # Pending outgoing -> +1 pending_outgoing_used
    session.add(
        friend_models.Friendship(
            user_id=test_user.id,
            friend_id=pending_out.id,
            status=friend_models.FriendshipStatus.Pending,
        )
    )
    # Pending incoming -> should NOT count toward pending_outgoing_used
    session.add(
        friend_models.Friendship(
            user_id=pending_in.id,
            friend_id=test_user.id,
            status=friend_models.FriendshipStatus.Pending,
        )
    )
    await session.commit()

    expected_limits = {
        "tier": "free",
        "pending_outgoing_used": 1,
        "pending_outgoing_limit": 5,
        "friends_used": 2,
        "friends_limit": None,
        "upgrade_available": False,
    }

    limits_resp = await client.get("/friends/limits", headers=auth_headers)
    assert limits_resp.status_code == 200
    assert limits_resp.json() == expected_limits

    inv_resp = await client.get("/friends/invitations", headers=auth_headers)
    assert inv_resp.status_code == 200
    inv_data = inv_resp.json()
    assert len(inv_data["incoming"]) == 1
    assert len(inv_data["outgoing"]) == 1
    assert inv_data["limits"] == expected_limits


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
        # Running twice verifies IF NOT EXISTS idempotency on SQLite
        await core_database.init_db()
        await core_database.init_db()

        async with sqlite_engine.connect() as conn:
            res = await conn.execute(text("PRAGMA index_list('friendship')"))
            index_names = {row[1] for row in res.fetchall()}

        assert "ix_friendship_user_status_created" in index_names
        assert "ix_friendship_friend_status_created" in index_names
    finally:
        await sqlite_engine.dispose()
