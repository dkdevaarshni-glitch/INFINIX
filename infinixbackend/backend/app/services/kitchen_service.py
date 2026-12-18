"""Kitchen board and order preparation status transition service."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from app.db import immediate_transaction
from app.exceptions import InvalidStatusTransitionError, NotFoundError, ValidationAppError
from app.schemas.kitchen import (
    KitchenBoardResponse,
    KitchenItemSummary,
    KitchenOrderCard,
    KitchenStatusUpdateResponse,
)
from app.security.rbac import AuthenticatedUser
from app.services.notification_service import notify_user
from app.utils.datetime_utils import parse_utc_iso, to_utc_iso, utc_now, utc_now_iso

ALLOWED_KITCHEN_TRANSITIONS: dict[str, str] = {
    "CONFIRMED": "PREPARING",
    "PREPARING": "READY",
    "READY": "COLLECTED",
}
KNOWN_STATUSES = frozenset(
    {
        "PLACED",
        "SLOT_HELD",
        "CONFIRMED",
        "PREPARING",
        "READY",
        "COLLECTED",
        "CANCELLED",
        "EXPIRED",
        "NO_SHOW_FLAGGED",
    }
)


def get_kitchen_board(conn: sqlite3.Connection) -> KitchenBoardResponse:
    """Return active kitchen orders grouped by PLACED, CONFIRMED, PREPARING, and READY."""
    orders = conn.execute(
        """
        SELECT
            o.id AS order_id,
            o.lane,
            o.status,
            o.slot_id,
            o.created_at,
            ps.starts_at AS slot_starts_at,
            ps.ends_at AS slot_ends_at,
            pt.token_no,
            b.priority_score AS bita_priority
        FROM orders o
        LEFT JOIN pickup_slots ps ON ps.id = o.slot_id
        LEFT JOIN pickup_tokens pt ON pt.order_id = o.id
        LEFT JOIN bita_decision_logs b ON b.id = (
            SELECT b2.id
            FROM bita_decision_logs b2
            WHERE b2.order_id = o.id
            ORDER BY b2.id DESC
            LIMIT 1
        )
        WHERE o.status IN ('PLACED', 'CONFIRMED', 'PREPARING', 'READY')
        ORDER BY COALESCE(ps.starts_at, o.created_at) ASC, COALESCE(b.priority_score, 50.0) DESC, o.id ASC
        """
    ).fetchall()

    board: dict[str, list[KitchenOrderCard]] = {
        "PLACED": [],
        "CONFIRMED": [],
        "PREPARING": [],
        "READY": [],
    }

    for order in orders:
        oid = int(order["order_id"])
        item_rows = conn.execute(
            """
            SELECT
                oi.menu_item_id,
                oi.item_name_snapshot,
                oi.qty,
                oi.prep_time_min_snapshot,
                ks.name AS station_name
            FROM order_items oi
            LEFT JOIN kitchen_stations ks ON ks.id = oi.station_id
            WHERE oi.order_id = ?
            ORDER BY oi.id ASC
            """,
            (oid,),
        ).fetchall()

        items: list[KitchenItemSummary] = []
        stations: list[str] = []
        total_prep = 0.0
        for ir in item_rows:
            st_name = str(ir["station_name"]) if ir["station_name"] else None
            if st_name and st_name not in stations:
                stations.append(st_name)
            prep_min = float(ir["prep_time_min_snapshot"]) * int(ir["qty"])
            total_prep += prep_min
            items.append(
                KitchenItemSummary(
                    item_id=int(ir["menu_item_id"]),
                    name=str(ir["item_name_snapshot"]),
                    qty=int(ir["qty"]),
                    prep_time_min=prep_min,
                    station_name=st_name,
                )
            )

        est_ready: str | None = None
        if order["slot_starts_at"]:
            est_ready = str(order["slot_starts_at"])
        else:
            est_ready = to_utc_iso(parse_utc_iso(str(order["created_at"])) + timedelta(minutes=total_prep))

        card = KitchenOrderCard(
            order_id=oid,
            lane=str(order["lane"]),
            status=str(order["status"]),
            token_no=int(order["token_no"]) if order["token_no"] is not None else None,
            slot_id=int(order["slot_id"]) if order["slot_id"] is not None else None,
            slot_starts_at=str(order["slot_starts_at"]) if order["slot_starts_at"] else None,
            slot_ends_at=str(order["slot_ends_at"]) if order["slot_ends_at"] else None,
            assigned_stations=stations,
            total_prep_min=round(total_prep, 2),
            estimated_ready_at=est_ready,
            items=items,
        )
        board[str(order["status"])].append(card)

    return KitchenBoardResponse(**board)


def transition_kitchen_order_status(
    conn: sqlite3.Connection,
    *,
    actor: AuthenticatedUser,
    order_id: int,
    to_status: str,
) -> KitchenStatusUpdateResponse:
    """Validate and perform CONFIRMED -> PREPARING -> READY -> COLLECTED transitions."""
    target = to_status.strip().upper()
    if target not in KNOWN_STATUSES:
        raise ValidationAppError("Unknown target order status.", {"to": to_status})

    now_iso = utc_now_iso()
    with immediate_transaction(conn):
        order = conn.execute("SELECT id, user_id, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise NotFoundError("Order not found.", {"order_id": order_id})

        current = str(order["status"])
        expected_next = ALLOWED_KITCHEN_TRANSITIONS.get(current)
        if expected_next != target:
            raise InvalidStatusTransitionError(
                f"Cannot transition order from '{current}' to '{target}'.",
                {"order_id": order_id, "from": current, "to": target},
            )

        extra_set = ""
        params: list[object] = [target, now_iso]
        if target == "READY":
            extra_set = ", ready_at = ?"
            params.append(now_iso)
        elif target == "COLLECTED":
            extra_set = ", collected_at = ?"
            params.append(now_iso)
            token_cur = conn.execute(
                """
                UPDATE pickup_tokens
                SET status = 'COLLECTED'
                WHERE order_id = ? AND status = 'ACTIVE'
                """,
                (order_id,),
            )
            if token_cur.rowcount == 0:
                raise InvalidStatusTransitionError(
                    "Pickup token has already been collected or is no longer active.",
                    {"order_id": order_id},
                )

        params.extend([order_id, current])
        cur = conn.execute(
            f"""
            UPDATE orders
            SET status = ?, updated_at = ? {extra_set}
            WHERE id = ? AND status = ?
            """,
            params,
        )
        if cur.rowcount == 0:
            raise InvalidStatusTransitionError(
                "Order status changed concurrently; transition rejected.",
                {"order_id": order_id},
            )

        conn.execute(
            """
            INSERT INTO order_status_history (
                order_id, from_status, to_status, changed_by, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (order_id, current, target, actor.id, f"Kitchen transition to {target}", now_iso),
        )

        if target == "PREPARING":
            notify_user(
                conn,
                user_id=int(order["user_id"]),
                event_type="ORDER_PREPARING",
                message=f"Order #{order_id} is now being prepared by the kitchen.",
            )
        elif target == "READY":
            notify_user(
                conn,
                user_id=int(order["user_id"]),
                event_type="ORDER_READY",
                message=f"Order #{order_id} is READY for pickup.",
            )
        elif target == "COLLECTED":
            notify_user(
                conn,
                user_id=int(order["user_id"]),
                event_type="ORDER_COLLECTED",
                message=f"Order #{order_id} has been collected. Enjoy your meal!",
            )

        return KitchenStatusUpdateResponse(
            order_id=order_id,
            from_status=current,
            to_status=target,
            updated_at=now_iso,
        )
