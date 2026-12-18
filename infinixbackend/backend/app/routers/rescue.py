"""Food rescue offers and atomic claiming router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.dependencies import get_db, require_idempotency_key, require_roles
from app.schemas.rescue import RescueClaimResponse, RescueOfferResponse
from app.security.rbac import AuthenticatedUser
from app.services.rescue_service import claim_rescue_offer, list_open_rescue_offers

router = APIRouter(prefix="/rescue", tags=["Food Rescue"])


@router.get("/offers", response_model=list[RescueOfferResponse])
def get_rescue_offers(
    _: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> list[RescueOfferResponse]:
    return list_open_rescue_offers(conn)


@router.post("/offers/{offer_id}/claim", response_model=RescueClaimResponse)
def post_claim_rescue_offer(
    offer_id: int,
    idempotency_key: str = Depends(require_idempotency_key),
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> RescueClaimResponse:
    return claim_rescue_offer(
        conn,
        user=user,
        offer_id=offer_id,
        idempotency_key=idempotency_key,
    )
