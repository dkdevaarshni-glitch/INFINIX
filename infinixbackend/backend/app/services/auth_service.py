"""Authentication service."""

from __future__ import annotations

import sqlite3

from app.exceptions import UnauthorizedError
from app.schemas.auth import LoginResponse, UserSummary
from app.security.jwt import create_access_token
from app.security.password import verify_password


def login_user(conn: sqlite3.Connection, *, email: str, password: str) -> LoginResponse:
    """Authenticate user credentials and issue a signed JWT."""
    normalized_email = email.strip().lower()
    row = conn.execute(
        """
        SELECT id, name, email, password_hash, role, is_active
        FROM users
        WHERE lower(email) = ?
        """,
        (normalized_email,),
    ).fetchone()

    if row is None or not verify_password(password, str(row["password_hash"])):
        raise UnauthorizedError("Invalid email or password.")

    if not bool(row["is_active"]):
        raise UnauthorizedError("Account is inactive or invalid credentials.")

    user_id = int(row["id"])
    role = str(row["role"])
    token = create_access_token(user_id=user_id, role=role)

    return LoginResponse(
        access_token=token,
        role=role,
        user=UserSummary(
            id=user_id,
            name=str(row["name"]),
            email=str(row["email"]),
        ),
    )
