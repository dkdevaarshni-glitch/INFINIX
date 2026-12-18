"""Administrative simulated and real operational analytics service."""

from __future__ import annotations

import sqlite3

from app.exceptions import NotFoundError
from app.schemas.admin import (
    AnalyticsSummaryResponse,
    InventoryAnalyticsStats,
    OperationalAnalyticsResponse,
    OrderAnalyticsStats,
    RescueAnalyticsStats,
    SimulationMetrics,
    SlotAnalyticsStats,
    WorkloadAnalyticsStats,
)


def get_analytics_summary(conn: sqlite3.Connection) -> AnalyticsSummaryResponse:
    """Return latest stored discrete-event simulation comparison explicitly labelled SIMULATED."""
    row = conn.execute(
        """
        SELECT
            label,
            baseline_avg_wait_min,
            baseline_avg_queue_len,
            smart_avg_wait_min,
            smart_avg_queue_len
        FROM simulation_runs
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()

    if row is None:
        raise NotFoundError("No simulation analytics records found in database.")

    return AnalyticsSummaryResponse(
        label="SIMULATED",
        baseline=SimulationMetrics(
            avg_wait_min=float(row["baseline_avg_wait_min"]),
            avg_queue_len=float(row["baseline_avg_queue_len"]),
        ),
        smart=SimulationMetrics(
            avg_wait_min=float(row["smart_avg_wait_min"]),
            avg_queue_len=float(row["smart_avg_queue_len"]),
        ),
    )


def get_operational_analytics(conn: sqlite3.Connection) -> OperationalAnalyticsResponse:
    """Compute real operational metrics from live database tables, labelled OPERATIONAL."""
    status_rows = conn.execute(
        """
        SELECT status, COUNT(*) AS cnt, COALESCE(SUM(total_paise), 0) AS sum_paise
        FROM orders
        GROUP BY status
        """
    ).fetchall()
    by_status: dict[str, int] = {}
    total_orders = 0
    revenue_paise = 0
    paid_statuses = {"CONFIRMED", "PREPARING", "READY", "COLLECTED", "NO_SHOW_FLAGGED"}
    for r in status_rows:
        st = str(r["status"])
        cnt = int(r["cnt"])
        by_status[st] = cnt
        total_orders += cnt
        if st in paid_statuses:
            revenue_paise += int(r["sum_paise"])

    inv_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_items,
            COALESCE(SUM(on_hand), 0) AS total_on_hand,
            COALESCE(SUM(reserved), 0) AS total_reserved,
            COALESCE(SUM(CASE WHEN (on_hand - reserved) <= 0 THEN 1 ELSE 0 END), 0) AS oos_items
        FROM inventory
        """
    ).fetchone()

    slot_row = conn.execute(
        """
        SELECT
            COUNT(*) AS open_slots,
            COALESCE(SUM(capacity), 0) AS total_capacity,
            COALESCE(SUM(booked), 0) AS total_booked
        FROM pickup_slots
        WHERE status = 'OPEN'
        """
    ).fetchone()
    total_cap = int(slot_row["total_capacity"])
    total_booked = int(slot_row["total_booked"])
    util_pct = round((total_booked / total_cap) * 100.0, 2) if total_cap > 0 else 0.0

    rescue_rows = conn.execute(
        """
        SELECT status, COUNT(*) AS cnt
        FROM rescue_offers
        GROUP BY status
        """
    ).fetchall()
    rescue_counts = {str(r["status"]): int(r["cnt"]) for r in rescue_rows}

    wl_row = conn.execute(
        """
        SELECT
            COALESCE(SUM(prep_load_min), 0.0) AS active_prep,
            COALESCE(SUM(counter_load_sec), 0.0) AS active_counter
        FROM workload_reservations
        WHERE status IN ('HELD', 'CONFIRMED')
        """
    ).fetchone()

    return OperationalAnalyticsResponse(
        label="OPERATIONAL",
        orders=OrderAnalyticsStats(
            total_orders=total_orders,
            by_status=by_status,
            confirmed_or_later_revenue_paise=revenue_paise,
        ),
        inventory=InventoryAnalyticsStats(
            total_items=int(inv_row["total_items"]),
            total_on_hand=int(inv_row["total_on_hand"]),
            total_reserved=int(inv_row["total_reserved"]),
            out_of_stock_items=int(inv_row["oos_items"]),
        ),
        slots=SlotAnalyticsStats(
            open_slots=int(slot_row["open_slots"]),
            total_capacity=total_cap,
            total_booked=total_booked,
            utilization_pct=util_pct,
        ),
        no_show_count=by_status.get("NO_SHOW_FLAGGED", 0),
        rescue=RescueAnalyticsStats(
            open_offers=rescue_counts.get("OPEN", 0),
            claimed_offers=rescue_counts.get("CLAIMED", 0),
            expired_offers=rescue_counts.get("EXPIRED", 0),
        ),
        workload=WorkloadAnalyticsStats(
            active_prep_load_min=round(float(wl_row["active_prep"]), 2),
            active_counter_load_sec=round(float(wl_row["active_counter"]), 2),
        ),
    )
