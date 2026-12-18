"""Mock payment processing and atomic reservation confirmation service."""

from __future__ import annotations

import sqlite3

from app.db import immediate_transaction
from app.exceptions import (
    ForbiddenError,
    InvalidStatusTransitionError,
    NotFoundError,
    ReservationExpiredError,
    ValidationAppError,
)
from app.schemas.payments import PaymentResponse
from app.security.rbac import AuthenticatedUser
from app.services.capacity_service import confirm_workload_reservation
from app.services.inventory_service import deduct_inventory_for_order
from app.services.notification_service import notify_user
from app.services.token_service import generate_pickup_token
from app.utils.datetime_utils import utc_now_iso
from app.utils.idempotency import check_idempotency, compute_request_hash, save_idempotency


def process_mock_payment(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    order_id: int,
    method: str,
    idempotency_key: str,
) -> PaymentResponse:
    """Confirm a HELD reservation via MOCK payment, deduct inventory, and issue one token."""
    if method != "MOCK":
        raise ValidationAppError("Only payment method MOCK is supported.", {"method": method})

    request_hash = compute_request_hash({"order_id": order_id, "method": method})
    scope = f"payment:{order_id}"

    with immediate_transaction(conn):
        existing = check_idempotency(
            conn,
            user_id=user.id,
            scope=scope,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            _, cached_body = existing
            return PaymentResponse(**cached_body)

        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise NotFoundError("Order not found.", {"order_id": order_id})
        if int(order["user_id"]) != user.id:
            raise ForbiddenError("You can only pay for your own orders.")

        reservation = conn.execute(
            "SELECT * FROM slot_reservations WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if reservation is None:
            raise InvalidStatusTransitionError(
                "Order does not have a held slot reservation.",
                {"order_id": order_id, "status": order["status"]},
            )

        now_iso = utc_now_iso()
        if reservation["status"] == "EXPIRED" or (
            reservation["status"] == "HELD" and str(reservation["expires_at"]) <= now_iso
        ):
            raise ReservationExpiredError(
                "The slot reservation has expired. Please book a new slot.",
                {"order_id": order_id, "reservation_id": int(reservation["id"])},
            )

        if reservation["status"] != "HELD" or order["status"] != "SLOT_HELD":
            raise InvalidStatusTransitionError(
                f"Order in status '{order['status']}' is not eligible for payment.",
                {"order_id": order_id, "status": order["status"]},
            )

        # Create exactly one MOCK payment record
        pay_cur = conn.execute(
            """
            INSERT INTO payments (order_id, user_id, amount_paise, method, provider, status, created_at)
            VALUES (?, ?, ?, 'MOCK', 'MOCK', 'SUCCESS', ?)
            """,
            (order_id, user.id, int(order["total_paise"]), now_iso),
        )
        payment_id = int(pay_cur.lastrowid)

        # Confirm reservation and workload
        res_id = int(reservation["id"])
        conn.execute(
            """
            UPDATE slot_reservations
            SET status = 'CONFIRMED', updated_at = ?
            WHERE id = ? AND status = 'HELD'
            """,
            (now_iso, res_id),
        )
        confirm_workload_reservation(conn, reservation_id=res_id)

        # Deduct physical and reserved inventory atomically
        deduct_inventory_for_order(conn, order_id=order_id, actor_user_id=user.id)

        # Issue cryptographically secure token
        token = generate_pickup_token(
            conn,
            order_id=order_id,
            slot_id=int(reservation["slot_id"]),
        )

        # Transition order to CONFIRMED
        conn.execute(
            """
            UPDATE orders
            SET status = 'CONFIRMED', updated_at = ?
            WHERE id = ?
            """,
            (now_iso, order_id),
        )
        conn.execute(
            """
            INSERT INTO order_status_history (
                order_id, from_status, to_status, changed_by, reason, created_at
            ) VALUES (?, 'SLOT_HELD', 'CONFIRMED', ?, 'MOCK payment confirmed', ?)
            """,
            (order_id, user.id, now_iso),
        )
        notify_user(
            conn,
            user_id=user.id,
            event_type="PAYMENT_CONFIRMED",
            message=f"MOCK payment confirmed for order #{order_id}. Pickup token #{token.token_no} issued.",
        )

        response = PaymentResponse(
            payment_id=payment_id,
            status="SUCCESS",
            provider="MOCK",
            token=token,
        )
        save_idempotency(
            conn,
            user_id=user.id,
            scope=scope,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            response_status=200,
            response_body=response.model_dump(),
        )
        return response
