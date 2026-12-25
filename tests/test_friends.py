from datetime import datetime, timedelta, timezone
from httpx import AsyncClient
from sqlmodel import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import models as auth_models
from app.core import security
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


async def test_add_friend_legacy_endpoint_creates_pending_invitation(
    client: AsyncClient, auth_headers: dict, session: AsyncSession
):
    await _create_user(session, "friend@example.com", "friend", "Friend")

    response = await client.post(
        "/friends/",
        json={"friend_email_or_username": "friend@example.com"},
        headers=auth_headers,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "Pending"
    assert data["user"]["email"] == "friend@example.com"


async def test_invite_appears_in_outgoing_and_incoming_not_friends_list(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = await _create_user(
        session, "invited@example.com", "invited_user", "Invited User"
    )
    rec_headers = _auth_headers_for(recipient)

    resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": "invited_user"},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "Pending"
    assert body["user"]["id"] == recipient.id
    assert body["created_at"]

    # Sender sees it in outgoing only
    sender_inv = await client.get("/friends/invitations", headers=auth_headers)
    assert sender_inv.status_code == 200
    assert sender_inv.json()["incoming"] == []
    assert [i["user"]["id"] for i in sender_inv.json()["outgoing"]] == [recipient.id]

    # Recipient sees it in incoming only
    rec_inv = await client.get("/friends/invitations", headers=rec_headers)
    assert rec_inv.status_code == 200
    assert [i["user"]["id"] for i in rec_inv.json()["incoming"]] == [test_user.id]
    assert rec_inv.json()["outgoing"] == []

    # Neither user sees the other in GET /friends/
    assert (await client.get("/friends/", headers=auth_headers)).json() == []
    assert (await client.get("/friends/", headers=rec_headers)).json() == []


async def test_invite_validation_errors_409_400_404(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = await _create_user(
        session, "dup@example.com", "dup_user", "Dup User"
    )

    # Self invite -> 400
    self_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": test_user.email},
        headers=auth_headers,
    )
    assert self_resp.status_code == 400

    # Nonexistent -> 404
    missing_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": "nobody@example.com"},
        headers=auth_headers,
    )
    assert missing_resp.status_code == 404

    # First invite succeeds
    first_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": recipient.email},
        headers=auth_headers,
    )
    assert first_resp.status_code == 200

    # Duplicate invite -> 409
    dup_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": recipient.username},
        headers=auth_headers,
    )
    assert dup_resp.status_code == 409


async def test_accept_invitation_single_row_in_db_and_bidirectional_visibility(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = await _create_user(
        session, "accept_me@example.com", "accept_me", "Accept Me"
    )
    rec_headers = _auth_headers_for(recipient)

    await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": recipient.email},
        headers=auth_headers,
    )

    # Sender cannot accept their own outgoing invite -> 404
    wrong_accept = await client.post(
        f"/friends/invitations/{recipient.id}/accept",
        headers=auth_headers,
    )
    assert wrong_accept.status_code == 404

    # Recipient accepts
    accept_resp = await client.post(
        f"/friends/invitations/{test_user.id}/accept",
        headers=rec_headers,
    )
    assert accept_resp.status_code == 200
    assert accept_resp.json()["status"] == "Accepted"
    assert accept_resp.json()["user"]["id"] == test_user.id

    # Verify exactly 1 row exists in DB (no mirror row!)
    rows_result = await session.execute(select(friend_models.Friendship))
    rows = list(rows_result.scalars().all())
    assert len(rows) == 1
    assert rows[0].user_id == test_user.id
    assert rows[0].friend_id == recipient.id
    assert rows[0].status == friend_models.FriendshipStatus.Accepted
    assert rows[0].removed_by is None

    # Both users see each other in GET /friends/
    sender_friends = (await client.get("/friends/", headers=auth_headers)).json()
    rec_friends = (await client.get("/friends/", headers=rec_headers)).json()
    assert [u["id"] for u in sender_friends] == [recipient.id]
    assert [u["id"] for u in rec_friends] == [test_user.id]

    # Re-inviting already-accepted friend -> 400
    reinvite_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": recipient.email},
        headers=auth_headers,
    )
    assert reinvite_resp.status_code == 400


async def test_legacy_two_row_accepted_friendship_deduplicated_in_list(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    friend = await _create_user(
        session, "friend2@example.com", "friend2", "Friend 2"
    )

    f1 = friend_models.Friendship(user_id=test_user.id, friend_id=friend.id)
    f2 = friend_models.Friendship(user_id=friend.id, friend_id=test_user.id)
    session.add(f1)
    session.add(f2)
    await session.commit()

    response = await client.get("/friends/", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["email"] == "friend2@example.com"


async def test_decline_invitation_deletes_row_and_allows_reinvite(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = await _create_user(
        session, "decline@example.com", "decline_user", "Decline User"
    )
    rec_headers = _auth_headers_for(recipient)

    await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": recipient.email},
        headers=auth_headers,
    )

    decline_resp = await client.post(
        f"/friends/invitations/{test_user.id}/decline",
        headers=rec_headers,
    )
    assert decline_resp.status_code == 200
    assert decline_resp.json() == {"ok": True}

    rows_result = await session.execute(select(friend_models.Friendship))
    assert list(rows_result.scalars().all()) == []

    # Re-inviting after decline works cleanly
    reinvite_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": recipient.email},
        headers=auth_headers,
    )
    assert reinvite_resp.status_code == 200
    assert reinvite_resp.json()["status"] == "Pending"


async def test_cancel_outgoing_invitation_deletes_row(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = await _create_user(
        session, "cancel@example.com", "cancel_user", "Cancel User"
    )
    rec_headers = _auth_headers_for(recipient)

    await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": recipient.email},
        headers=auth_headers,
    )

    # Recipient cannot cancel sender's outgoing invite -> 404
    wrong_cancel = await client.delete(
        f"/friends/invitations/{test_user.id}",
        headers=rec_headers,
    )
    assert wrong_cancel.status_code == 404

    cancel_resp = await client.delete(
        f"/friends/invitations/{recipient.id}",
        headers=auth_headers,
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json() == {"ok": True}

    inv_resp = await client.get("/friends/invitations", headers=auth_headers)
    inv_data = inv_resp.json()
    assert inv_data["incoming"] == []
    assert inv_data["outgoing"] == []
    assert inv_data["limits"]["pending_outgoing_used"] == 0


async def test_mutual_invite_auto_accepts(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    other = await _create_user(
        session, "mutual@example.com", "mutual_user", "Mutual User"
    )
    other_headers = _auth_headers_for(other)

    first_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": other.email},
        headers=auth_headers,
    )
    assert first_resp.status_code == 200
    assert first_resp.json()["status"] == "Pending"

    second_resp = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": test_user.email},
        headers=other_headers,
    )
    assert second_resp.status_code == 200
    assert second_resp.json()["status"] == "Accepted"
    assert second_resp.json()["user"]["id"] == test_user.id

    rows_result = await session.execute(select(friend_models.Friendship))
    rows = list(rows_result.scalars().all())
    assert len(rows) == 1
    assert rows[0].status == friend_models.FriendshipStatus.Accepted

    assert [u["id"] for u in (await client.get("/friends/", headers=auth_headers)).json()] == [other.id]
    assert [u["id"] for u in (await client.get("/friends/", headers=other_headers)).json()] == [test_user.id]


async def test_remove_friend_blocks_reminders_and_allows_reinvite(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    friend = await _create_user(
        session, "remove_me@example.com", "remove_me", "Remove Me"
    )
    friend_headers = _auth_headers_for(friend)

    await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": friend.email},
        headers=auth_headers,
    )
    await client.post(
        f"/friends/invitations/{test_user.id}/accept",
        headers=friend_headers,
    )

    # Both can send reminders while Accepted (even with 1 row in DB)
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    rem1 = await client.post(
        "/reminders/",
        json={"title": "From A to B", "due_date": due, "recipient_id": friend.id},
        headers=auth_headers,
    )
    assert rem1.status_code == 200
    rem2 = await client.post(
        "/reminders/",
        json={"title": "From B to A", "due_date": due, "recipient_id": test_user.id},
        headers=friend_headers,
    )
    assert rem2.status_code == 200

    # Recipient removes test_user
    del_resp = await client.delete(
        f"/friends/{test_user.id}",
        headers=friend_headers,
    )
    assert del_resp.status_code == 200
    assert del_resp.json() == {"ok": True}

    # Verify DB state: Removed & removed_by == friend.id
    rows_result = await session.execute(select(friend_models.Friendship))
    rows = list(rows_result.scalars().all())
    assert len(rows) == 1
    assert rows[0].status == friend_models.FriendshipStatus.Removed
    assert rows[0].removed_by == friend.id

    # Neither sees the other in GET /friends/
    assert (await client.get("/friends/", headers=auth_headers)).json() == []
    assert (await client.get("/friends/", headers=friend_headers)).json() == []

    # Removing again returns 404
    del_again = await client.delete(
        f"/friends/{friend.id}",
        headers=auth_headers,
    )
    assert del_again.status_code == 404

    # Cannot send reminders after removal -> 400
    blocked_rem = await client.post(
        "/reminders/",
        json={"title": "Blocked", "due_date": due, "recipient_id": friend.id},
        headers=auth_headers,
    )
    assert blocked_rem.status_code == 400

    # Re-inviting later (by either user, e.g., friend invites test_user) works cleanly
    reinvite = await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": test_user.username},
        headers=friend_headers,
    )
    assert reinvite.status_code == 200
    assert reinvite.json()["status"] == "Pending"


async def test_cannot_send_reminder_to_pending_invitation(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    pending_user = await _create_user(
        session, "pending_rem@example.com", "pending_rem", "Pending Rem"
    )
    pending_headers = _auth_headers_for(pending_user)

    await client.post(
        "/friends/invitations",
        json={"friend_email_or_username": pending_user.email},
        headers=auth_headers,
    )

    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    sender_attempt = await client.post(
        "/reminders/",
        json={"title": "Too soon", "due_date": due, "recipient_id": pending_user.id},
        headers=auth_headers,
    )
    assert sender_attempt.status_code == 400

    recipient_attempt = await client.post(
        "/reminders/",
        json={"title": "Also too soon", "due_date": due, "recipient_id": test_user.id},
        headers=pending_headers,
    )
    assert recipient_attempt.status_code == 400
