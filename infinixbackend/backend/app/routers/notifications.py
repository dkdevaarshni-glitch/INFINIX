"""Notifications router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query

from app.dependencies import get_db, require_roles
from app.schemas.notifications import NotificationResponse
from app.security.rbac import AuthenticatedUser
from app.services.notification_service import list_user_notifications

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.get("", response_model=list[NotificationResponse])
def get_my_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF", "KITCHEN", "ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> list[NotificationResponse]:
    rows = list_user_notifications(conn, user_id=user.id, limit=limit)
    return [NotificationResponse(**r) for r in rows]
