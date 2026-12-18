"""No-show detection, reliability scoring, and safe food rescue offer creation."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from app.db import immediate_transaction
from app.services.config_service import get_typed_config
from app.services.notification_service import notify_user
from app.utils.datetime_utils import parse_utc_iso, to_utc_iso, utc_now, utc_now_iso


def process_no_shows(conn: sqlite3.Connection) -> int:
    """Flag READY orders past grace_min, apply reliability penalties, and create safe rescue offers."""
    cfg = get_typed_config(conn)
    grace_min = int(cfg["grace_min"])
    max_hold_min = int(cfg["max_hold_minutes"])
    penalty = float(cfg["no_show_reliability_penalty"])

    now = utc_now()
    cutoff_iso = to_utc_iso(now - timedelta(minutes=grace_min))

    candidates = conn.execute(
        """
        SELECT id, user_id, ready_at, total_paise
        FROM orders
        WHERE status = 'READY'
          AND ready_at IS NOT NULL
          AND ready_at <= ?
        ORDER BY ready_at ASC, id ASC
        """,
        (cutoff_iso,),
    ).fetchall()

    processed = 0
    for cand in candidates:
        order_id = int(cand["id"])
        user_id = int(cand["user_id"])
        ready_at_dt = parse_utc_iso(str(cand["ready_at"]))
        now_iso = utc_now_iso()

        with immediate_transaction(conn):
            cur = conn.execute(
                """
                UPDATE orders
                SET status = 'NO_SHOW_FLAGGED', updated_at = ?
                WHERE id = ? AND status = 'READY'
                """,
                (now_iso, order_id),
            )
            if cur.rowcount == 0:
                continue

            conn.execute(
                """
                UPDATE pickup_tokens
                SET status = 'EXPIRED'
                WHERE order_id = ? AND status = 'ACTIVE'
                """,
                (order_id,),
            )
            conn.execute(
                """
                UPDATE users
                SET reliability_score = MAX(0.0, reliability_score - ?),
                    no_show_count = no_show_count + 1,
                    updated_at = ?
                WHERE id = ?
                """,
                (penalty, now_iso, user_id),
            )
            conn.execute(
                """
                INSERT INTO order_status_history (
                    order_id, from_status, to_status, changed_by, reason, created_at
                ) VALUES (?, 'READY', 'NO_SHOW_FLAGGED', NULL, 'Pickup grace period expired', ?)
                """,
                (order_id, now_iso),
            )
            notify_user(
                conn,
                user_id=user_id,
                event_type="NO_SHOW_FLAGGED",
                message=f"Order #{order_id} was flagged as a no-show after the {grace_min}-minute grace period.",
            )

            # Food safety verification before offering rescue
            existing_offer = conn.execute(
                "SELECT id FROM rescue_offers WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if existing_offer is None:
                items = conn.execute(
                    """
                    SELECT oi.menu_item_id, oi.item_name_snapshot, oi.qty, oi.unit_price_paise,
                           m.safe_hold_minutes
                    FROM order_items oi
                    JOIN menu_items m ON m.id = oi.menu_item_id
                    WHERE oi.order_id = ?
                    ORDER BY oi.id ASC
                    """,
                    (order_id,),
                ).fetchall()
                if items:
                    min_safe_hold = min(int(r["safe_hold_minutes"]) for r in items)
                    effective_hold_min = min(min_safe_hold, max_hold_min)
                    safe_until_dt = ready_at_dt + timedelta(minutes=effective_hold_min)

                    # Only create a rescue offer if the food is still strictly within its safe holding period
                    if safe_until_dt > now:
                        safe_until_iso = to_utc_iso(safe_until_dt)
                        first_item = items[0]
                        total_qty = sum(int(r["qty"]) for r in items)
                        label = (
                            str(first_item["item_name_snapshot"])
                            if len(items) == 1
                            else f"{first_item['item_name_snapshot']} + {len(items) - 1} more"
                        )
                        discounted_price = max(100, int(int(cand["total_paise"]) * 0.5))
                        conn.execute(
                            """
                            INSERT INTO rescue_offers (
                                order_id, menu_item_id, item_name, qty, price_paise,
                                status, expires_at, safe_until, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?)
                            """,
                            (
                                order_id,
                                int(first_item["menu_item_id"]),
                                label,
                                total_qty,
                                discounted_price,
                                safe_until_iso,
                                safe_until_iso,
                                now_iso,
                                now_iso,
                            ),
                        )

            processed += 1

    return processed
