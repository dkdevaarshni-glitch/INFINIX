"""Order management and atomic slot booking router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, status

from app.dependencies import get_db, require_idempotency_key, require_roles
from app.schemas.orders import (
    CancelOrderRequest,
    CancelOrderResponse,
    CreateOrderRequest,
    OrderDetailResponse,
    OrderResponse,
)
from app.schemas.slots import BookSlotRequest, BookSlotResponse
from app.security.rbac import AuthenticatedUser
from app.services.order_service import cancel_order, create_order, get_order_detail, list_user_orders
from app.services.slot_service import book_slot_for_order

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def post_order(
    payload: CreateOrderRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> OrderResponse:
    return create_order(conn, user=user, items=payload.items, idempotency_key=idempotency_key)


@router.get("", response_model=list[OrderDetailResponse])
def get_orders(
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> list[OrderDetailResponse]:
    return list_user_orders(conn, user=user)


@router.get("/{order_id}", response_model=OrderDetailResponse)
def get_order_by_id(
    order_id: int,
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF", "KITCHEN", "ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> OrderDetailResponse:
    return get_order_detail(conn, user=user, order_id=order_id)


@router.post("/{order_id}/book-slot", response_model=BookSlotResponse)
def post_book_slot(
    order_id: int,
    payload: BookSlotRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> BookSlotResponse:
    return book_slot_for_order(
        conn,
        user=user,
        order_id=order_id,
        slot_id=payload.slot_id,
        idempotency_key=idempotency_key,
        full_prepay=payload.full_prepay,
    )


@router.post("/{order_id}/cancel", response_model=CancelOrderResponse)
def post_cancel_order(
    order_id: int,
    payload: CancelOrderRequest | None = None,
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> CancelOrderResponse:
    reason = payload.reason if payload is not None else "Cancelled by user"
    result = cancel_order(conn, user=user, order_id=order_id, reason=reason)
    return CancelOrderResponse(**result)
