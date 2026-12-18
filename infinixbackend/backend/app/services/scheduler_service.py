"""Idempotent background scheduler for reservation expiry, no-shows, and rescue cleanup."""

from __future__ import annotations

import logging
import sqlite3
import threading

from apscheduler.schedulers.background import BackgroundScheduler

from app.db import get_connection, immediate_transaction
from app.services.capacity_service import release_workload_reservation
from app.services.config_service import get_typed_config
from app.services.inventory_service import release_inventory_for_order
from app.services.notification_service import notify_user_once
from app.services.no_show_service import process_no_shows
from app.utils.datetime_utils import to_utc_iso, utc_now, utc_now_iso

logger = logging.getLogger("smartcanteen.scheduler")

_scheduler_lock = threading.Lock()
_scheduler: BackgroundScheduler | None = None


def expire_held_reservations(conn: sqlite3.Connection) -> int:
    """Expire HELD reservations past expires_at and release slot, inventory, and workload."""
    now_iso = utc_now_iso()
    expired_rows = conn.execute(
        """
        SELECT id, order_id, slot_id
        FROM slot_reservations
        WHERE status = 'HELD'
          AND expires_at <= ?
        ORDER BY expires_at ASC, id ASC
        """,
        (now_iso,),
    ).fetchall()

    count = 0
    for row in expired_rows:
        res_id = int(row["id"])
        order_id = int(row["order_id"])
        slot_id = int(row["slot_id"])
        tx_now = utc_now_iso()

        with immediate_transaction(conn):
            cur = conn.execute(
                """
                UPDATE slot_reservations
                SET status = 'EXPIRED', updated_at = ?
                WHERE id = ? AND status = 'HELD'
                """,
                (tx_now, res_id),
            )
            if cur.rowcount == 0:
                continue

            conn.execute(
                """
                UPDATE pickup_slots
                SET booked = MAX(0, booked - 1)
                WHERE id = ?
                """,
                (slot_id,),
            )
            release_inventory_for_order(
                conn,
                order_id=order_id,
                reason="RESERVATION_EXPIRED",
                actor_user_id=None,
            )
            release_workload_reservation(conn, reservation_id=res_id)

            order_cur = conn.execute(
                """
                UPDATE orders
                SET status = 'EXPIRED', updated_at = ?
                WHERE id = ? AND status = 'SLOT_HELD'
                """,
                (tx_now, order_id),
            )
            if order_cur.rowcount > 0:
                conn.execute(
                    """
                    INSERT INTO order_status_history (
                        order_id, from_status, to_status, changed_by, reason, created_at
                    ) VALUES (?, 'SLOT_HELD', 'EXPIRED', NULL, 'Held slot reservation expired', ?)
                    """,
                    (order_id, tx_now),
                )
            count += 1

    return count


def expire_rescue_offers(conn: sqlite3.Connection) -> int:
    """Expire OPEN rescue offers past expires_at or safe_until."""
    now_iso = utc_now_iso()
    with immediate_transaction(conn):
        cur = conn.execute(
            """
            UPDATE rescue_offers
            SET status = 'EXPIRED', updated_at = ?
            WHERE status = 'OPEN'
              AND (expires_at <= ? OR safe_until <= ?)
            """,
            (now_iso, now_iso, now_iso),
        )
        return int(cur.rowcount)


def expire_pending_ai_actions(conn: sqlite3.Connection) -> int:
    """Expire PENDING AI confirmation actions whose TTL has elapsed."""
    now_iso = utc_now_iso()
    with immediate_transaction(conn):
        cur = conn.execute(
            """
            UPDATE ai_pending_actions
            SET status = 'EXPIRED', resolved_at = ?
            WHERE status = 'PENDING'
              AND expires_at <= ?
            """,
            (now_iso, now_iso),
        )
        return int(cur.rowcount)


def send_pickup_reminders(conn: sqlite3.Connection) -> int:
    """Emit idempotent pickup reminders for CONFIRMED/READY orders approaching their slot window."""
    from datetime import timedelta

    cfg = get_typed_config(conn)
    lead_minutes = int(cfg["handover_min"]) + 5
    now = utc_now()
    now_iso = to_utc_iso(now)
    horizon_iso = to_utc_iso(now + timedelta(minutes=lead_minutes))

    rows = conn.execute(
        """
        SELECT o.id AS order_id, o.user_id, ps.starts_at, ps.ends_at
        FROM orders o
        JOIN pickup_slots ps ON ps.id = o.slot_id
        WHERE o.status IN ('CONFIRMED', 'READY')
          AND ps.ends_at > ?
          AND ps.starts_at <= ?
        ORDER BY ps.starts_at ASC, o.id ASC
        """,
        (now_iso, horizon_iso),
    ).fetchall()

    sent = 0
    if not rows:
        return 0
    with immediate_transaction(conn):
        for r in rows:
            oid = int(r["order_id"])
            uid = int(r["user_id"])
            created = notify_user_once(
                conn,
                user_id=uid,
                event_type="PICKUP_REMINDER",
                dedupe_marker=f"[Order #{oid}]",
                message=f"Pickup reminder for [Order #{oid}]: slot window {r['starts_at']} to {r['ends_at']}.",
            )
            if created:
                sent += 1
    return sent


def run_periodic_maintenance() -> None:
    """Run all periodic maintenance tasks once with short, isolated DB transactions."""
    conn = get_connection()
    try:
        expired_res = expire_held_reservations(conn)
        flagged_no_shows = process_no_shows(conn)
        expired_offers = expire_rescue_offers(conn)
        expired_ai = expire_pending_ai_actions(conn)
        reminders = send_pickup_reminders(conn)
        if expired_res or flagged_no_shows or expired_offers or expired_ai or reminders:
            logger.info(
                "Maintenance tick: expired_reservations=%d no_shows=%d expired_offers=%d expired_ai=%d reminders=%d",
                expired_res,
                flagged_no_shows,
                expired_offers,
                expired_ai,
                reminders,
            )
    except Exception:
        logger.exception("Error during periodic maintenance job")
    finally:
        conn.close()


def start_scheduler() -> None:
    """Start single-process background scheduler (idempotent guard)."""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None and _scheduler.running:
            return
        scheduler = BackgroundScheduler(timezone="UTC")
        scheduler.add_job(
            run_periodic_maintenance,
            "interval",
            seconds=30,
            id="smartcanteen_maintenance",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.start()
        _scheduler = scheduler
        logger.info("Started single-process background maintenance scheduler (30s interval)")


def stop_scheduler() -> None:
    """Shutdown background scheduler cleanly."""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None:
            if _scheduler.running:
                _scheduler.shutdown(wait=False)
            _scheduler = None
