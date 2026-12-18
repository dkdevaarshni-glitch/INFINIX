"""Database-backed idempotency helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import timedelta
from typing import Any

from app.exceptions import IdempotencyConflictError
from app.utils.datetime_utils import to_utc_iso, utc_now

IDEMPOTENCY_TTL_HOURS = 24


def compute_request_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hash of a JSON-serializable payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_idempotency(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    scope: str,
    idempotency_key: str,
    request_hash: str,
) -> tuple[int, dict[str, Any]] | None:
    """Check whether an active idempotency record exists for (user_id, scope, key).

    Must be called inside a write transaction (BEGIN IMMEDIATE) when followed by mutations.
    Raises IdempotencyConflictError if reused with a different request payload.
    """
    now_iso = to_utc_iso(utc_now())
    row = conn.execute(
        """
        SELECT request_hash, response_status, response_json, expires_at
        FROM idempotency_records
        WHERE user_id = ? AND scope = ? AND idempotency_key = ?
        """,
        (user_id, scope, idempotency_key),
    ).fetchone()
    if row is None:
        return None

    if row["expires_at"] <= now_iso:
        conn.execute(
            """
            DELETE FROM idempotency_records
            WHERE user_id = ? AND scope = ? AND idempotency_key = ?
            """,
            (user_id, scope, idempotency_key),
        )
        return None

    if row["request_hash"] != request_hash:
        raise IdempotencyConflictError()

    return int(row["response_status"]), json.loads(row["response_json"])


def save_idempotency(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    scope: str,
    idempotency_key: str,
    request_hash: str,
    response_status: int,
    response_body: Any,
) -> None:
    """Persist an idempotency record inside the active transaction."""
    now = utc_now()
    now_iso = to_utc_iso(now)
    expires_iso = to_utc_iso(now + timedelta(hours=IDEMPOTENCY_TTL_HOURS))
    conn.execute(
        """
        INSERT INTO idempotency_records (
            user_id, scope, idempotency_key, request_hash,
            response_status, response_json, created_at, expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            scope,
            idempotency_key,
            request_hash,
            response_status,
            json.dumps(response_body),
            now_iso,
            expires_iso,
        ),
    )
