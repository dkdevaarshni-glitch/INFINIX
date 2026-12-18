"""
Idempotent database initialization and demonstration seeding script for SmartCanteen.

Usage:
    python database/seed.py --reset
    python database/seed.py --db-path database/smartcanteen.db
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Allow running directly as `python database/seed.py` from repo root
sys.path.insert(0, str(Path(__file__).resolve().parent))

from db_helpers import (  # noqa: E402
    DEFAULT_DB_PATH,
    begin_immediate,
    check_database_integrity,
    hash_password,
    hash_qr_secret,
    init_db,
    managed_conn,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reconcile_workload,
    resolve_db_path,
    utc_now_iso,
)

# Campus local timezone: IST (UTC+05:30)
CAMPUS_TZ = timezone(timedelta(hours=5, minutes=30))

DEMO_USERS = [
    ("student01@demo.local", "Aarav Sharma", "STUDENT", 100),
    ("student07@demo.local", "Riya Verma", "STUDENT", 45),
    ("staff01@demo.local", "Prof. Vikram Nair", "STAFF", 100),
    ("kitchen01@demo.local", "Chef Ramesh Kulkarni", "KITCHEN", 100),
    ("admin01@demo.local", "Ananya Rao", "ADMIN", 100),
]

KITCHEN_STATIONS = [
    ("TAWA", 600, 1),
    ("FRYER", 600, 1),
    ("BEVERAGE", 600, 1),
    ("COLD_FOOD", 600, 1),
]

MENU_CATEGORIES = [
    ("South Indian", "Hot dosas, idlis, and tawa specials", 1),
    ("Meals & Rice", "Freshly cooked rice bowls and combo meals", 2),
    ("Snacks & Bakery", "Crispy snacks and quick sandwiches", 3),
    ("Beverages", "Hot tea, coffee, and chilled refreshers", 4),
]

# (name, category_name, description, price_paise, prep_elapsed_sec, cook_to_order, max_hold_min, on_hand, station, workload_sec_per_unit, counter_sec_per_order)
MENU_ITEMS = [
    ("Dosa", "South Indian", "Classic crispy plain dosa with chutney and sambar", 4500, 120, 1, 10, 40, "TAWA", 35, 20),
    ("Masala Dosa", "South Indian", "Golden dosa stuffed with spiced potato masala", 6500, 150, 1, 10, 35, "TAWA", 45, 20),
    ("Idli", "South Indian", "Steamed rice cakes (2 pcs) with sambar and chutney", 3500, 45, 0, 30, 60, "TAWA", 10, 15),
    ("Medu Vada", "South Indian", "Crispy lentil doughnuts (2 pcs) with sambar", 4000, 90, 0, 25, 30, "FRYER", 15, 15),
    ("Fried rice", "Meals & Rice", "Wok-tossed vegetable fried rice", 8500, 180, 1, 15, 25, "TAWA", 50, 25),
    ("Paneer Pulao", "Meals & Rice", "Fragrant spiced basmati rice with paneer cubes", 9500, 90, 0, 35, 20, "TAWA", 15, 25),
    ("Samosa", "Snacks & Bakery", "Crisp spiced potato pastry (2 pcs)", 3000, 60, 0, 45, 50, "FRYER", 10, 12),
    ("Vada Pav", "Snacks & Bakery", "Mumbai style spiced potato slider", 2500, 60, 0, 30, 45, "FRYER", 12, 12),
    ("Sandwich", "Snacks & Bakery", "Grilled vegetable cheese sandwich", 5500, 120, 0, 20, 28, "COLD_FOOD", 25, 18),
    ("Veg Puff", "Snacks & Bakery", "Flaky baked puff pastry (limited batch)", 3000, 30, 0, 40, 2, "COLD_FOOD", 8, 12),
    ("Tea", "Beverages", "Freshly brewed masala chai", 1500, 30, 0, 20, 100, "BEVERAGE", 8, 10),
    ("Coffee", "Beverages", "Hot South Indian filter coffee", 2500, 40, 0, 20, 80, "BEVERAGE", 10, 10),
    ("Cold Coffee", "Beverages", "Chilled blended coffee", 5000, 60, 0, 15, 30, "BEVERAGE", 18, 15),
    ("Lemon Juice", "Beverages", "Freshly squeezed sweet & salted lime cooler", 2000, 25, 0, 30, 40, "COLD_FOOD", 8, 10),
]

SYSTEM_CONFIG_DEFAULTS = {
    "slot_minutes": "5",
    "counters_student": "3",
    "handover_min_student": "0.5",
    "counters_staff": "1",
    "handover_min_staff": "0.75",
    "counters_offline": "1",
    "handover_min_offline": "0.5",
    "offline_pct": "0.2",
    "grace_min": "10",
    "prep_capacity_min": "30",
    "counter_capacity_sec": "900",
    "campus_utc_offset_min": "330",
    "offline_release_lead_min": "15",
    "min_final_slot_min": "3",
    "cook_buffer_min": "3",
    "kitchen_util_target_pct": "85",
    "batch_cutoff_min": "45",
    "hold_extension_max": "1",
    "bita.base": "50",
    "bita.u_max": "30",
    "bita.a_per_min": "0.5",
    "bita.a_max": "20",
    "bita.slack_ref": "15",
    "reliability.start_score": "100",
    "reliability.no_show_delta": "-15",
    "reliability.collected_delta": "5",
    "reliability.restriction_threshold": "60",
    "refund.pct": "0.5",
    "refund.max_per_user_per_week": "1",
}

SCHEDULING_RULES = [
    ("break_slack_urgency", 1.5, {"slack_threshold_min": 15, "max_boost": 30.0}),
    ("order_aging_boost", 0.8, {"per_minute_wait": 0.5, "cap": 20.0}),
    ("reliability_modifier", 1.0, {"low_score_threshold": 50, "penalty": -10.0}),
    ("station_load_balance", 1.2, {"target_utilization": 0.85}),
]


def _compute_lane_capacity(counters: int, slot_minutes: int, handover_min: float) -> int:
    return counters * math.floor(slot_minutes / handover_min)


def _local_to_utc_iso(local_date: datetime.date, hour: int, minute: int) -> str:
    local_dt = datetime(local_date.year, local_date.month, local_date.day, hour, minute, 0, tzinfo=CAMPUS_TZ)
    return local_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_database(db_path: str | Path | None = None, reset: bool = False) -> Path:
    resolved = init_db(db_path=db_path, reset=reset)
    now_utc = utc_now_iso()
    now_local = datetime.now(CAMPUS_TZ)
    today_local = now_local.date()
    tomorrow_local = today_local + timedelta(days=1)

    with managed_conn(resolved) as conn:
        with begin_immediate(conn):
            # 1. Demo users + reliability
            demo_pw_hash = hash_password("demo123")
            user_ids: dict[str, int] = {}
            for email, name, role, reliability_score in DEMO_USERS:
                existing_user = conn.execute(
                    "SELECT id FROM users WHERE email = ?", (email,)
                ).fetchone()
                if existing_user is None:
                    cur = conn.execute(
                        """
                        INSERT INTO users (email, password_hash, name, role, is_active, email_verified, created_at, updated_at)
                        VALUES (?, ?, ?, ?, 1, 1, ?, ?)
                        """,
                        (email, demo_pw_hash, name, role, now_utc, now_utc),
                    )
                    uid = int(cur.lastrowid)
                else:
                    uid = int(existing_user["id"])
                    conn.execute(
                        "UPDATE users SET name = ?, role = ?, is_active = 1, updated_at = ? WHERE id = ?",
                        (name, role, now_utc, uid),
                    )
                user_ids[email] = uid
                conn.execute(
                    """
                    INSERT INTO user_reliability (user_id, score, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET score = excluded.score, updated_at = excluded.updated_at
                    """,
                    (uid, reliability_score, now_utc),
                )

            admin_id = user_ids["admin01@demo.local"]

            # 2. Kitchen stations
            for st_name, cap_sec, avail in KITCHEN_STATIONS:
                conn.execute(
                    """
                    INSERT INTO kitchen_stations (station_name, capacity_sec, is_available)
                    VALUES (?, ?, ?)
                    ON CONFLICT(station_name) DO UPDATE SET
                        capacity_sec = excluded.capacity_sec,
                        is_available = excluded.is_available
                    """,
                    (st_name, cap_sec, avail),
                )

            # 3. System configuration
            for key, value in SYSTEM_CONFIG_DEFAULTS.items():
                conn.execute(
                    """
                    INSERT INTO system_config (key, value, updated_by, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_by = excluded.updated_by,
                        updated_at = excluded.updated_at
                    """,
                    (key, value, admin_id, now_utc),
                )

            # 4. Menu categories
            cat_ids: dict[str, int] = {}
            for cname, cdesc, order_idx in MENU_CATEGORIES:
                row = conn.execute("SELECT id FROM menu_categories WHERE name = ?", (cname,)).fetchone()
                if row is None:
                    cur = conn.execute(
                        """
                        INSERT INTO menu_categories (name, description, is_active, display_order, created_at)
                        VALUES (?, ?, 1, ?, ?)
                        """,
                        (cname, cdesc, order_idx, now_utc),
                    )
                    cat_ids[cname] = int(cur.lastrowid)
                else:
                    cat_ids[cname] = int(row["id"])

            # 5. Menu items, resource requirements, and inventory
            item_ids: dict[str, int] = {}
            for (
                iname,
                cname,
                idesc,
                price_paise,
                prep_sec,
                cook_to_order,
                max_hold_min,
                on_hand,
                station_name,
                w_per_unit,
                c_per_order,
            ) in MENU_ITEMS:
                cid = cat_ids[cname]
                row = conn.execute("SELECT id FROM menu_items WHERE name = ?", (iname,)).fetchone()
                if row is None:
                    cur = conn.execute(
                        """
                        INSERT INTO menu_items (
                            category_id, name, description, price_paise, prep_elapsed_sec,
                            cook_to_order, max_hold_minutes, is_available, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (cid, iname, idesc, price_paise, prep_sec, cook_to_order, max_hold_min, now_utc, now_utc),
                    )
                    mid = int(cur.lastrowid)
                else:
                    mid = int(row["id"])
                item_ids[iname] = mid

                conn.execute(
                    """
                    INSERT INTO menu_item_resource_requirements (
                        menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order
                    )
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(menu_item_id, station_name) DO UPDATE SET
                        workload_sec_per_unit = excluded.workload_sec_per_unit,
                        counter_workload_sec_per_order = excluded.counter_workload_sec_per_order
                    """,
                    (mid, station_name, w_per_unit, c_per_order),
                )

                inv_row = conn.execute("SELECT menu_item_id FROM inventory WHERE menu_item_id = ?", (mid,)).fetchone()
                if inv_row is None:
                    conn.execute(
                        """
                        INSERT INTO inventory (menu_item_id, on_hand, reserved, updated_at)
                        VALUES (?, ?, 0, ?)
                        """,
                        (mid, on_hand, now_utc),
                    )
                    conn.execute(
                        """
                        INSERT INTO inventory_movements (
                            menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                        )
                        VALUES (?, 'RESTOCK', ?, 'SEED', NULL, 'Initial seed inventory', ?, ?)
                        """,
                        (mid, on_hand, admin_id, now_utc),
                    )

            # 6. Pickup slots for today and tomorrow across STUDENT, STAFF, OFFLINE
            slot_min = int(SYSTEM_CONFIG_DEFAULTS["slot_minutes"])
            lane_capacities = {
                "STUDENT": _compute_lane_capacity(
                    int(SYSTEM_CONFIG_DEFAULTS["counters_student"]),
                    slot_min,
                    float(SYSTEM_CONFIG_DEFAULTS["handover_min_student"]),
                ),
                "STAFF": _compute_lane_capacity(
                    int(SYSTEM_CONFIG_DEFAULTS["counters_staff"]),
                    slot_min,
                    float(SYSTEM_CONFIG_DEFAULTS["handover_min_staff"]),
                ),
                "OFFLINE": _compute_lane_capacity(
                    int(SYSTEM_CONFIG_DEFAULTS["counters_offline"]),
                    slot_min,
                    float(SYSTEM_CONFIG_DEFAULTS["handover_min_offline"]),
                ),
            }

            windows = [
                ((10, 30), 4),   # 10:30 - 10:50 (4 x 5 min)
                ((12, 30), 10),  # 12:30 - 13:20 (10 x 5 min)
            ]

            for service_dt in (today_local, tomorrow_local):
                service_date_str = service_dt.strftime("%Y-%m-%d")
                for (start_h, start_m), count in windows:
                    for idx in range(count):
                        offset_m = idx * slot_min
                        s_total_m = start_h * 60 + start_m + offset_m
                        e_total_m = s_total_m + slot_min
                        sh, sm = divmod(s_total_m, 60)
                        eh, em = divmod(e_total_m, 60)
                        starts_utc = _local_to_utc_iso(service_dt, sh, sm)
                        ends_utc = _local_to_utc_iso(service_dt, eh, em)

                        for lane, cap in lane_capacities.items():
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO pickup_slots (
                                    service_date, lane, starts_at, ends_at, duration_min,
                                    capacity, booked, is_exceptional_final, status, created_at
                                )
                                VALUES (?, ?, ?, ?, ?, ?, 0, 0, 'OPEN', ?)
                                """,
                                (service_date_str, lane, starts_utc, ends_utc, slot_min, cap, now_utc),
                            )

                # Break periods for BITA scheduling
                for b_name, (bh1, bm1), (bh2, bm2) in [
                    ("Morning Break", (10, 30), (10, 50)),
                    ("Lunch Break", (12, 30), (13, 20)),
                ]:
                    b_start = _local_to_utc_iso(service_dt, bh1, bm1)
                    b_end = _local_to_utc_iso(service_dt, bh2, bm2)
                    exists_bp = conn.execute(
                        "SELECT id FROM break_periods WHERE service_date = ? AND name = ?",
                        (service_date_str, b_name),
                    ).fetchone()
                    if exists_bp is None:
                        conn.execute(
                            """
                            INSERT INTO break_periods (name, service_date, starts_at, ends_at, target_role, created_at)
                            VALUES (?, ?, ?, ?, 'ALL', ?)
                            """,
                            (b_name, service_date_str, b_start, b_end, now_utc),
                        )

            # One low-capacity demonstration slot (today 13:20-13:25, STUDENT, capacity=2, is_exceptional_final=1)
            low_start = _local_to_utc_iso(today_local, 13, 20)
            low_end = _local_to_utc_iso(today_local, 13, 25)
            conn.execute(
                """
                INSERT OR IGNORE INTO pickup_slots (
                    service_date, lane, starts_at, ends_at, duration_min,
                    capacity, booked, is_exceptional_final, status, created_at
                )
                VALUES (?, 'STUDENT', ?, ?, 5, 2, 0, 1, 'OPEN', ?)
                """,
                (today_local.strftime("%Y-%m-%d"), low_start, low_end, now_utc),
            )

            # 7. Timetable entries & scheduling rules for BITA
            s01_id = user_ids["student01@demo.local"]
            s07_id = user_ids["student07@demo.local"]
            for uid, dow, code, st_l, en_l, bldg in [
                (s01_id, today_local.weekday(), "CS301", "09:30", "10:30", "Block A"),
                (s01_id, today_local.weekday(), "CS305", "10:50", "12:30", "Block B"),
                (s07_id, today_local.weekday(), "EC204", "09:30", "10:30", "Block C"),
                (s07_id, today_local.weekday(), "EC210", "11:00", "12:30", "Block C"),
            ]:
                exists_tt = conn.execute(
                    "SELECT id FROM timetable_entries WHERE user_id = ? AND day_of_week = ? AND course_code = ?",
                    (uid, dow, code),
                ).fetchone()
                if exists_tt is None:
                    conn.execute(
                        """
                        INSERT INTO timetable_entries (user_id, day_of_week, course_code, starts_at_local, ends_at_local, building, is_active, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (uid, dow, code, st_l, en_l, bldg, now_utc, now_utc),
                    )

            for rname, rweight, rparams in SCHEDULING_RULES:
                conn.execute(
                    """
                    INSERT INTO scheduling_rules (rule_name, weight, parameters_json, is_active, updated_at)
                    VALUES (?, ?, ?, 1, ?)
                    ON CONFLICT(rule_name) DO UPDATE SET
                        weight = excluded.weight,
                        parameters_json = excluded.parameters_json,
                        updated_at = excluded.updated_at
                    """,
                    (rname, rweight, json.dumps(rparams, sort_keys=True), now_utc),
                )

            # 8. Seed two OPEN food rescue offers (from realistic no-show source orders)
            rescue_specs = [
                ("seed-rescue-order-1", s07_id, "Sandwich", 1, 5500, 3000, 30, 45),
                ("seed-rescue-order-2", s07_id, "Samosa", 2, 3000, 1800, 25, 40),
            ]
            past_pickup = (datetime.now(timezone.utc) - timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
            past_grace = (datetime.now(timezone.utc) - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
            past_detected = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")

            for idem_key, uid, item_name, qty, orig_price, rescue_price, exp_min, safe_min in rescue_specs:
                existing_order = conn.execute(
                    "SELECT id FROM orders WHERE idempotency_key = ?", (idem_key,)
                ).fetchone()
                if existing_order is None:
                    mid = item_ids[item_name]
                    cur_o = conn.execute(
                        """
                        INSERT INTO orders (user_id, lane, status, total_paise, idempotency_key, booked_at, created_at, updated_at)
                        VALUES (?, 'STUDENT', 'NO_SHOW_FLAGGED', ?, ?, ?, ?, ?)
                        """,
                        (uid, orig_price * qty, idem_key, past_pickup, past_pickup, past_detected),
                    )
                    oid = int(cur_o.lastrowid)
                    conn.execute(
                        """
                        INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
                        VALUES (?, NULL, 'NO_SHOW_FLAGGED', ?, 'Seeded unclaimed no-show order for food rescue', ?)
                        """,
                        (oid, admin_id, past_detected),
                    )
                    cur_oi = conn.execute(
                        """
                        INSERT INTO order_items (
                            order_id, menu_item_id, item_name_snapshot, qty, unit_price_paise, preparation_snapshot_json, created_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (oid, mid, item_name, qty, orig_price, json.dumps({"seeded": True}), past_pickup),
                    )
                    oi_id = int(cur_oi.lastrowid)
                    conn.execute(
                        """
                        INSERT INTO no_show_records (
                            order_id, user_id, scheduled_pickup_at, grace_deadline_at, detected_at,
                            status, reliability_impact, resolution, created_at
                        )
                        VALUES (?, ?, ?, ?, ?, 'FLAGGED', -15, 'Listed on food rescue marketplace', ?)
                        """,
                        (oid, uid, past_pickup, past_grace, past_detected, past_detected),
                    )
                    expires_utc = utc_now_iso(offset_seconds=exp_min * 60)
                    safe_until_utc = utc_now_iso(offset_seconds=safe_min * 60)
                    conn.execute(
                        """
                        INSERT INTO rescue_offers (
                            order_item_id, item_name, qty, price_paise, safe_until, expires_at, status, created_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?)
                        """,
                        (oi_id, item_name, qty, rescue_price, safe_until_utc, expires_utc, now_utc),
                    )

            # 9. Seed architecture-wide sample records on yesterday's local service date
            # (keeps today's and tomorrow's pickup slots and token counters starting cleanly at #1)
            kitchen_id = user_ids["kitchen01@demo.local"]
            yesterday_local = today_local - timedelta(days=1)
            yest_date_str = yesterday_local.strftime("%Y-%m-%d")
            yest_utc = _local_to_utc_iso(yesterday_local, 12, 40)
            yest_end_utc = _local_to_utc_iso(yesterday_local, 12, 45)
            sample_slot = conn.execute(
                """
                SELECT id, service_date, starts_at, ends_at
                FROM pickup_slots
                WHERE lane = 'STUDENT' AND is_exceptional_final = 0
                ORDER BY starts_at ASC LIMIT 1 OFFSET 2
                """
            ).fetchone()

            demo_ord_key = "seed-demo-collected-1"
            if conn.execute("SELECT id FROM orders WHERE idempotency_key = ?", (demo_ord_key,)).fetchone() is None:
                idli_id = item_ids["Idli"]
                idli_price = 3500
                cur_demo_o = conn.execute(
                    """
                    INSERT INTO orders (user_id, lane, status, total_paise, pickup_slot_id, idempotency_key, booked_at, created_at, updated_at)
                    VALUES (?, 'STUDENT', 'COLLECTED', ?, NULL, ?, ?, ?, ?)
                    """,
                    (s01_id, idli_price, demo_ord_key, yest_utc, yest_utc, yest_utc),
                )
                demo_oid = int(cur_demo_o.lastrowid)
                for frm, to_st, act, rsn in (
                    (None, "PLACED", s01_id, "Seeded historical order created"),
                    ("PLACED", "SLOT_HELD", s01_id, "Seeded historical BITA slot held"),
                    ("SLOT_HELD", "CONFIRMED", s01_id, "Seeded historical mock payment"),
                    ("CONFIRMED", "PREPARING", kitchen_id, "Seeded historical prep started"),
                    ("PREPARING", "READY", kitchen_id, "Seeded historical order ready"),
                    ("READY", "COLLECTED", kitchen_id, "Seeded historical QR collected"),
                ):
                    conn.execute(
                        "INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (demo_oid, frm, to_st, act, rsn, yest_utc),
                    )
                demo_oi_id = int(
                    conn.execute(
                        """
                        INSERT INTO order_items (order_id, menu_item_id, item_name_snapshot, qty, unit_price_paise, preparation_snapshot_json, created_at)
                        VALUES (?, ?, 'Idli', 1, ?, ?, ?)
                        """,
                        (
                            demo_oid,
                            idli_id,
                            idli_price,
                            json.dumps({"prep_elapsed_sec": 45, "cook_to_order": False, "max_hold_minutes": 30, "resources": [{"station_name": "TAWA", "workload_sec_per_unit": 10, "counter_workload_sec_per_order": 15}]}),
                            yest_utc,
                        ),
                    ).lastrowid
                )
                conn.execute(
                    "UPDATE inventory SET on_hand = on_hand - 1, updated_at = ? WHERE menu_item_id = ? AND on_hand >= 1",
                    (yest_utc, idli_id),
                )
                conn.execute(
                    "INSERT INTO inventory_reservations (order_id, menu_item_id, quantity, status, expires_at, created_at, updated_at) VALUES (?, ?, 1, 'CONSUMED', ?, ?, ?)",
                    (demo_oid, idli_id, yest_end_utc, yest_utc, yest_utc),
                )
                conn.execute(
                    "INSERT INTO inventory_movements (menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at) VALUES (?, 'CONSUME', 1, 'ORDER', ?, 'Seeded historical collected order', ?, ?)",
                    (idli_id, demo_oid, kitchen_id, yest_utc),
                )

                tawa_id = int(conn.execute("SELECT id FROM kitchen_stations WHERE station_name = 'TAWA'").fetchone()["id"])
                conn.execute(
                    "INSERT INTO station_assignments (order_item_id, station_id, assigned_workload_sec, status, created_at) VALUES (?, ?, 10, 'COMPLETED', ?)",
                    (demo_oi_id, tawa_id, yest_utc),
                )
                if sample_slot is not None:
                    conn.execute(
                        "INSERT INTO preparation_batches (station_id, slot_id, status, planned_start_at, planned_end_at, created_at) VALUES (?, ?, 'PLANNED', ?, ?, ?)",
                        (tawa_id, sample_slot["id"], sample_slot["starts_at"], sample_slot["ends_at"], now_utc),
                    )
                conn.execute(
                    "INSERT INTO payments (order_id, amount_paise, provider, status, idempotency_key, callback_ref, created_at, updated_at) VALUES (?, ?, 'MOCK', 'SUCCEEDED', 'seed-demo-pay-1', 'mock_seed_1', ?, ?)",
                    (demo_oid, idli_price, yest_utc, yest_utc),
                )
                conn.execute(
                    "INSERT INTO tokens (order_id, token_no, service_date, lane, qr_secret_hash, status, collected_by, created_at, collected_at) VALUES (?, 1, ?, 'STUDENT', ?, 'COLLECTED', ?, ?, ?)",
                    (demo_oid, yest_date_str, hash_qr_secret("seed-demo-qr-secret-1"), kitchen_id, yest_utc, yest_utc),
                )
                conn.execute(
                    """
                    INSERT INTO bita_decision_logs (
                        user_id, order_id, slack_min, base_priority, urgency_boost,
                        reliability_adjustment, reliability_score_snapshot, aging_adjustment,
                        final_priority, feasible, selected_slot_id, candidate_slots_json, reasoning, decided_at
                    )
                    VALUES (?, ?, 12.5, 50.0, 18.0, 0.0, 100, 1.5, 69.5, 1, NULL, ?, ?, ?)
                    """,
                    (
                        s01_id,
                        demo_oid,
                        json.dumps([{"service_date": yest_date_str, "remaining_cap": 30}]),
                        "Historical BITA decision log for yesterday lunch break.",
                        yest_utc,
                    ),
                )
                conn.execute(
                    "INSERT INTO feedback (user_id, order_id, rating, comments, created_at) VALUES (?, ?, 5, 'Hot idlis and zero queue wait!', ?)",
                    (s01_id, demo_oid, yest_utc),
                )
                conn.execute(
                    "INSERT INTO notifications (user_id, notification_type, title, message, reference_type, reference_id, is_read, created_at) VALUES (?, 'ORDER_CONFIRMED', 'Order Collected', 'Seeded historical order collected.', 'ORDER', ?, 1, ?)",
                    (s01_id, demo_oid, yest_utc),
                )

            if conn.execute("SELECT id FROM ai_conversations WHERE session_reference = 'seed-ai-sess-1'").fetchone() is None:
                conv_id = int(
                    conn.execute(
                        "INSERT INTO ai_conversations (user_id, session_reference, created_at, updated_at) VALUES (?, 'seed-ai-sess-1', ?, ?)",
                        (s01_id, now_utc, now_utc),
                    ).lastrowid
                )
                conn.execute(
                    "INSERT INTO ai_messages (conversation_id, sender_type, message, created_at) VALUES (?, 'USER', 'What slots are open during lunch break?', ?)",
                    (conv_id, now_utc),
                )
                conn.execute(
                    "INSERT INTO ai_messages (conversation_id, sender_type, message, created_at) VALUES (?, 'ASSISTANT', 'Lunch slots between 12:30 and 13:20 IST have open capacity.', ?)",
                    (conv_id, now_utc),
                )

            if conn.execute("SELECT id FROM complaints WHERE description LIKE 'Seeded demo%'").fetchone() is None:
                conn.execute(
                    "INSERT INTO complaints (user_id, order_id, category, description, status, resolution, assigned_admin_id, created_at, updated_at) VALUES (?, NULL, 'OTHER', 'Seeded demo feedback inquiry regarding masala spice level.', 'RESOLVED', 'Shared preference with kitchen lead.', ?, ?, ?)",
                    (s07_id, admin_id, now_utc, now_utc),
                )

            # 10. Seed baseline reliability event for student07 (100 - 55 = 45) & 1 demo calendar exception
            if conn.execute("SELECT COUNT(*) FROM reliability_events WHERE user_id = ?", (s07_id,)).fetchone()[0] == 0:
                conn.execute(
                    "INSERT INTO reliability_events (user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at) "
                    "VALUES (?, NULL, 'NO_SHOW', -55, 45, 'Seeded historical reliability baseline (prior missed pickups)', ?, ?)",
                    (s07_id, admin_id, now_utc),
                )
            exc_date = (today_local + timedelta(days=3)).strftime('%Y-%m-%d')
            if conn.execute("SELECT COUNT(*) FROM calendar_exceptions WHERE title = 'Demo Exam Half Day'").fetchone()[0] == 0:
                conn.execute(
                    "INSERT INTO calendar_exceptions (exception_type, title, date_from, date_to, priority, closed, "
                    "break_pattern_json, capacity_multiplier, version, is_active, created_by, created_at, updated_at) "
                    "VALUES ('HALF_DAY', 'Demo Exam Half Day', ?, ?, 200, 0, ?, 0.8, 1, 1, ?, ?, ?)",
                    (exc_date, exc_date, json.dumps([{'break_id': 'B1', 'start': '10:30', 'end': '10:50'}]), admin_id, now_utc, now_utc),
                )

    return resolved


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize and seed the SmartCanteen SQLite database.")
    parser.add_argument("--reset", action="store_true", help="Delete and recreate the database before seeding.")
    parser.add_argument("--db-path", type=str, default=None, help="Path to SQLite database file.")
    args = parser.parse_args()

    target_path = resolve_db_path(args.db_path)
    seeded_path = seed_database(db_path=target_path, reset=args.reset)

    with managed_conn(seeded_path) as conn:
        integrity = check_database_integrity(conn)
        slot_mismatches = reconcile_slot_occupancy(conn)
        inv_mismatches = reconcile_inventory(conn)
        wl_mismatches = reconcile_workload(conn)
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        menu_count = conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0]
        slot_count = conn.execute("SELECT COUNT(*) FROM pickup_slots").fetchone()[0]
        rescue_count = conn.execute("SELECT COUNT(*) FROM rescue_offers WHERE status = 'OPEN'").fetchone()[0]

    print(f"Database seeded successfully at: {seeded_path}")
    print(f"Users: {user_count}, Menu items: {menu_count}, Slots: {slot_count}, Open rescue offers: {rescue_count}")
    print(f"Integrity OK: {integrity['ok']} (WAL={integrity['journal_mode']}, FK={integrity['foreign_keys_enabled']})")
    print(f"Slot mismatches: {len(slot_mismatches)}, Inventory mismatches: {len(inv_mismatches)}, Workload mismatches: {len(wl_mismatches)}")
    return 0 if integrity["ok"] and not slot_mismatches and not inv_mismatches and not wl_mismatches else 1


if __name__ == "__main__":
    raise SystemExit(main())
