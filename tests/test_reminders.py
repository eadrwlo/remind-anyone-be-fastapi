from httpx import AsyncClient
from datetime import datetime, timedelta
from app.auth import models as auth_models
from app.core import security
from app.friends import models as friend_models
from app.reminders import models as reminder_models
from sqlalchemy.ext.asyncio import AsyncSession


def _auth_headers_for(user: auth_models.User) -> dict:
    token = security.create_access_token(subject=user.id)
    return {"Authorization": f"Bearer {token}"}

async def test_create_reminder(client: AsyncClient, auth_headers: dict, session: AsyncSession, test_user: auth_models.User):
    friend = auth_models.User(email="friend3@example.com", username="friend3", full_name="Friend 3")
    session.add(friend)
    await session.commit()
    await session.refresh(friend)
    
    # Establish friendship
    f1 = friend_models.Friendship(user_id=test_user.id, friend_id=friend.id)
    f2 = friend_models.Friendship(user_id=friend.id, friend_id=test_user.id)
    session.add(f1)
    session.add(f2)
    await session.commit()
    
    deadline = datetime.utcnow() + timedelta(days=1)
    response = await client.post(
        "/reminders/",
        json={
            "title": "Buy milk",
            "due_date": deadline.isoformat(),
            "recipient_id": friend.id
        },
        headers=auth_headers
    )
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Buy milk"
    assert data["status"] == "Created"

async def test_list_reminders(client: AsyncClient, auth_headers: dict):
    response = await client.get("/reminders/", headers=auth_headers)
    assert response.status_code == 200
    assert isinstance(response.json(), list)

async def test_update_reminder(client: AsyncClient, auth_headers: dict, session: AsyncSession, test_user: auth_models.User):
    # Setup reminder
    reminder = reminder_models.Reminder(
        title="Old",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=test_user.id # Send to self for easy test or mock recipient
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)
    
    response = await client.put(
        f"/reminders/{reminder.id}",
        json={"title": "New Title"},
        headers=auth_headers
    )
    assert response.status_code == 200
    assert response.json()["title"] == "New Title"

async def test_delete_reminder(client: AsyncClient, auth_headers: dict, session: AsyncSession, test_user: auth_models.User):
    reminder = reminder_models.Reminder(
        title="To Delete",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=test_user.id
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)
    
    response = await client.delete(f"/reminders/{reminder.id}", headers=auth_headers)
    assert response.status_code == 200
    
    # Verify deletion
    r = await session.get(reminder_models.Reminder, reminder.id)
    assert r is None


async def test_reminders_include_creator_and_recipient_summaries(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    test_user.picture = "https://example.com/creator.jpg"
    recipient = auth_models.User(
        email="recipient_pic@example.com",
        username="recipient_pic",
        full_name="Recipient Pic",
        picture="https://example.com/recipient.jpg",
    )
    session.add(test_user)
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    f1 = friend_models.Friendship(user_id=test_user.id, friend_id=recipient.id)
    f2 = friend_models.Friendship(user_id=recipient.id, friend_id=test_user.id)
    session.add(f1)
    session.add(f2)
    await session.commit()

    expected_creator = {
        "id": test_user.id,
        "username": test_user.username,
        "full_name": test_user.full_name,
        "picture": "https://example.com/creator.jpg",
    }
    expected_recipient = {
        "id": recipient.id,
        "username": recipient.username,
        "full_name": recipient.full_name,
        "picture": "https://example.com/recipient.jpg",
    }

    # POST /reminders/
    create_resp = await client.post(
        "/reminders/",
        json={
            "title": "Enriched Reminder",
            "due_date": (datetime.utcnow() + timedelta(days=1)).isoformat(),
            "recipient_id": recipient.id,
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 200
    created_data = create_resp.json()
    assert created_data["creator"] == expected_creator
    assert created_data["recipient"] == expected_recipient

    # GET /reminders/
    list_resp = await client.get("/reminders/", headers=auth_headers)
    assert list_resp.status_code == 200
    items = list_resp.json()
    matched = [item for item in items if item["id"] == created_data["id"]]
    assert len(matched) == 1
    assert matched[0]["creator"] == expected_creator
    assert matched[0]["recipient"] == expected_recipient

    # PUT /reminders/{id}
    update_resp = await client.put(
        f"/reminders/{created_data['id']}",
        json={"title": "Updated Enriched Reminder"},
        headers=auth_headers,
    )
    assert update_resp.status_code == 200
    updated_data = update_resp.json()
    assert updated_data["creator"] == expected_creator
    assert updated_data["recipient"] == expected_recipient


async def test_creator_can_delete_created_and_completed_reminders(
    client: AsyncClient,
    auth_headers: dict,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = auth_models.User(
        email="rec_creator_del@example.com",
        username="rec_creator_del",
        full_name="Rec Creator Del",
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    created_reminder = reminder_models.Reminder(
        title="Created By Me",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=recipient.id,
        status=reminder_models.ReminderStatus.Created,
    )
    completed_reminder = reminder_models.Reminder(
        title="Completed By Recipient",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=recipient.id,
        status=reminder_models.ReminderStatus.Completed,
    )
    session.add(created_reminder)
    session.add(completed_reminder)
    await session.commit()
    await session.refresh(created_reminder)
    await session.refresh(completed_reminder)

    resp_created = await client.delete(
        f"/reminders/{created_reminder.id}", headers=auth_headers
    )
    assert resp_created.status_code == 200
    assert await session.get(reminder_models.Reminder, created_reminder.id) is None

    resp_completed = await client.delete(
        f"/reminders/{completed_reminder.id}", headers=auth_headers
    )
    assert resp_completed.status_code == 200
    assert await session.get(reminder_models.Reminder, completed_reminder.id) is None


async def test_recipient_can_delete_completed_reminder(
    client: AsyncClient,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = auth_models.User(
        email="rec_archive@example.com",
        username="rec_archive",
        full_name="Rec Archive",
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    reminder = reminder_models.Reminder(
        title="Done Task",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=recipient.id,
        status=reminder_models.ReminderStatus.Completed,
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)

    response = await client.delete(
        f"/reminders/{reminder.id}",
        headers=_auth_headers_for(recipient),
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert await session.get(reminder_models.Reminder, reminder.id) is None


async def test_recipient_cannot_delete_created_reminder(
    client: AsyncClient,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = auth_models.User(
        email="rec_no_del@example.com",
        username="rec_no_del",
        full_name="Rec No Del",
    )
    session.add(recipient)
    await session.commit()
    await session.refresh(recipient)

    reminder = reminder_models.Reminder(
        title="Pending Task",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=recipient.id,
        status=reminder_models.ReminderStatus.Created,
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)

    response = await client.delete(
        f"/reminders/{reminder.id}",
        headers=_auth_headers_for(recipient),
    )
    assert response.status_code == 403
    assert await session.get(reminder_models.Reminder, reminder.id) is not None


async def test_unrelated_user_cannot_delete_reminder(
    client: AsyncClient,
    session: AsyncSession,
    test_user: auth_models.User,
):
    recipient = auth_models.User(
        email="rec_third@example.com",
        username="rec_third",
        full_name="Rec Third",
    )
    outsider = auth_models.User(
        email="outsider@example.com",
        username="outsider",
        full_name="Outsider",
    )
    session.add(recipient)
    session.add(outsider)
    await session.commit()
    await session.refresh(recipient)
    await session.refresh(outsider)

    created_reminder = reminder_models.Reminder(
        title="Created Task",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=recipient.id,
        status=reminder_models.ReminderStatus.Created,
    )
    completed_reminder = reminder_models.Reminder(
        title="Completed Task",
        due_date=datetime.utcnow(),
        creator_id=test_user.id,
        recipient_id=recipient.id,
        status=reminder_models.ReminderStatus.Completed,
    )
    session.add(created_reminder)
    session.add(completed_reminder)
    await session.commit()
    await session.refresh(created_reminder)
    await session.refresh(completed_reminder)

    outsider_headers = _auth_headers_for(outsider)

    resp_created = await client.delete(
        f"/reminders/{created_reminder.id}", headers=outsider_headers
    )
    assert resp_created.status_code == 403
    assert await session.get(reminder_models.Reminder, created_reminder.id) is not None

    resp_completed = await client.delete(
        f"/reminders/{completed_reminder.id}", headers=outsider_headers
    )
    assert resp_completed.status_code == 403
    assert await session.get(reminder_models.Reminder, completed_reminder.id) is not None
