"""Inventory reservation, deduction, release, and audit service."""

from __future__ import annotations

import sqlite3

from app.exceptions import OutOfStockError
from app.utils.datetime_utils import utc_now_iso


def reserve_inventory_for_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    actor_user_id: int,
) -> None:
    """Conditionally reserve inventory for all items of an order inside an active transaction."""
    now_iso = utc_now_iso()
    items = conn.execute(
        """
        SELECT oi.menu_item_id, oi.qty, oi.item_name_snapshot, m.is_available
        FROM order_items oi
        JOIN menu_items m ON m.id = oi.menu_item_id
        WHERE oi.order_id = ?
        ORDER BY oi.menu_item_id ASC
        """,
        (order_id,),
    ).fetchall()

    for item in items:
        item_id = int(item["menu_item_id"])
        qty = int(item["qty"])
        if not bool(item["is_available"]):
            raise OutOfStockError(
                f"Item '{item['item_name_snapshot']}' is currently unavailable.",
                {"item_id": item_id},
            )
        cur = conn.execute(
            """
            UPDATE inventory
            SET reserved = reserved + ?, updated_at = ?
            WHERE menu_item_id = ?
              AND on_hand - reserved >= ?
            """,
            (qty, now_iso, item_id, qty),
        )
        if cur.rowcount == 0:
            raise OutOfStockError(
                f"Insufficient stock for '{item['item_name_snapshot']}'.",
                {"item_id": item_id, "requested_qty": qty},
            )
        conn.execute(
            """
            INSERT INTO inventory_audit_logs (
                menu_item_id, delta_on_hand, delta_reserved, reason, order_id, actor_user_id, created_at
            ) VALUES (?, 0, ?, 'RESERVE_HOLD', ?, ?, ?)
            """,
            (item_id, qty, order_id, actor_user_id, now_iso),
        )


def release_inventory_for_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    reason: str,
    actor_user_id: int | None = None,
) -> None:
    """Release reserved inventory quantities for an expired or cancelled held order."""
    now_iso = utc_now_iso()
    items = conn.execute(
        """
        SELECT menu_item_id, qty
        FROM order_items
        WHERE order_id = ?
        ORDER BY menu_item_id ASC
        """,
        (order_id,),
    ).fetchall()

    for item in items:
        item_id = int(item["menu_item_id"])
        qty = int(item["qty"])
        conn.execute(
            """
            UPDATE inventory
            SET reserved = MAX(0, reserved - ?), updated_at = ?
            WHERE menu_item_id = ?
            """,
            (qty, now_iso, item_id),
        )
        conn.execute(
            """
            INSERT INTO inventory_audit_logs (
                menu_item_id, delta_on_hand, delta_reserved, reason, order_id, actor_user_id, created_at
            ) VALUES (?, 0, ?, ?, ?, ?, ?)
            """,
            (item_id, -qty, reason, order_id, actor_user_id, now_iso),
        )


def deduct_inventory_for_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    actor_user_id: int,
) -> None:
    """Atomically convert reserved stock into physical stock deduction on payment confirmation."""
    now_iso = utc_now_iso()
    items = conn.execute(
        """
        SELECT menu_item_id, qty, item_name_snapshot
        FROM order_items
        WHERE order_id = ?
        ORDER BY menu_item_id ASC
        """,
        (order_id,),
    ).fetchall()

    for item in items:
        item_id = int(item["menu_item_id"])
        qty = int(item["qty"])
        cur = conn.execute(
            """
            UPDATE inventory
            SET on_hand = on_hand - ?,
                reserved = reserved - ?,
                updated_at = ?
            WHERE menu_item_id = ?
              AND on_hand >= ?
              AND reserved >= ?
            """,
            (qty, qty, now_iso, item_id, qty, qty),
        )
        if cur.rowcount == 0:
            raise OutOfStockError(
                f"Inventory deduction failed for '{item['item_name_snapshot']}'.",
                {"item_id": item_id},
            )
        conn.execute(
            """
            INSERT INTO inventory_audit_logs (
                menu_item_id, delta_on_hand, delta_reserved, reason, order_id, actor_user_id, created_at
            ) VALUES (?, ?, ?, 'PAYMENT_DEDUCTION', ?, ?, ?)
            """,
            (item_id, -qty, -qty, order_id, actor_user_id, now_iso),
        )


def restore_inventory_for_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    reason: str,
    actor_user_id: int | None = None,
) -> None:
    """Restore physical on_hand stock when a CONFIRMED order is cancelled before preparation."""
    now_iso = utc_now_iso()
    items = conn.execute(
        """
        SELECT menu_item_id, qty
        FROM order_items
        WHERE order_id = ?
        ORDER BY menu_item_id ASC
        """,
        (order_id,),
    ).fetchall()

    for item in items:
        item_id = int(item["menu_item_id"])
        qty = int(item["qty"])
        conn.execute(
            """
            UPDATE inventory
            SET on_hand = on_hand + ?, updated_at = ?
            WHERE menu_item_id = ?
            """,
            (qty, now_iso, item_id),
        )
        conn.execute(
            """
            INSERT INTO inventory_audit_logs (
                menu_item_id, delta_on_hand, delta_reserved, reason, order_id, actor_user_id, created_at
            ) VALUES (?, ?, 0, ?, ?, ?, ?)
            """,
            (item_id, qty, reason, order_id, actor_user_id, now_iso),
        )
