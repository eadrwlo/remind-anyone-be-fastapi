from datetime import datetime, timezone
from httpx import AsyncClient, Response
from unittest.mock import MagicMock, patch
from app.auth.models import User
from app.friends.models import Friendship
from app.reminders.models import Reminder, ReminderStatus, Severity


def _make_mock_httpx_client(side_effect=None):
    mock_instance = MagicMock()
    mock_instance.__aenter__.return_value = mock_instance
    mock_instance.__aexit__.return_value = None

    if side_effect is None:
        async def async_post(*args, **kwargs):
            return Response(200, json={"data": {"status": "ok"}})

        mock_instance.post.side_effect = async_post
    else:
        mock_instance.post.side_effect = side_effect

    return mock_instance


async def test_update_device_token(client: AsyncClient, session, auth_headers, test_user):
    response = await client.put(
        "/auth/me/device-token",
        headers=auth_headers,
        json={"token": "ExponentPushToken[xxxxxxxxxxxxxxxxxxxxxx]"}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["expo_push_token"] == "ExponentPushToken[xxxxxxxxxxxxxxxxxxxxxx]"

    # Verify in DB
    await session.refresh(test_user)
    assert test_user.expo_push_token == "ExponentPushToken[xxxxxxxxxxxxxxxxxxxxxx]"


async def test_create_reminder_sends_notification(
    client: AsyncClient,
    session,
    auth_headers,
    test_user
):
    # Setup: Create a second user (recipient)
    recipient = User(
        email="friend@example.com",
        username="friend",
        full_name="Friend User",
        expo_push_token="ExponentPushToken[recipient_token]"
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    friendship = Friendship(user_id=test_user.id, friend_id=recipient.id)
    session.add(friendship)
    await session.commit()

    with patch("httpx.AsyncClient") as MockClient:
        mock_instance = _make_mock_httpx_client()
        MockClient.return_value = mock_instance

        response = await client.post(
            "/reminders/",
            headers=auth_headers,
            json={
                "title": "Test Push",
                "description": "With dinner",
                "due_date": "2024-01-01T12:00:00Z",
                "recipient_id": recipient.id,
                "severity": "Medium"
            }
        )
        assert response.status_code == 200
        created = response.json()

        mock_instance.post.assert_called_once()
        call_args = mock_instance.post.call_args
        assert call_args[0][0] == "https://exp.host/--/api/v2/push/send"
        payload = call_args[1]["json"]

        # High-priority headless data-only push (no top-level title/body/sound)
        assert payload["to"] == "ExponentPushToken[recipient_token]"
        assert payload["priority"] == "high"
        assert "title" not in payload
        assert "body" not in payload
        assert "sound" not in payload

        assert payload["data"] == {
            "type": "reminder_created",
            "reminderId": created["id"],
            "title": "Test Push",
            "description": "With dinner",
            "due_date": "2024-01-01T12:00:00Z",
            "severity": "Medium",
            "status": "Created",
            "creator_id": test_user.id,
            "recipient_id": recipient.id,
            "creatorUsername": test_user.username,
        }


async def test_create_reminder_omits_none_description_in_push_data(
    client: AsyncClient,
    session,
    auth_headers,
    test_user
):
    recipient = User(
        email="friend_nodesc@example.com",
        username="friend_nodesc",
        full_name="Friend NoDesc",
        expo_push_token="ExponentPushToken[recipient_nodesc]"
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    session.add(Friendship(user_id=test_user.id, friend_id=recipient.id))
    await session.commit()

    with patch("httpx.AsyncClient") as MockClient:
        mock_instance = _make_mock_httpx_client()
        MockClient.return_value = mock_instance

        response = await client.post(
            "/reminders/",
            headers=auth_headers,
            json={
                "title": "No Description Push",
                "due_date": "2024-01-01T12:00:00Z",
                "recipient_id": recipient.id,
                "severity": "High"
            }
        )
        assert response.status_code == 200
        payload = mock_instance.post.call_args[1]["json"]
        assert "description" not in payload["data"]
        assert payload["data"]["type"] == "reminder_created"
        assert payload["data"]["severity"] == "High"
        assert payload["data"]["creatorUsername"] == test_user.username


async def test_update_reminder_sends_data_only_notification(
    client: AsyncClient,
    session,
    auth_headers,
    test_user
):
    recipient = User(
        email="friend_upd@example.com",
        username="friend_upd",
        full_name="Friend Update",
        expo_push_token="ExponentPushToken[recipient_upd]"
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    reminder = Reminder(
        title="Original Title",
        description="Original Desc",
        due_date=datetime(2026, 12, 20, 18, 0, 0, tzinfo=timezone.utc),
        severity=Severity.Low,
        status=ReminderStatus.Created,
        creator_id=test_user.id,
        recipient_id=recipient.id,
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)

    with patch("httpx.AsyncClient") as MockClient:
        mock_instance = _make_mock_httpx_client()
        MockClient.return_value = mock_instance

        response = await client.put(
            f"/reminders/{reminder.id}",
            headers=auth_headers,
            json={
                "title": "Updated Title",
                "description": "Updated Desc",
                "due_date": "2026-12-20T19:00:00Z",
                "severity": "High",
            }
        )
        assert response.status_code == 200

        mock_instance.post.assert_called_once()
        call_args = mock_instance.post.call_args
        assert call_args[0][0] == "https://exp.host/--/api/v2/push/send"
        payload = call_args[1]["json"]

        assert payload["to"] == "ExponentPushToken[recipient_upd]"
        assert payload["priority"] == "high"
        assert "title" not in payload
        assert "body" not in payload
        assert "sound" not in payload

        assert payload["data"] == {
            "type": "reminder_updated",
            "reminderId": reminder.id,
            "title": "Updated Title",
            "description": "Updated Desc",
            "due_date": "2026-12-20T19:00:00Z",
            "severity": "High",
            "status": "Created",
            "creator_id": test_user.id,
            "recipient_id": recipient.id,
        }


async def test_delete_reminder_sends_data_only_notification(
    client: AsyncClient,
    session,
    auth_headers,
    test_user
):
    recipient = User(
        email="friend_del@example.com",
        username="friend_del",
        full_name="Friend Delete",
        expo_push_token="ExponentPushToken[recipient_del]"
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    reminder = Reminder(
        title="Delete Me",
        due_date=datetime(2026, 12, 20, 18, 0, 0, tzinfo=timezone.utc),
        severity=Severity.Medium,
        status=ReminderStatus.Created,
        creator_id=test_user.id,
        recipient_id=recipient.id,
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)
    reminder_id = reminder.id

    with patch("httpx.AsyncClient") as MockClient:
        mock_instance = _make_mock_httpx_client()
        MockClient.return_value = mock_instance

        response = await client.delete(
            f"/reminders/{reminder_id}",
            headers=auth_headers,
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True}

        mock_instance.post.assert_called_once()
        call_args = mock_instance.post.call_args
        assert call_args[0][0] == "https://exp.host/--/api/v2/push/send"
        payload = call_args[1]["json"]

        assert payload == {
            "to": "ExponentPushToken[recipient_del]",
            "priority": "high",
            "data": {
                "type": "reminder_deleted",
                "reminderId": reminder_id,
            },
        }
        assert "title" not in payload
        assert "body" not in payload
        assert "sound" not in payload


async def test_push_dispatch_error_is_non_fatal(
    client: AsyncClient,
    session,
    auth_headers,
    test_user
):
    recipient = User(
        email="friend_err@example.com",
        username="friend_err",
        full_name="Friend Error",
        expo_push_token="ExponentPushToken[recipient_err]"
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    session.add(Friendship(user_id=test_user.id, friend_id=recipient.id))
    await session.commit()

    async def failing_post(*args, **kwargs):
        raise RuntimeError("Expo push gateway unavailable")

    with patch("httpx.AsyncClient") as MockClient:
        mock_instance = _make_mock_httpx_client(side_effect=failing_post)
        MockClient.return_value = mock_instance

        response = await client.post(
            "/reminders/",
            headers=auth_headers,
            json={
                "title": "Still Created",
                "due_date": "2026-12-20T18:00:00Z",
                "recipient_id": recipient.id,
                "severity": "Low"
            }
        )
        assert response.status_code == 200
        assert response.json()["title"] == "Still Created"
