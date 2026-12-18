"""Kitchen board and order status schemas."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class KitchenItemSummary(BaseModel):
    item_id: int
    name: str
    qty: int
    prep_time_min: float
    station_name: Optional[str] = None


class KitchenOrderCard(BaseModel):
    order_id: int
    lane: str
    status: str
    token_no: Optional[int] = None
    slot_id: Optional[int] = None
    slot_starts_at: Optional[str] = None
    slot_ends_at: Optional[str] = None
    assigned_stations: list[str]
    total_prep_min: float
    estimated_ready_at: Optional[str] = None
    items: list[KitchenItemSummary]


class KitchenBoardResponse(BaseModel):
    PLACED: list[KitchenOrderCard]
    CONFIRMED: list[KitchenOrderCard]
    PREPARING: list[KitchenOrderCard]
    READY: list[KitchenOrderCard]


class KitchenStatusUpdateRequest(BaseModel):
    to: str = Field(..., min_length=1, max_length=40)


class KitchenStatusUpdateResponse(BaseModel):
    order_id: int
    from_status: str
    to_status: str
    updated_at: str


class TokenVerifyRequest(BaseModel):
    qr: str = Field(..., min_length=10, max_length=300)


class TokenVerifyResponse(BaseModel):
    token_id: int
    order_id: int
    slot_id: int
    token_no: int
    token_status: str
    order_status: str
