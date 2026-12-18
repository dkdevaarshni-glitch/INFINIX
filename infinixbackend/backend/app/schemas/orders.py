"""Order schemas."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class OrderItemInput(BaseModel):
    item_id: int = Field(..., gt=0)
    qty: int = Field(..., gt=0, le=50)


class CreateOrderRequest(BaseModel):
    items: list[OrderItemInput] = Field(..., min_length=1, max_length=30)


class OrderItemResponse(BaseModel):
    id: int
    item_id: int
    name: str
    unit_price_paise: int
    qty: int
    line_total_paise: int


class OrderResponse(BaseModel):
    id: int
    status: str
    total_paise: int
    items: list[OrderItemResponse]


class OrderSlotInfo(BaseModel):
    id: int
    lane: str
    starts_at: str
    ends_at: str


class OrderReservationInfo(BaseModel):
    id: int
    status: str
    expires_at: str


class OrderTokenInfo(BaseModel):
    token_no: int
    status: str


class OrderPaymentInfo(BaseModel):
    id: int
    status: str
    provider: str
    amount_paise: int


class OrderDetailResponse(BaseModel):
    id: int
    user_id: int
    lane: str
    status: str
    total_paise: int
    created_at: str
    updated_at: str
    items: list[OrderItemResponse]
    slot: Optional[OrderSlotInfo] = None
    reservation: Optional[OrderReservationInfo] = None
    token: Optional[OrderTokenInfo] = None
    payment: Optional[OrderPaymentInfo] = None


class CancelOrderRequest(BaseModel):
    reason: str = Field(default="Cancelled by user", min_length=1, max_length=250)


class CancelOrderResponse(BaseModel):
    order_id: int
    status: str
    reason: str
