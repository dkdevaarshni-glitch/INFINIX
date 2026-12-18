"""Kitchen board and status transition router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.dependencies import get_db, require_roles
from app.schemas.kitchen import (
    KitchenBoardResponse,
    KitchenStatusUpdateRequest,
    KitchenStatusUpdateResponse,
    TokenVerifyRequest,
    TokenVerifyResponse,
)
from app.security.rbac import AuthenticatedUser
from app.services.kitchen_service import get_kitchen_board, transition_kitchen_order_status
from app.services.token_service import verify_pickup_token

router = APIRouter(prefix="/kitchen", tags=["Kitchen"])


@router.get("/board", response_model=KitchenBoardResponse)
def kitchen_board(
    _: AuthenticatedUser = Depends(require_roles("KITCHEN", "ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> KitchenBoardResponse:
    return get_kitchen_board(conn)


@router.post("/orders/{order_id}/status", response_model=KitchenStatusUpdateResponse)
def update_kitchen_order_status(
    order_id: int,
    payload: KitchenStatusUpdateRequest,
    actor: AuthenticatedUser = Depends(require_roles("KITCHEN", "ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> KitchenStatusUpdateResponse:
    return transition_kitchen_order_status(
        conn,
        actor=actor,
        order_id=order_id,
        to_status=payload.to,
    )


@router.post("/tokens/verify", response_model=TokenVerifyResponse)
def post_verify_pickup_token(
    payload: TokenVerifyRequest,
    _: AuthenticatedUser = Depends(require_roles("KITCHEN", "ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> TokenVerifyResponse:
    return TokenVerifyResponse(**verify_pickup_token(conn, qr_payload=payload.qr))
