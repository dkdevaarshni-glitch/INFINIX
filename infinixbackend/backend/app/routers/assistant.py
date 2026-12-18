"""Gemini AI assistant router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.dependencies import get_db, require_roles
from app.gemini.assistant_service import (
    cancel_pending_action,
    confirm_pending_action,
    handle_assistant_chat,
)
from app.schemas.assistant import (
    AssistantActionResponse,
    AssistantChatRequest,
    AssistantChatResponse,
)
from app.security.rbac import AuthenticatedUser

router = APIRouter(prefix="/assistant", tags=["AI Assistant"])


@router.post("/chat", response_model=AssistantChatResponse)
def post_assistant_chat(
    payload: AssistantChatRequest,
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> AssistantChatResponse:
    return handle_assistant_chat(conn, user=user, message=payload.message)


@router.post("/actions/{action_id}/confirm", response_model=AssistantActionResponse)
def post_confirm_action(
    action_id: int,
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> AssistantActionResponse:
    return confirm_pending_action(conn, user=user, action_id=action_id)


@router.post("/actions/{action_id}/cancel", response_model=AssistantActionResponse)
def post_cancel_action(
    action_id: int,
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> AssistantActionResponse:
    return cancel_pending_action(conn, user=user, action_id=action_id)
