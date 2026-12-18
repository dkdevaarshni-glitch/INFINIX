"""Notification schemas."""

from __future__ import annotations

from pydantic import BaseModel


class NotificationResponse(BaseModel):
    id: int
    event_type: str
    message: str
    is_read: bool
    created_at: str
