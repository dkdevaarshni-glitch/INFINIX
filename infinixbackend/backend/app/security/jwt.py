"""JWT creation and verification."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import jwt

from app.config import get_settings
from app.exceptions import UnauthorizedError
from app.utils.datetime_utils import utc_now


def create_access_token(user_id: int, role: str, expires_minutes: int | None = None) -> str:
    """Create a signed HS256 JWT containing user_id, role, iat, and exp."""
    settings = get_settings()
    ttl = expires_minutes if expires_minutes is not None else settings.ACCESS_TOKEN_EXPIRE_MINUTES
    now = utc_now()
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "user_id": user_id,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a JWT access token."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["sub", "user_id", "role", "exp"]},
        )
        return payload
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Authentication token has expired.") from exc
    except jwt.PyJWTError as exc:
        raise UnauthorizedError("Invalid authentication token.") from exc
