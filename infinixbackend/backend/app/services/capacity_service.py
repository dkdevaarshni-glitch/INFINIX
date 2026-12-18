"""Workload-based kitchen, station, and counter capacity validation."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import Any

from app.utils.datetime_utils import utc_now_iso


@dataclass(frozen=True)
class OrderWorkload:
    prep_load_min: float
    counter_load_sec: float
    station_loads: dict[int | None, tuple[float, float]]  # station_id -> (prep_min, counter_sec)


def compute_order_workload(conn: sqlite3.Connection, order_id: int) -> OrderWorkload:
    """Compute kitchen prep, station, and counter workloads from order item snapshots."""
    rows = conn.execute(
        """
        SELECT station_id, qty, prep_time_min_snapshot, counter_service_sec_snapshot
        FROM order_items
        WHERE order_id = ?
        """,
        (order_id,),
    ).fetchall()

    total_prep = 0.0
    total_counter = 0.0
    station_loads: dict[int | None, tuple[float, float]] = {}

    for row in rows:
        qty = int(row["qty"])
        prep = float(row["prep_time_min_snapshot"]) * qty
        counter = float(row["counter_service_sec_snapshot"]) * qty
        st_id = int(row["station_id"]) if row["station_id"] is not None else None

        total_prep += prep
        total_counter += counter
        prev_prep, prev_counter = station_loads.get(st_id, (0.0, 0.0))
        station_loads[st_id] = (prev_prep + prep, prev_counter + counter)

    return OrderWorkload(
        prep_load_min=total_prep,
        counter_load_sec=total_counter,
        station_loads=station_loads,
    )


def get_existing_slot_workloads(
    conn: sqlite3.Connection,
    *,
    slot_id: int,
    starts_at: str,
    ends_at: str,
) -> tuple[float, float, dict[int, float]]:
    """Query active HELD+CONFIRMED prep load (cross-lane), counter load (per-slot), and station loads."""
    prep_row = conn.execute(
        """
        SELECT COALESCE(SUM(w.prep_load_min), 0.0) AS total_prep
        FROM workload_reservations w
        JOIN pickup_slots s ON s.id = w.slot_id
        WHERE w.status IN ('HELD', 'CONFIRMED')
          AND s.starts_at < ?
          AND s.ends_at > ?
        """,
        (ends_at, starts_at),
    ).fetchone()
    existing_prep = float(prep_row["total_prep"]) if prep_row is not None else 0.0

    counter_row = conn.execute(
        """
        SELECT COALESCE(SUM(counter_load_sec), 0.0) AS total_counter
        FROM workload_reservations
        WHERE slot_id = ?
          AND status IN ('HELD', 'CONFIRMED')
        """,
        (slot_id,),
    ).fetchone()
    existing_counter = float(counter_row["total_counter"]) if counter_row is not None else 0.0

    station_rows = conn.execute(
        """
        SELECT w.station_id, COALESCE(SUM(w.prep_load_min), 0.0) AS station_prep
        FROM workload_reservations w
        JOIN pickup_slots s ON s.id = w.slot_id
        WHERE w.status IN ('HELD', 'CONFIRMED')
          AND w.station_id IS NOT NULL
          AND s.starts_at < ?
          AND s.ends_at > ?
        GROUP BY w.station_id
        """,
        (ends_at, starts_at),
    ).fetchall()
    station_existing = {int(r["station_id"]): float(r["station_prep"]) for r in station_rows}

    return existing_prep, existing_counter, station_existing


def check_slot_capacity_and_workload(
    conn: sqlite3.Connection,
    *,
    slot: sqlite3.Row,
    workload: OrderWorkload,
    cfg: dict[str, Any],
) -> tuple[bool, str | None, dict[str, Any]]:
    """Validate slot occupancy, offline floor, shared prep load, station load, and counter load."""
    capacity = int(slot["capacity"])
    booked = int(slot["booked"])
    offline_floor = math.ceil(capacity * (cfg["offline_pct"] / 100.0))
    online_limit = capacity - offline_floor

    if slot["status"] != "OPEN" or booked >= online_limit:
        return (
            False,
            "Slot capacity or offline demand floor reached.",
            {"capacity": capacity, "booked": booked, "online_limit": online_limit},
        )

    existing_prep, existing_counter, station_existing = get_existing_slot_workloads(
        conn,
        slot_id=int(slot["id"]),
        starts_at=str(slot["starts_at"]),
        ends_at=str(slot["ends_at"]),
    )

    prep_cap = (
        float(slot["prep_capacity_min"])
        if slot["prep_capacity_min"] is not None
        else float(cfg["prep_workload_capacity_min"])
    )
    projected_prep = existing_prep + workload.prep_load_min
    if projected_prep > prep_cap + 1e-9:
        return (
            False,
            "Shared kitchen prep workload capacity exceeded for this slot.",
            {"projected_prep_min": projected_prep, "prep_capacity_min": prep_cap},
        )

    counter_cap = (
        float(slot["counter_capacity_sec"])
        if slot["counter_capacity_sec"] is not None
        else float(cfg["counter_workload_capacity_sec"])
    )
    projected_counter = existing_counter + workload.counter_load_sec
    if projected_counter > counter_cap + 1e-9:
        return (
            False,
            "Pickup counter workload capacity exceeded for this slot.",
            {"projected_counter_sec": projected_counter, "counter_capacity_sec": counter_cap},
        )

    for st_id, (st_prep, _) in workload.station_loads.items():
        if st_id is None:
            continue
        st_row = conn.execute(
            "SELECT id, name, max_prep_minutes, is_active FROM kitchen_stations WHERE id = ?",
            (st_id,),
        ).fetchone()
        if st_row is None or not bool(st_row["is_active"]):
            return False, "Required kitchen station is inactive or unavailable.", {"station_id": st_id}
        st_cap = min(float(st_row["max_prep_minutes"]), float(cfg["station_workload_capacity_min"]))
        projected_st = station_existing.get(st_id, 0.0) + st_prep
        if projected_st > st_cap + 1e-9:
            return (
                False,
                f"Kitchen station '{st_row['name']}' workload capacity exceeded for this slot.",
                {"station_id": st_id, "projected_station_prep_min": projected_st, "station_capacity_min": st_cap},
            )

    return True, None, {"existing_prep_min": existing_prep, "existing_counter_sec": existing_counter}


def record_workload_reservation(
    conn: sqlite3.Connection,
    *,
    reservation_id: int,
    order_id: int,
    slot_id: int,
    lane: str,
    workload: OrderWorkload,
) -> None:
    """Persist per-station workload reservation rows (zero double counting)."""
    now_iso = utc_now_iso()
    for st_id, (prep_min, counter_sec) in workload.station_loads.items():
        conn.execute(
            """
            INSERT INTO workload_reservations (
                reservation_id, order_id, slot_id, lane, station_id,
                prep_load_min, counter_load_sec, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'HELD', ?)
            """,
            (reservation_id, order_id, slot_id, lane, st_id, prep_min, counter_sec, now_iso),
        )


def confirm_workload_reservation(conn: sqlite3.Connection, *, reservation_id: int) -> None:
    """Mark workload reservations CONFIRMED upon payment."""
    conn.execute(
        """
        UPDATE workload_reservations
        SET status = 'CONFIRMED'
        WHERE reservation_id = ? AND status = 'HELD'
        """,
        (reservation_id,),
    )


def release_workload_reservation(conn: sqlite3.Connection, *, reservation_id: int) -> None:
    """Release workload reservations upon expiration or cancellation."""
    conn.execute(
        """
        UPDATE workload_reservations
        SET status = 'RELEASED'
        WHERE reservation_id = ? AND status IN ('HELD', 'CONFIRMED')
        """,
        (reservation_id,),
    )
