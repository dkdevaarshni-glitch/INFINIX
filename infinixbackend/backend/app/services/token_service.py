"""Pickup token and cryptographically secure QR payload generation & verification."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from typing import Any

from app.exceptions import InvalidStatusTransitionError, NotFoundError
from app.schemas.payments import TokenResponse
from app.utils.datetime_utils import utc_now_iso


def generate_pickup_token(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    slot_id: int,
) -> TokenResponse:
    """Generate a unique token number and secure QR payload, storing only the QR hash."""
    row = conn.execute("SELECT COALESCE(MAX(token_no), 0) AS max_token FROM pickup_tokens").fetchone()
    token_no = int(row["max_token"]) + 1

    secret_part = secrets.token_urlsafe(24)
    qr_payload = f"SMARTCANTEEN:{order_id}:{token_no}:{secret_part}"
    qr_hash = hashlib.sha256(qr_payload.encode("utf-8")).hexdigest()

    conn.execute(
        """
        INSERT INTO pickup_tokens (order_id, slot_id, token_no, qr_hash, status, created_at)
        VALUES (?, ?, ?, ?, 'ACTIVE', ?)
        """,
        (order_id, slot_id, token_no, qr_hash, utc_now_iso()),
    )
    return TokenResponse(token_no=token_no, qr=qr_payload)


def verify_pickup_token(conn: sqlite3.Connection, *, qr_payload: str) -> dict[str, Any]:
    """Verify a presented QR payload against its stored SHA-256 hash and token status."""
    qr_hash = hashlib.sha256(qr_payload.strip().encode("utf-8")).hexdigest()
    row = conn.execute(
        """
        SELECT pt.id, pt.order_id, pt.slot_id, pt.token_no, pt.status, o.status AS order_status
        FROM pickup_tokens pt
        JOIN orders o ON o.id = pt.order_id
        WHERE pt.qr_hash = ?
        """,
        (qr_hash,),
    ).fetchone()
    if row is None:
        raise NotFoundError("Invalid or unrecognized pickup QR token.")
    if row["status"] != "ACTIVE":
        raise InvalidStatusTransitionError(
            f"Pickup token #{row['token_no']} is '{row['status']}' and cannot be used.",
            {"token_no": int(row["token_no"]), "token_status": str(row["status"])},
        )
    if row["order_status"] in ("CANCELLED", "EXPIRED", "NO_SHOW_FLAGGED", "COLLECTED"):
        raise InvalidStatusTransitionError(
            f"Order #{row['order_id']} is '{row['order_status']}' and token cannot be accepted.",
            {"order_id": int(row["order_id"]), "order_status": str(row["order_status"])},
        )
    return {
        "token_id": int(row["id"]),
        "order_id": int(row["order_id"]),
        "slot_id": int(row["slot_id"]),
        "token_no": int(row["token_no"]),
        "token_status": str(row["status"]),
        "order_status": str(row["order_status"]),
    }
