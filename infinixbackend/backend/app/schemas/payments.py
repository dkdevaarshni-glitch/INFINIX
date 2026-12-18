"""Payment and token schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PaymentRequest(BaseModel):
    order_id: int = Field(..., gt=0)
    method: Literal["MOCK"]


class TokenResponse(BaseModel):
    token_no: int
    qr: str


class PaymentResponse(BaseModel):
    payment_id: int
    status: str
    provider: str
    token: TokenResponse
