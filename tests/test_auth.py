import base64
from datetime import datetime, timedelta, timezone
import pytest
from httpx import AsyncClient
from jose import jwt

from app.auth.schemas import MAX_PROFILE_PICTURE_BYTES
from app.core import security
from app.core.config import settings


def _make_data_uri(mime_subtype: str, raw_bytes: bytes) -> str:
    encoded = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:image/{mime_subtype};base64,{encoded}"


VALID_JPEG_URI = _make_data_uri("jpeg", b"\xff\xd8\xff\xe0" + b"jpeg-data")
VALID_PNG_URI = _make_data_uri("png", b"\x89PNG\r\n\x1a\n" + b"png-data")
VALID_WEBP_URI = _make_data_uri("webp", b"RIFF\x00\x00\x00\x00WEBP" + b"webp-data")


async def test_login_success(client: AsyncClient):
    response = await client.post("/auth/login", json={"id_token": "test-token"})
    assert response.status_code == 200
    assert "access_token" in response.json()
    assert response.json()["token_type"] == "bearer"


async def test_login_fail(client: AsyncClient):
    response = await client.post("/auth/login", json={"id_token": "invalid"})
    assert response.status_code == 400


@pytest.mark.parametrize(
    "picture_uri",
    [VALID_JPEG_URI, VALID_PNG_URI, VALID_WEBP_URI],
)
async def test_update_profile_picture_valid_formats(
    client: AsyncClient,
    auth_headers: dict[str, str],
    picture_uri: str,
):
    response = await client.put(
        "/auth/me/picture",
        json={"picture": picture_uri},
        headers=auth_headers,
    )
    assert response.status_code == 200
    assert response.json()["picture"] == picture_uri

    me_response = await client.get("/auth/me", headers=auth_headers)
    assert me_response.status_code == 200
    assert me_response.json()["picture"] == picture_uri


async def test_update_profile_picture_clear_with_null(
    client: AsyncClient,
    auth_headers: dict[str, str],
):
    set_response = await client.put(
        "/auth/me/picture",
        json={"picture": VALID_JPEG_URI},
        headers=auth_headers,
    )
    assert set_response.status_code == 200
    assert set_response.json()["picture"] == VALID_JPEG_URI

    clear_response = await client.put(
        "/auth/me/picture",
        json={"picture": None},
        headers=auth_headers,
    )
    assert clear_response.status_code == 200
    assert clear_response.json()["picture"] is None

    me_response = await client.get("/auth/me", headers=auth_headers)
    assert me_response.status_code == 200
    assert me_response.json()["picture"] is None


async def test_delete_profile_picture_idempotent(
    client: AsyncClient,
    auth_headers: dict[str, str],
):
    set_response = await client.put(
        "/auth/me/picture",
        json={"picture": VALID_PNG_URI},
        headers=auth_headers,
    )
    assert set_response.status_code == 200

    first_delete = await client.delete("/auth/me/picture", headers=auth_headers)
    assert first_delete.status_code == 200
    assert first_delete.json()["picture"] is None

    second_delete = await client.delete("/auth/me/picture", headers=auth_headers)
    assert second_delete.status_code == 200
    assert second_delete.json()["picture"] is None

    me_response = await client.get("/auth/me", headers=auth_headers)
    assert me_response.status_code == 200
    assert me_response.json()["picture"] is None


async def test_update_profile_picture_exceeds_max_size(
    client: AsyncClient,
    auth_headers: dict[str, str],
):
    oversized_uri = _make_data_uri("jpeg", b"\xff\xd8\xff" + b"a" * 160_000)
    assert len(oversized_uri.encode("utf-8")) > MAX_PROFILE_PICTURE_BYTES

    response = await client.put(
        "/auth/me/picture",
        json={"picture": oversized_uri},
        headers=auth_headers,
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "invalid_uri",
    [
        _make_data_uri("svg+xml", b"<svg></svg>"),
        "javascript:alert(1)",
        "https://example.com/a.jpg",
        "",
        "data:image/jpeg;base64,abc",
        _make_data_uri("jpeg", b"<script>alert(1)</script>"),
    ],
)
async def test_update_profile_picture_rejects_invalid_uris(
    client: AsyncClient,
    auth_headers: dict[str, str],
    invalid_uri: str,
):
    response = await client.put(
        "/auth/me/picture",
        json={"picture": invalid_uri},
        headers=auth_headers,
    )
    assert response.status_code == 422


async def test_profile_picture_endpoints_require_auth(client: AsyncClient):
    put_response = await client.put(
        "/auth/me/picture",
        json={"picture": VALID_JPEG_URI},
    )
    assert put_response.status_code == 401

    delete_response = await client.delete("/auth/me/picture")
    assert delete_response.status_code == 401


def _mock_google_verify(monkeypatch: pytest.MonkeyPatch, claims: dict) -> None:
    monkeypatch.setattr(
        "app.auth.router.id_token.verify_oauth2_token",
        lambda *_args, **_kwargs: claims,
    )


async def test_google_login_sets_picture_for_new_user(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    picture_url = "https://lh3.googleusercontent.com/a/new-user-photo"
    _mock_google_verify(
        monkeypatch,
        {
            "email": "newgoogle@example.com",
            "name": "New Google User",
            "picture": f"  {picture_url}  ",
        },
    )

    login_response = await client.post("/auth/login", json={"id_token": "google-token"})
    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    me_response = await client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_response.status_code == 200
    assert me_response.json()["picture"] == picture_url


async def test_google_login_backfills_picture_for_existing_user_without_photo(
    client: AsyncClient,
    test_user,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    assert test_user.picture is None
    picture_url = "https://lh3.googleusercontent.com/a/backfilled-photo"
    _mock_google_verify(
        monkeypatch,
        {
            "email": test_user.email,
            "name": test_user.full_name,
            "picture": picture_url,
        },
    )

    login_response = await client.post("/auth/login", json={"id_token": "google-token"})
    assert login_response.status_code == 200

    me_response = await client.get("/auth/me", headers=auth_headers)
    assert me_response.status_code == 200
    assert me_response.json()["picture"] == picture_url


async def test_google_login_preserves_custom_uploaded_picture(
    client: AsyncClient,
    test_user,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    upload_response = await client.put(
        "/auth/me/picture",
        json={"picture": VALID_JPEG_URI},
        headers=auth_headers,
    )
    assert upload_response.status_code == 200

    _mock_google_verify(
        monkeypatch,
        {
            "email": test_user.email,
            "name": test_user.full_name,
            "picture": "https://lh3.googleusercontent.com/a/should-not-overwrite",
        },
    )

    login_response = await client.post("/auth/login", json={"id_token": "google-token"})
    assert login_response.status_code == 200

    me_response = await client.get("/auth/me", headers=auth_headers)
    assert me_response.status_code == 200
    assert me_response.json()["picture"] == VALID_JPEG_URI


async def test_google_login_without_picture_claim_leaves_null(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_google_verify(
        monkeypatch,
        {
            "email": "nopic@example.com",
            "name": "No Pic User",
        },
    )

    login_response = await client.post("/auth/login", json={"id_token": "google-token"})
    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    me_response = await client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_response.status_code == 200
    assert me_response.json()["picture"] is None


async def test_login_issues_30_day_token(client: AsyncClient):
    assert settings.ACCESS_TOKEN_EXPIRE_MINUTES == 43200
    before = datetime.now(timezone.utc).timestamp()
    response = await client.post("/auth/login", json={"id_token": "test-token"})
    after = datetime.now(timezone.utc).timestamp()

    assert response.status_code == 200
    token = response.json()["access_token"]
    payload = jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=[settings.ALGORITHM],
    )
    expected_lifetime_seconds = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    assert before + expected_lifetime_seconds - 60 <= payload["exp"] <= after + expected_lifetime_seconds + 60


async def test_refresh_token_returns_valid_token(
    client: AsyncClient,
    test_user,
    auth_headers: dict[str, str],
):
    refresh_response = await client.post("/auth/refresh", headers=auth_headers)
    assert refresh_response.status_code == 200
    data = refresh_response.json()
    assert data["token_type"] == "bearer"
    fresh_token = data["access_token"]
    assert isinstance(fresh_token, str) and len(fresh_token) > 0

    me_response = await client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {fresh_token}"},
    )
    assert me_response.status_code == 200
    assert me_response.json()["id"] == test_user.id


async def test_refresh_token_requires_valid_auth(
    client: AsyncClient,
    test_user,
):
    unauth_response = await client.post("/auth/refresh")
    assert unauth_response.status_code == 401

    expired_token = security.create_access_token(
        subject=test_user.id,
        expires_delta=timedelta(minutes=-5),
    )
    expired_response = await client.post(
        "/auth/refresh",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_response.status_code == 401
