"""Seed initial development data for SmartCanteen safely and idempotently."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import bcrypt

from db_helpers import DEFAULT_DB_PATH, get_connection, immediate_transaction, init_schema


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


DEMO_USERS = [
    ("Student One", "student01@demo.local", "STUDENT", 1, 100.0, 4, 4),
    ("Student Two", "student02@demo.local", "STUDENT", 1, 95.0, 5, 5),
    ("Student Seven (Low Reliability)", "student07@demo.local", "STUDENT", 1, 45.0, 4, 4),
    ("Inactive Student", "inactive@demo.local", "STUDENT", 0, 100.0, 4, 4),
    ("Staff One", "staff01@demo.local", "STAFF", 1, 100.0, 3, 3),
    ("Kitchen Operator", "kitchen01@demo.local", "KITCHEN", 1, 100.0, None, None),
    ("Admin User", "admin01@demo.local", "ADMIN", 1, 100.0, None, None),
]


def seed_database(db_path: str | Path = DEFAULT_DB_PATH, *, include_demo_ready_order: bool = True) -> None:
    init_schema(db_path)
    conn = get_connection(db_path)
    now = datetime.now(timezone.utc)
    now_iso = _utc_iso(now)

    try:
        with immediate_transaction(conn):
            demo_pw_hash = _hash_password("demo123")
            for name, email, role, is_active, rel, w_to, w_back in DEMO_USERS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO users (
                        name, email, password_hash, role, is_active,
                        reliability_score, walk_to_canteen_min, walk_back_min,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (name, email, demo_pw_hash, role, is_active, rel, w_to, w_back, now_iso, now_iso),
                )

            # System configuration defaults (fractional handover_min=0.5, 3 counters -> capacity 30)
            configs = [
                ("slot_minutes", "5", "Duration of each pickup slot in minutes"),
                ("counters", "3", "Number of active pickup counters per lane"),
                ("handover_min", "0.5", "Expected handover time in minutes (supports fractional values)"),
                ("offline_pct", "20", "Percentage of slot capacity reserved for offline walk-in floor"),
                ("prep_workload_capacity_min", "60", "Shared kitchen prep workload capacity per slot (minutes)"),
                ("counter_workload_capacity_sec", "480", "Counter workload capacity per slot per lane (seconds)"),
                ("station_workload_capacity_min", "40", "Default per-station prep workload capacity per slot (minutes)"),
                ("reservation_hold_minutes", "5", "Minutes a HELD slot reservation stays valid before expiry"),
                ("grace_min", "15", "Pickup grace period in minutes after order becomes READY"),
                ("max_hold_minutes", "45", "Maximum safe food holding window in minutes"),
                ("bita_safety_buffer_min", "2", "Safety buffer in minutes for BITA slack calculation"),
                ("default_walk_to_canteen_min", "4", "Default walking time to canteen when user timetable unavailable"),
                ("default_walk_back_min", "4", "Default walking time back from canteen"),
                ("default_break_duration_min", "30", "Default break duration when timetable unavailable"),
                ("no_show_reliability_penalty", "10", "Reliability score deduction per no-show"),
                ("min_reliability_for_priority", "50", "Minimum reliability score for BITA bonus"),
                ("reliability_threshold", "60", "Reliability score below which full prepay & max 2 items apply"),
                ("ai_pending_action_ttl_min", "10", "Minutes before an AI pending action expires"),
                ("break_windows", "10:30-10:50,12:30-13:20", "Daily campus break windows (HH:MM-HH:MM)"),
                ("min_final_slot_min", "3", "Minimum remainder minutes to create an exceptional final slot"),
                ("campus_tz_offset_minutes", "330", "Campus local timezone offset from UTC in minutes (+05:30 = 330)"),
            ]
            for key, value, desc in configs:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO system_config (key, value, description, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (key, value, desc, now_iso),
                )

            # In-place update if an older seed left integer handover_min='2' and counters='2'
            conn.execute(
                "UPDATE system_config SET value = '0.5', updated_at = ? WHERE key = 'handover_min' AND value = '2'",
                (now_iso,),
            )
            conn.execute(
                "UPDATE system_config SET value = '3', updated_at = ? WHERE key = 'counters' AND value = '2'",
                (now_iso,),
            )

            # Kitchen stations
            stations = [
                ("Dosa Grill", 40.0),
                ("Beverage Counter", 30.0),
                ("Main Kitchen", 50.0),
            ]
            for name, max_prep in stations:
                conn.execute(
                    "INSERT OR IGNORE INTO kitchen_stations (name, max_prep_minutes, is_active) VALUES (?, ?, 1)",
                    (name, max_prep),
                )

            station_rows = {
                r["name"]: r["id"]
                for r in conn.execute("SELECT id, name FROM kitchen_stations").fetchall()
            }

            # Menu items + Inventory
            existing_items = conn.execute("SELECT COUNT(*) AS cnt FROM menu_items").fetchone()["cnt"]
            if existing_items == 0:
                menu_items = [
                    ("Masala Dosa", "Dosa", 4500, 1, 0, 4.0, 20.0, station_rows["Dosa Grill"], 45, 25),
                    ("Plain Dosa", "Dosa", 3500, 1, 0, 3.0, 15.0, station_rows["Dosa Grill"], 45, 20),
                    ("Filter Coffee", "Beverages", 2000, 1, 0, 1.5, 10.0, station_rows["Beverage Counter"], 30, 40),
                    ("Masala Chai", "Beverages", 1500, 1, 0, 1.5, 10.0, station_rows["Beverage Counter"], 30, 50),
                    ("Veg Pulao", "Meals", 6500, 1, 0, 2.5, 20.0, station_rows["Main Kitchen"], 60, 30),
                    ("Paneer Roll", "Snacks", 5500, 1, 1, 5.0, 20.0, station_rows["Main Kitchen"], 45, 15),
                ]
                for (
                    name,
                    cat,
                    price,
                    avail,
                    cto,
                    prep,
                    c_sec,
                    st_id,
                    safe_hold,
                    stock,
                ) in menu_items:
                    cur = conn.execute(
                        """
                        INSERT INTO menu_items (
                            name, category, price_paise, is_available, cook_to_order,
                            prep_time_min, counter_service_sec, station_id, safe_hold_minutes, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (name, cat, price, avail, cto, prep, c_sec, st_id, safe_hold, now_iso),
                    )
                    item_id = cur.lastrowid
                    conn.execute(
                        "INSERT INTO inventory (menu_item_id, on_hand, reserved, updated_at) VALUES (?, ?, 0, ?)",
                        (item_id, stock, now_iso),
                    )

            # Relative upcoming slots if pickup_slots is empty (kept for test determinism at any hour)
            existing_slots = conn.execute("SELECT COUNT(*) AS cnt FROM pickup_slots").fetchone()["cnt"]
            if existing_slots == 0:
                base_time = now.replace(second=0, microsecond=0) + timedelta(minutes=5)
                for lane in ("STUDENT", "STAFF"):
                    cap = 30 if lane == "STUDENT" else 15
                    for i in range(12):
                        starts = base_time + timedelta(minutes=i * 5)
                        ends = starts + timedelta(minutes=5)
                        is_final = 1 if i == 11 else 0
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO pickup_slots (
                                lane, starts_at, ends_at, capacity, booked, offline_booked,
                                status, is_exceptional_final
                            ) VALUES (?, ?, ?, ?, 0, 0, 'OPEN', ?)
                            """,
                            (lane, _utc_iso(starts), _utc_iso(ends), cap, is_final),
                        )

            # One NO_SHOW-eligible READY order for rescue demo (only if requested and none exists yet)
            no_show_cutoff_iso = _utc_iso(now - timedelta(minutes=16))
            existing_ready_eligible = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM orders
                WHERE status = 'READY' AND ready_at IS NOT NULL AND ready_at <= ?
                """,
                (no_show_cutoff_iso,),
            ).fetchone()["cnt"]
            if include_demo_ready_order and existing_ready_eligible == 0:
                demo_user = conn.execute(
                    "SELECT id FROM users WHERE email = 'student02@demo.local'"
                ).fetchone()
                demo_item = conn.execute(
                    "SELECT id, name, price_paise, station_id, prep_time_min, counter_service_sec FROM menu_items ORDER BY id ASC LIMIT 1"
                ).fetchone()
                demo_slot = conn.execute(
                    "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' ORDER BY id ASC LIMIT 1"
                ).fetchone()
                if demo_user is not None and demo_item is not None and demo_slot is not None:
                    ready_iso = _utc_iso(now - timedelta(minutes=20))
                    created_iso = _utc_iso(now - timedelta(minutes=30))
                    o_cur = conn.execute(
                        """
                        INSERT INTO orders (
                            user_id, lane, status, total_paise, slot_id, ready_at, created_at, updated_at
                        ) VALUES (?, 'STUDENT', 'READY', ?, ?, ?, ?, ?)
                        """,
                        (
                            int(demo_user["id"]),
                            int(demo_item["price_paise"]),
                            int(demo_slot["id"]),
                            ready_iso,
                            created_iso,
                            ready_iso,
                        ),
                    )
                    demo_order_id = int(o_cur.lastrowid)
                    conn.execute(
                        """
                        INSERT INTO order_items (
                            order_id, menu_item_id, item_name_snapshot, unit_price_paise,
                            qty, line_total_paise, station_id, prep_time_min_snapshot,
                            counter_service_sec_snapshot
                        ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)
                        """,
                        (
                            demo_order_id,
                            int(demo_item["id"]),
                            str(demo_item["name"]),
                            int(demo_item["price_paise"]),
                            int(demo_item["price_paise"]),
                            demo_item["station_id"],
                            float(demo_item["prep_time_min"]),
                            float(demo_item["counter_service_sec"]),
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO order_status_history (
                            order_id, from_status, to_status, changed_by, reason, created_at
                        ) VALUES (?, 'PREPARING', 'READY', NULL, 'Seeded no-show eligible READY order for rescue demo', ?)
                        """,
                        (demo_order_id, ready_iso),
                    )

            # Simulated analytics record
            existing_sim = conn.execute("SELECT COUNT(*) AS cnt FROM simulation_runs").fetchone()["cnt"]
            if existing_sim == 0:
                conn.execute(
                    """
                    INSERT INTO simulation_runs (
                        name, label, baseline_avg_wait_min, baseline_avg_queue_len,
                        smart_avg_wait_min, smart_avg_queue_len, notes, created_at
                    ) VALUES (?, 'SIMULATED', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "Campus Lunch Peak Discrete-Event Simulation",
                        18.4,
                        24.6,
                        7.8,
                        9.2,
                        "Simulated comparison between unscheduled walk-in queues and SmartCanteen BITA + slot allocation",
                        now_iso,
                    ),
                )
    finally:
        conn.close()


if __name__ == "__main__":
    seed_database()
    print(f"Seeded database safely at {DEFAULT_DB_PATH}")
    print("Demo credentials (password: demo123):")
    for name, email, role, is_active, rel, _, _ in DEMO_USERS:
        status_label = "ACTIVE" if is_active else "INACTIVE"
        print(f"  - {email:<24} role={role:<8} reliability={rel:<5} status={status_label}")
