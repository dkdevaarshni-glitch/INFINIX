"""Mock payment processing router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.dependencies import get_db, require_idempotency_key, require_roles
from app.schemas.payments import PaymentRequest, PaymentResponse
from app.security.rbac import AuthenticatedUser
from app.services.payment_service import process_mock_payment

router = APIRouter(prefix="/payments", tags=["Payments"])


@router.post("", response_model=PaymentResponse)
def post_payment(
    payload: PaymentRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    user: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF")),
    conn: sqlite3.Connection = Depends(get_db),
) -> PaymentResponse:
    return process_mock_payment(
        conn,
        user=user,
        order_id=payload.order_id,
        method=payload.method,
        idempotency_key=idempotency_key,
    )
