"""Order creation, retrieval, ownership enforcement, and cancellation service."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.db import immediate_transaction
from app.exceptions import (
    ForbiddenError,
    InvalidStatusTransitionError,
    NotFoundError,
    OutOfStockError,
    ValidationAppError,
)
from app.schemas.orders import (
    OrderDetailResponse,
    OrderItemInput,
    OrderItemResponse,
    OrderPaymentInfo,
    OrderReservationInfo,
    OrderResponse,
    OrderSlotInfo,
    OrderTokenInfo,
)
from app.security.rbac import AuthenticatedUser
from app.services.capacity_service import release_workload_reservation
from app.services.inventory_service import release_inventory_for_order, restore_inventory_for_order
from app.services.notification_service import notify_user
from app.utils.datetime_utils import utc_now_iso
from app.utils.idempotency import check_idempotency, compute_request_hash, save_idempotency


def _lane_for_user(role: str) -> str:
    if role == "STAFF":
        return "STAFF"
    if role == "STUDENT":
        return "STUDENT"
    raise ForbiddenError("Only STUDENT and STAFF accounts may place orders.")


def _fetch_order_items(conn: sqlite3.Connection, order_id: int) -> list[OrderItemResponse]:
    rows = conn.execute(
        """
        SELECT id, menu_item_id, item_name_snapshot, unit_price_paise, qty, line_total_paise
        FROM order_items
        WHERE order_id = ?
        ORDER BY id ASC
        """,
        (order_id,),
    ).fetchall()
    return [
        OrderItemResponse(
            id=int(r["id"]),
            item_id=int(r["menu_item_id"]),
            name=str(r["item_name_snapshot"]),
            unit_price_paise=int(r["unit_price_paise"]),
            qty=int(r["qty"]),
            line_total_paise=int(r["line_total_paise"]),
        )
        for r in rows
    ]


def create_order(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    items: list[OrderItemInput],
    idempotency_key: str,
) -> OrderResponse:
    """Create a new PLACED order with server-calculated paise totals and price snapshots."""
    lane = _lane_for_user(user.role)
    if not items:
        raise ValidationAppError("Order must contain at least one item.")

    # Aggregate duplicate item_ids deterministically while preserving canonical request hash
    canonical_payload = {"items": [{"item_id": i.item_id, "qty": i.qty} for i in items]}
    request_hash = compute_request_hash(canonical_payload)
    scope = "create_order"

    aggregated_qty: dict[int, int] = {}
    for item in items:
        aggregated_qty[item.item_id] = aggregated_qty.get(item.item_id, 0) + item.qty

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
            return OrderResponse(**cached_body)

        item_ids = sorted(aggregated_qty.keys())
        placeholders = ",".join("?" for _ in item_ids)
        db_items = conn.execute(
            f"""
            SELECT
                m.id, m.name, m.price_paise, m.is_available,
                m.station_id, m.prep_time_min, m.counter_service_sec,
                COALESCE(i.on_hand, 0) AS on_hand,
                COALESCE(i.reserved, 0) AS reserved
            FROM menu_items m
            LEFT JOIN inventory i ON i.menu_item_id = m.id
            WHERE m.id IN ({placeholders})
            """,
            item_ids,
        ).fetchall()
        item_map = {int(r["id"]): r for r in db_items}

        missing = [iid for iid in item_ids if iid not in item_map]
        if missing:
            raise NotFoundError("One or more menu items were not found.", {"missing_item_ids": missing})

        total_paise = 0
        line_rows: list[tuple[Any, ...]] = []
        for iid in item_ids:
            qty = aggregated_qty[iid]
            row = item_map[iid]
            if not bool(row["is_available"]):
                raise OutOfStockError(f"Item '{row['name']}' is unavailable.", {"item_id": iid})
            available_stock = int(row["on_hand"]) - int(row["reserved"])
            if available_stock < qty:
                raise OutOfStockError(
                    f"Insufficient stock for '{row['name']}'.",
                    {"item_id": iid, "available": max(0, available_stock), "requested": qty},
                )
            unit_price = int(row["price_paise"])
            line_total = unit_price * qty
            total_paise += line_total
            line_rows.append(
                (
                    iid,
                    str(row["name"]),
                    unit_price,
                    qty,
                    line_total,
                    row["station_id"],
                    float(row["prep_time_min"]),
                    float(row["counter_service_sec"]),
                )
            )

        now_iso = utc_now_iso()
        cur = conn.execute(
            """
            INSERT INTO orders (user_id, lane, status, total_paise, created_at, updated_at)
            VALUES (?, ?, 'PLACED', ?, ?, ?)
            """,
            (user.id, lane, total_paise, now_iso, now_iso),
        )
        order_id = int(cur.lastrowid)

        for lr in line_rows:
            conn.execute(
                """
                INSERT INTO order_items (
                    order_id, menu_item_id, item_name_snapshot, unit_price_paise,
                    qty, line_total_paise, station_id, prep_time_min_snapshot,
                    counter_service_sec_snapshot
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (order_id, *lr),
            )

        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, changed_by, reason, created_at)
            VALUES (?, NULL, 'PLACED', ?, 'Order placed', ?)
            """,
            (order_id, user.id, now_iso),
        )
        notify_user(
            conn,
            user_id=user.id,
            event_type="ORDER_PLACED",
            message=f"Order #{order_id} placed ({total_paise} paise). Select a pickup slot to proceed.",
        )

        order_items_resp = _fetch_order_items(conn, order_id)
        response = OrderResponse(
            id=order_id,
            status="PLACED",
            total_paise=total_paise,
            items=order_items_resp,
        )
        save_idempotency(
            conn,
            user_id=user.id,
            scope=scope,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            response_status=201,
            response_body=response.model_dump(),
        )
        return response


def list_user_orders(conn: sqlite3.Connection, *, user: AuthenticatedUser) -> list[OrderDetailResponse]:
    """Return orders belonging to the authenticated user."""
    rows = conn.execute(
        """
        SELECT id
        FROM orders
        WHERE user_id = ?
        ORDER BY id DESC
        """,
        (user.id,),
    ).fetchall()
    return [get_order_detail(conn, user=user, order_id=int(r["id"])) for r in rows]


def get_order_detail(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    order_id: int,
) -> OrderDetailResponse:
    """Return detailed order information with strict ownership / role checks."""
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None:
        raise NotFoundError("Order not found.", {"order_id": order_id})

    if user.role in ("STUDENT", "STAFF") and int(order["user_id"]) != user.id:
        raise ForbiddenError("You can only view your own orders.")

    items = _fetch_order_items(conn, order_id)

    slot_info: OrderSlotInfo | None = None
    if order["slot_id"] is not None:
        s_row = conn.execute(
            "SELECT id, lane, starts_at, ends_at FROM pickup_slots WHERE id = ?",
            (int(order["slot_id"]),),
        ).fetchone()
        if s_row is not None:
            slot_info = OrderSlotInfo(
                id=int(s_row["id"]),
                lane=str(s_row["lane"]),
                starts_at=str(s_row["starts_at"]),
                ends_at=str(s_row["ends_at"]),
            )

    res_info: OrderReservationInfo | None = None
    r_row = conn.execute(
        "SELECT id, status, expires_at FROM slot_reservations WHERE order_id = ?",
        (order_id,),
    ).fetchone()
    if r_row is not None:
        res_info = OrderReservationInfo(
            id=int(r_row["id"]),
            status=str(r_row["status"]),
            expires_at=str(r_row["expires_at"]),
        )

    token_info: OrderTokenInfo | None = None
    t_row = conn.execute(
        "SELECT token_no, status FROM pickup_tokens WHERE order_id = ?",
        (order_id,),
    ).fetchone()
    if t_row is not None:
        token_info = OrderTokenInfo(token_no=int(t_row["token_no"]), status=str(t_row["status"]))

    payment_info: OrderPaymentInfo | None = None
    p_row = conn.execute(
        "SELECT id, status, provider, amount_paise FROM payments WHERE order_id = ?",
        (order_id,),
    ).fetchone()
    if p_row is not None:
        payment_info = OrderPaymentInfo(
            id=int(p_row["id"]),
            status=str(p_row["status"]),
            provider=str(p_row["provider"]),
            amount_paise=int(p_row["amount_paise"]),
        )

    return OrderDetailResponse(
        id=int(order["id"]),
        user_id=int(order["user_id"]),
        lane=str(order["lane"]),
        status=str(order["status"]),
        total_paise=int(order["total_paise"]),
        created_at=str(order["created_at"]),
        updated_at=str(order["updated_at"]),
        items=items,
        slot=slot_info,
        reservation=res_info,
        token=token_info,
        payment=payment_info,
    )


def cancel_order(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    order_id: int,
    reason: str,
) -> dict[str, Any]:
    """Cancel an eligible order belonging to the user and release any held resources."""
    cancellable_statuses = {"PLACED", "SLOT_HELD", "CONFIRMED"}
    now_iso = utc_now_iso()

    with immediate_transaction(conn):
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise NotFoundError("Order not found.", {"order_id": order_id})

        if int(order["user_id"]) != user.id:
            raise ForbiddenError("You can only cancel your own orders.")

        current_status = str(order["status"])
        if current_status not in cancellable_statuses:
            raise InvalidStatusTransitionError(
                f"Order in status '{current_status}' cannot be cancelled.",
                {"order_id": order_id, "current_status": current_status},
            )

        res_row = conn.execute(
            "SELECT id, slot_id, status FROM slot_reservations WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if res_row is not None and res_row["status"] in ("HELD", "CONFIRMED"):
            conn.execute(
                """
                UPDATE slot_reservations
                SET status = 'CANCELLED', updated_at = ?
                WHERE id = ?
                """,
                (now_iso, int(res_row["id"])),
            )
            conn.execute(
                """
                UPDATE pickup_slots
                SET booked = MAX(0, booked - 1)
                WHERE id = ?
                """,
                (int(res_row["slot_id"]),),
            )
            release_workload_reservation(conn, reservation_id=int(res_row["id"]))

            if res_row["status"] == "HELD":
                release_inventory_for_order(
                    conn,
                    order_id=order_id,
                    reason="ORDER_CANCELLED",
                    actor_user_id=user.id,
                )
            elif res_row["status"] == "CONFIRMED":
                restore_inventory_for_order(
                    conn,
                    order_id=order_id,
                    reason="CONFIRMED_ORDER_CANCELLED",
                    actor_user_id=user.id,
                )

        conn.execute(
            """
            UPDATE pickup_tokens
            SET status = 'CANCELLED'
            WHERE order_id = ? AND status = 'ACTIVE'
            """,
            (order_id,),
        )
        conn.execute(
            """
            UPDATE orders
            SET status = 'CANCELLED',
                cancelled_at = ?,
                cancellation_reason = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (now_iso, reason, now_iso, order_id),
        )
        conn.execute(
            """
            INSERT INTO order_status_history (
                order_id, from_status, to_status, changed_by, reason, created_at
            ) VALUES (?, ?, 'CANCELLED', ?, ?, ?)
            """,
            (order_id, current_status, user.id, reason, now_iso),
        )
        notify_user(
            conn,
            user_id=user.id,
            event_type="ORDER_CANCELLED",
            message=f"Order #{order_id} was cancelled ({reason}).",
        )

    return {"order_id": order_id, "status": "CANCELLED", "reason": reason}
