import base64
import binascii
import re
from typing import Optional

from pydantic import BaseModel, field_validator

MAX_PROFILE_PICTURE_BYTES = 200 * 1024  # 204,800 bytes (200 KB)

_DATA_URI_RE = re.compile(r"data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)")


class Token(BaseModel):
    access_token: str
    token_type: str

class TokenPayload(BaseModel):
    sub: int | None = None

class GoogleLogin(BaseModel):
    id_token: str

class DeviceTokenRequest(BaseModel):
    token: str


class ProfilePictureUpdate(BaseModel):
    """Request schema for updating or clearing a user's profile picture Data URI."""

    picture: Optional[str] = None

    @field_validator("picture")
    @classmethod
    def validate_picture(cls, v: Optional[str]) -> Optional[str]:
        """Validate that a non-null picture is a safe, bounded image Data URI."""
        if v is None:
            return None

        if len(v.encode("utf-8")) > MAX_PROFILE_PICTURE_BYTES:
            raise ValueError(
                f"Profile picture exceeds maximum size of {MAX_PROFILE_PICTURE_BYTES} bytes."
            )

        match = _DATA_URI_RE.fullmatch(v)
        if not match:
            raise ValueError(
                "Profile picture must be a valid base64 Data URI for jpeg, png, or webp."
            )

        mime_subtype, b64_payload = match.groups()
        try:
            raw_bytes = base64.b64decode(b64_payload, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Profile picture contains invalid base64 data.") from exc

        if not raw_bytes:
            raise ValueError("Profile picture payload cannot be empty.")

        magic_valid = (
            (mime_subtype == "jpeg" and raw_bytes.startswith(b"\xff\xd8\xff"))
            or (mime_subtype == "png" and raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
            or (
                mime_subtype == "webp"
                and len(raw_bytes) >= 12
                and raw_bytes[:4] == b"RIFF"
                and raw_bytes[8:12] == b"WEBP"
            )
        )
        if not magic_valid:
            raise ValueError(
                f"Profile picture bytes do not match declared image/{mime_subtype} format."
            )

        return v
