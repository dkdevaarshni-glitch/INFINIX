"""Kitchen station workload, shared cross-lane physical capacity, counter load, and reconciliation tests."""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    begin_immediate,
    cancel_order,
    create_order,
    managed_conn,
    reconcile_slot_occupancy,
    reconcile_workload,
    reserve_pickup_slot,
)
from seed import seed_database  # noqa: E402


def test_parallel_stations_and_workload_capacity_rollback() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "workload.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            dosa_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"]
            tea_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Tea'").fetchone()["id"]
            slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 LIMIT 1"
            ).fetchone()["id"]

            # Reduce TAWA station capacity_sec to 100 so parallel BEVERAGE remains allowed while TAWA caps out
            with begin_immediate(conn):
                conn.execute("UPDATE kitchen_stations SET capacity_sec = 100 WHERE station_name = 'TAWA'")

            o1 = create_order(
                conn,
                s01,
                "STUDENT",
                [{"menu_item_id": dosa_id, "qty": 2}, {"menu_item_id": tea_id, "qty": 3}],
                "wl-o1",
            )
            reserve_pickup_slot(conn, o1["order_id"], s01, slot_id, "wl-sr1")

            st_loads = {
                r["station_name"]: int(r["workload_sec"])
                for r in conn.execute(
                    """
                    SELECT ks.station_name, ssw.workload_sec
                    FROM slot_station_workload ssw
                    JOIN kitchen_stations ks ON ks.id = ssw.station_id
                    WHERE ssw.slot_id = ?
                    """,
                    (slot_id,),
                ).fetchall()
            }
            assert st_loads["TAWA"] == 70
            assert st_loads["BEVERAGE"] == 24

            o2 = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "wl-o2")
            with pytest.raises(SmartCanteenDBError) as exc:
                reserve_pickup_slot(conn, o2["order_id"], s01, slot_id, "wl-sr2")
            assert exc.value.code == "WORKLOAD_LIMIT_EXCEEDED"

            slot_booked = conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()["booked"]
            assert int(slot_booked) == 1
            assert reconcile_slot_occupancy(conn) == []
            assert reconcile_workload(conn) == []

            cancel_order(conn, o1["order_id"], s01)
            sw = conn.execute(
                "SELECT prep_workload_sec, counter_workload_sec FROM slot_workload WHERE slot_id = ?",
                (slot_id,),
            ).fetchone()
            assert int(sw["prep_workload_sec"]) == 0
            assert int(sw["counter_workload_sec"]) == 0
            assert reconcile_workload(conn) == []


def test_shared_kitchen_capacity_across_all_three_lanes() -> None:
    """Simultaneous bookings in STUDENT, STAFF, and OFFLINE must share physical window station capacity."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "shared_wl.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            staff01 = conn.execute("SELECT id FROM users WHERE email = 'staff01@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            dosa_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"]

            # Pick one physical time window (service_date + starts_at) present across all 3 lanes
            win = conn.execute(
                "SELECT service_date, starts_at FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at DESC LIMIT 1"
            ).fetchone()
            lane_slots = {
                r["lane"]: int(r["id"])
                for r in conn.execute(
                    "SELECT id, lane FROM pickup_slots WHERE service_date = ? AND starts_at = ?",
                    (win["service_date"], win["starts_at"]),
                ).fetchall()
            }
            assert set(lane_slots.keys()) == {"STUDENT", "STAFF", "OFFLINE"}

            # Set TAWA capacity_sec to 105s (= max 3 Dosas total across ALL 3 lanes combined: 3 * 35 = 105)
            with begin_immediate(conn):
                conn.execute("UPDATE kitchen_stations SET capacity_sec = 105 WHERE station_name = 'TAWA'")

            # Create 9 orders (3 per lane, 1 Dosa each)
            orders = []
            for idx in range(9):
                lane = ("STUDENT", "STAFF", "OFFLINE")[idx % 3]
                uid = s01 if lane == "STUDENT" else (staff01 if lane == "STAFF" else kitchen)
                o = create_order(conn, uid, lane, [{"menu_item_id": dosa_id, "qty": 1}], f"sh-ord-{idx}")
                orders.append((uid, o["order_id"], lane_slots[lane], idx))

        barrier = threading.Barrier(9)
        outcomes: list[str] = []
        lock = threading.Lock()

        def worker(uid: int, oid: int, sid: int, idx: int) -> None:
            barrier.wait()
            try:
                with managed_conn(db_path, timeout_ms=10000) as tconn:
                    reserve_pickup_slot(tconn, oid, uid, sid, f"sh-sr-{idx}")
                with lock:
                    outcomes.append("OK")
            except SmartCanteenDBError as exc:
                with lock:
                    outcomes.append(exc.code)

        threads = [threading.Thread(target=worker, args=spec) for spec in orders]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert outcomes.count("OK") == 3
        assert outcomes.count("WORKLOAD_LIMIT_EXCEEDED") == 6

        with managed_conn(db_path) as conn:
            shared = conn.execute(
                """
                SELECT wsw.workload_sec, wsw.capacity_sec
                FROM window_station_workload wsw
                JOIN kitchen_stations ks ON ks.id = wsw.station_id
                WHERE wsw.service_date = ? AND wsw.starts_at = ? AND ks.station_name = 'TAWA'
                """,
                (win["service_date"], win["starts_at"]),
            ).fetchone()
            assert int(shared["workload_sec"]) == 105
            assert int(shared["workload_sec"]) <= int(shared["capacity_sec"])
            assert reconcile_workload(conn) == []
            assert reconcile_slot_occupancy(conn) == []
