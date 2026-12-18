"""Pickup-slot capacity, lanes, expiration release, and occupancy reconciliation tests."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    cancel_order,
    cleanup_expired_reservations,
    create_order,
    managed_conn,
    reconcile_slot_occupancy,
    reserve_pickup_slot,
    utc_now_iso,
)
from seed import seed_database  # noqa: E402


def test_seeded_slots_dates_lanes_and_capacities() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "slots.db", reset=True)
        with managed_conn(db_path) as conn:
            dates = conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date").fetchall()
            assert len(dates) == 2

            caps = {
                r["lane"]: r["cap"]
                for r in conn.execute(
                    "SELECT lane, MAX(capacity) AS cap FROM pickup_slots WHERE is_exceptional_final = 0 GROUP BY lane"
                ).fetchall()
            }
            assert caps == {"STUDENT": 30, "STAFF": 6, "OFFLINE": 10}

            low_slot = conn.execute(
                "SELECT capacity, is_exceptional_final FROM pickup_slots WHERE is_exceptional_final = 1"
            ).fetchone()
            assert low_slot is not None and int(low_slot["capacity"]) == 2


def test_slot_full_lane_mismatch_and_expiration() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "slot_book.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            staff01 = conn.execute("SELECT id FROM users WHERE email = 'staff01@demo.local'").fetchone()["id"]
            tea_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Tea'").fetchone()["id"]

            low_slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE is_exceptional_final = 1 LIMIT 1"
            ).fetchone()["id"]
            staff_slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STAFF' LIMIT 1"
            ).fetchone()["id"]

            # Lane mismatch rejected
            o_s = create_order(conn, s01, "STUDENT", [{"menu_item_id": tea_id, "qty": 1}], "slot-mismatch-1")
            with pytest.raises(SmartCanteenDBError) as exc_lane:
                reserve_pickup_slot(conn, o_s["order_id"], s01, staff_slot_id, "slot-res-mismatch")
            assert exc_lane.value.code == "VALIDATION_ERROR"

            # Book capacity 2 slot twice
            t0 = utc_now_iso(0)
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": tea_id, "qty": 1}], "slot-cap-1", now_utc=t0)
            o2 = create_order(conn, s01, "STUDENT", [{"menu_item_id": tea_id, "qty": 1}], "slot-cap-2", now_utc=t0)
            o3 = create_order(conn, s07, "STUDENT", [{"menu_item_id": tea_id, "qty": 1}], "slot-cap-3", now_utc=t0)

            reserve_pickup_slot(conn, o1["order_id"], s01, low_slot_id, "sr-1", hold_ttl_sec=60, now_utc=t0)
            reserve_pickup_slot(conn, o2["order_id"], s01, low_slot_id, "sr-2", hold_ttl_sec=60, now_utc=t0)

            with pytest.raises(SmartCanteenDBError) as exc_full:
                reserve_pickup_slot(conn, o3["order_id"], s07, low_slot_id, "sr-3", hold_ttl_sec=60, now_utc=t0)
            assert exc_full.value.code == "SLOT_FULL"

            # Check unique constraint on (service_date, lane, starts_at)
            dup_row = conn.execute("SELECT service_date, lane, starts_at, ends_at FROM pickup_slots WHERE id = ?", (low_slot_id,)).fetchone()
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO pickup_slots (service_date, lane, starts_at, ends_at, duration_min, capacity) VALUES (?, ?, ?, ?, 5, 10)",
                    (dup_row["service_date"], dup_row["lane"], dup_row["starts_at"], dup_row["ends_at"]),
                )

            # Cancel o1 -> frees 1 spot; then o3 can reserve
            cancel_order(conn, o1["order_id"], s01)
            reserve_pickup_slot(conn, o3["order_id"], s07, low_slot_id, "sr-3-retry", hold_ttl_sec=60, now_utc=t0)

            # Expire remaining 2 holds -> booked returns to 0
            cleanup_expired_reservations(conn, now_utc=utc_now_iso(120))
            slot_after = conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (low_slot_id,)).fetchone()
            assert int(slot_after["booked"]) == 0
            assert reconcile_slot_occupancy(conn) == []
