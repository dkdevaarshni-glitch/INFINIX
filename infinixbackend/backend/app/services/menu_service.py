"""Menu retrieval and search service."""

from __future__ import annotations

import sqlite3

from app.exceptions import NotFoundError
from app.schemas.menu import MenuItemResponse


def list_menu_items(
    conn: sqlite3.Connection,
    *,
    query: str | None = None,
    only_available: bool = False,
) -> list[MenuItemResponse]:
    """Return menu items with server-computed stock_available = on_hand - reserved."""
    sql = """
        SELECT
            m.id,
            m.name,
            m.category,
            m.price_paise,
            m.is_available,
            m.cook_to_order,
            COALESCE(i.on_hand, 0) AS on_hand,
            COALESCE(i.reserved, 0) AS reserved
        FROM menu_items m
        LEFT JOIN inventory i ON i.menu_item_id = m.id
        WHERE 1 = 1
    """
    params: list[object] = []
    if query and query.strip():
        like_term = f"%{query.strip().lower()}%"
        sql += " AND (lower(m.name) LIKE ? OR lower(m.category) LIKE ?)"
        params.extend([like_term, like_term])
    if only_available:
        sql += " AND m.is_available = 1 AND (COALESCE(i.on_hand, 0) - COALESCE(i.reserved, 0)) > 0"
    sql += " ORDER BY m.id ASC"

    rows = conn.execute(sql, params).fetchall()
    return [
        MenuItemResponse(
            id=int(r["id"]),
            name=str(r["name"]),
            category=str(r["category"]),
            price_paise=int(r["price_paise"]),
            stock_available=max(0, int(r["on_hand"]) - int(r["reserved"])),
            is_available=bool(r["is_available"]),
            cook_to_order=bool(r["cook_to_order"]),
        )
        for r in rows
    ]


def check_item_availability(conn: sqlite3.Connection, *, item_id: int, qty: int) -> dict:
    """Check whether a menu item exists, is available, and has sufficient unreserved stock."""
    row = conn.execute(
        """
        SELECT
            m.id,
            m.name,
            m.category,
            m.price_paise,
            m.is_available,
            m.cook_to_order,
            COALESCE(i.on_hand, 0) AS on_hand,
            COALESCE(i.reserved, 0) AS reserved
        FROM menu_items m
        LEFT JOIN inventory i ON i.menu_item_id = m.id
        WHERE m.id = ?
        """,
        (item_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError("Menu item not found.", {"item_id": item_id})

    available_qty = max(0, int(row["on_hand"]) - int(row["reserved"]))
    is_avail = bool(row["is_available"])
    return {
        "item_id": int(row["id"]),
        "name": str(row["name"]),
        "price_paise": int(row["price_paise"]),
        "is_available": is_avail,
        "stock_available": available_qty,
        "requested_qty": qty,
        "can_fulfill": is_avail and available_qty >= qty,
    }
