"""Pickup slot schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SlotResponse(BaseModel):
    id: int
    starts_at: str
    ends_at: str
    capacity: int
    booked: int
    remaining: int
    is_exceptional_final: bool


class BookSlotRequest(BaseModel):
    slot_id: int = Field(..., gt=0)
    full_prepay: bool = Field(default=True)


class BookSlotResponse(BaseModel):
    reservation_id: int
    status: str
    expires_at: str
    slot: SlotResponse
