"""In-database user notification recording, deduplication, and retrieval service."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from app.utils.datetime_utils import utc_now_iso

logger = logging.getLogger("smartcanteen.notifications")


def notify_user(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    event_type: str,
    message: str,
) -> int:
    """Persist a user notification event inside the current connection/transaction."""
    cur = conn.execute(
        """
        INSERT INTO notifications (user_id, event_type, message, is_read, created_at)
        VALUES (?, ?, ?, 0, ?)
        """,
        (user_id, event_type, message, utc_now_iso()),
    )
    return int(cur.lastrowid)


def notify_user_once(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    event_type: str,
    dedupe_marker: str,
    message: str,
) -> bool:
    """Insert a notification only if no matching event_type + dedupe_marker exists yet."""
    existing = conn.execute(
        """
        SELECT 1
        FROM notifications
        WHERE user_id = ?
          AND event_type = ?
          AND instr(message, ?) > 0
        LIMIT 1
        """,
        (user_id, event_type, dedupe_marker),
    ).fetchone()
    if existing is not None:
        return False
    notify_user(conn, user_id=user_id, event_type=event_type, message=message)
    return True


def list_user_notifications(conn: sqlite3.Connection, *, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    """Return recent notifications for an authenticated user."""
    rows = conn.execute(
        """
        SELECT id, event_type, message, is_read, created_at
        FROM notifications
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (user_id, limit),
    ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "event_type": str(r["event_type"]),
            "message": str(r["message"]),
            "is_read": bool(r["is_read"]),
            "created_at": str(r["created_at"]),
        }
        for r in rows
    ]
