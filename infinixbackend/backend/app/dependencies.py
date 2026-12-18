"""FastAPI request dependencies for DB connections, auth, and RBAC."""

from __future__ import annotations

import sqlite3
from typing import Iterator

from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.db import get_connection
from app.exceptions import UnauthorizedError, ValidationAppError
from app.security.jwt import decode_access_token
from app.security.rbac import AuthenticatedUser, build_role_checker

bearer_scheme = HTTPBearer(auto_error=False)


def get_db() -> Iterator[sqlite3.Connection]:
    """Yield a SQLite WAL connection per request and ensure closure."""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    conn: sqlite3.Connection = Depends(get_db),
) -> AuthenticatedUser:
    """Validate Bearer JWT and load active user from database."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise UnauthorizedError("Missing or malformed Authorization header.")

    payload = decode_access_token(credentials.credentials)
    user_id = payload.get("user_id")
    token_role = payload.get("role")
    if not isinstance(user_id, int) or not isinstance(token_role, str):
        raise UnauthorizedError("Invalid token payload.")

    row = conn.execute(
        """
        SELECT id, name, email, role, is_active, reliability_score
        FROM users
        WHERE id = ?
        """,
        (user_id,),
    ).fetchone()
    if row is None:
        raise UnauthorizedError("User account not found.")
    if not bool(row["is_active"]):
        raise UnauthorizedError("User account is inactive.")
    if row["role"] != token_role:
        raise UnauthorizedError("Token role mismatch.")

    return AuthenticatedUser(
        id=int(row["id"]),
        name=str(row["name"]),
        email=str(row["email"]),
        role=str(row["role"]),
        is_active=bool(row["is_active"]),
        reliability_score=float(row["reliability_score"]),
    )


def require_roles(*roles: str):
    """Create a FastAPI dependency requiring one of the given roles."""
    return build_role_checker(get_current_user, *roles)


def require_idempotency_key(
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> str:
    """Extract and validate a non-empty Idempotency-Key header."""
    if idempotency_key is None or not idempotency_key.strip():
        raise ValidationAppError("Idempotency-Key header is required.")
    cleaned = idempotency_key.strip()
    if len(cleaned) > 128:
        raise ValidationAppError("Idempotency-Key must be at most 128 characters.")
    return cleaned
