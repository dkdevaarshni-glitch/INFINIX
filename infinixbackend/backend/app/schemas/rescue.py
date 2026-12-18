"""Food rescue schemas."""

from __future__ import annotations

from pydantic import BaseModel


class RescueOfferResponse(BaseModel):
    id: int
    item_name: str
    qty: int
    price_paise: int
    expires_at: str


class RescueClaimResponse(BaseModel):
    claim_id: int
    offer_id: int
    status: str
    item_name: str
    qty: int
    price_paise: int
    claimed_at: str
