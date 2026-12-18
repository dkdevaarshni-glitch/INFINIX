"""Gemini AI assistant schemas."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class AssistantChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)


class PendingActionInfo(BaseModel):
    id: int
    tool: str
    summary: str


class AssistantChatResponse(BaseModel):
    reply: str
    pending_action: Optional[PendingActionInfo] = None


class AssistantActionResponse(BaseModel):
    id: int
    status: str
    tool: str
    message: str
    order_id: Optional[int] = None
