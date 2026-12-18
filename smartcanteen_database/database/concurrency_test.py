"""
Real multithreaded SQLite concurrency verification suite for SmartCanteen.

Tests run against an isolated file-backed SQLite database in WAL mode using
independent per-thread connections and BEGIN IMMEDIATE transactions.

Usage:
    python database/concurrency_test.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import multiprocessing
import threading
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    begin_immediate,
    check_database_integrity,
    claim_rescue_offer,
    create_order,
    hash_password,
    init_db,
    managed_conn,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reserve_pickup_slot,
    utc_now_iso,
)


def _setup_temp_db(tmp_dir: Path) -> tuple[Path, dict[str, int]]:
    db_path = tmp_dir / "concurrency_test.db"
    init_db(db_path=db_path, reset=True)
    now = utc_now_iso()
    future_start = utc_now_iso(offset_seconds=3600)
    future_end = utc_now_iso(offset_seconds=3900)
    pw_hash = hash_password("test1234")

    with managed_conn(db_path) as conn:
        with begin_immediate(conn):
            for st in ("TAWA", "FRYER", "BEVERAGE", "COLD_FOOD"):
                conn.execute(
                    "INSERT INTO kitchen_stations (station_name, capacity_sec, is_available) VALUES (?, 3600, 1)",
                    (st,),
                )
            conn.execute(
                "INSERT INTO system_config (key, value) VALUES ('counter_capacity_sec', '10000')"
            )
            conn.execute(
                "INSERT INTO system_config (key, value) VALUES ('handover_min_student', '0.5')"
            )

            user_ids = []
            for idx in range(55):
                cur = conn.execute(
                    "INSERT INTO users (email, password_hash, name, role, is_active) VALUES (?, ?, ?, 'STUDENT', 1)",
                    (f"conc_user_{idx}@test.local", pw_hash, f"User {idx}"),
                )
                uid = int(cur.lastrowid)
                conn.execute("INSERT INTO user_reliability (user_id, score) VALUES (?, 100)", (uid,))
                user_ids.append(uid)

            cat_id = int(
                conn.execute(
                    "INSERT INTO menu_categories (name, display_order) VALUES ('Test Cat', 1)"
                ).lastrowid
            )
            # Item 1: plenty of stock for slot capacity test
            item_plenty = int(
                conn.execute(
                    """
                    INSERT INTO menu_items (
                        category_id, name, price_paise, prep_elapsed_sec, cook_to_order, max_hold_minutes, is_available
                    )
                    VALUES (?, 'Conc Dosa', 4000, 30, 0, 30, 1)
                    """,
                    (cat_id,),
                ).lastrowid
            )
            conn.execute(
                "INSERT INTO menu_item_resource_requirements (menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order) VALUES (?, 'TAWA', 5, 5)",
                (item_plenty,),
            )
            conn.execute(
                "INSERT INTO inventory (menu_item_id, on_hand, reserved, updated_at) VALUES (?, 500, 0, ?)",
                (item_plenty, now),
            )

            # Item 2: exactly 5 units in stock for Test B
            item_five = int(
                conn.execute(
                    """
                    INSERT INTO menu_items (
                        category_id, name, price_paise, prep_elapsed_sec, cook_to_order, max_hold_minutes, is_available
                    )
                    VALUES (?, 'Conc Puff', 3000, 20, 0, 30, 1)
                    """,
                    (cat_id,),
                ).lastrowid
            )
            conn.execute(
                "INSERT INTO menu_item_resource_requirements (menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order) VALUES (?, 'COLD_FOOD', 5, 5)",
                (item_five,),
            )
            conn.execute(
                "INSERT INTO inventory (menu_item_id, on_hand, reserved, updated_at) VALUES (?, 5, 0, ?)",
                (item_five, now),
            )

            # Slot A: capacity 10
            slot_a = int(
                conn.execute(
                    """
                    INSERT INTO pickup_slots (service_date, lane, starts_at, ends_at, duration_min, capacity, booked, status)
                    VALUES ('2026-12-19', 'STUDENT', ?, ?, 5, 10, 0, 'OPEN')
                    """,
                    (future_start, future_end),
                ).lastrowid
            )

            # Slot C: capacity 20 for idempotency test
            slot_c_start = utc_now_iso(offset_seconds=7200)
            slot_c_end = utc_now_iso(offset_seconds=7500)
            slot_c = int(
                conn.execute(
                    """
                    INSERT INTO pickup_slots (service_date, lane, starts_at, ends_at, duration_min, capacity, booked, status)
                    VALUES ('2026-12-19', 'STUDENT', ?, ?, 5, 20, 0, 'OPEN')
                    """,
                    (slot_c_start, slot_c_end),
                ).lastrowid
            )

            # Rescue offer for Test D
            src_order = int(
                conn.execute(
                    """
                    INSERT INTO orders (user_id, lane, status, total_paise, idempotency_key)
                    VALUES (?, 'STUDENT', 'NO_SHOW_FLAGGED', 3000, 'conc-rescue-src')
                    """,
                    (user_ids[0],),
                ).lastrowid
            )
            src_oi = int(
                conn.execute(
                    """
                    INSERT INTO order_items (order_id, menu_item_id, item_name_snapshot, qty, unit_price_paise, preparation_snapshot_json)
                    VALUES (?, ?, 'Conc Puff', 1, 3000, '{}')
                    """,
                    (src_order, item_five),
                ).lastrowid
            )
            offer_id = int(
                conn.execute(
                    """
                    INSERT INTO rescue_offers (order_item_id, item_name, qty, price_paise, safe_until, expires_at, status)
                    VALUES (?, 'Conc Puff', 1, 1500, ?, ?, 'OPEN')
                    """,
                    (src_oi, utc_now_iso(3600), utc_now_iso(1800)),
                ).lastrowid
            )

    return db_path, {
        "user_count": 55,
        "item_plenty": item_plenty,
        "item_five": item_five,
        "slot_a": slot_a,
        "slot_c": slot_c,
        "offer_id": offer_id,
    }


def run_test_a_slot_capacity(db_path: Path, info: dict[str, int]) -> tuple[bool, str]:
    # Pre-create 50 PLACED orders for 50 distinct users
    order_pairs: list[tuple[int, int]] = []
    with managed_conn(db_path) as conn:
        user_rows = conn.execute("SELECT id FROM users ORDER BY id LIMIT 50").fetchall()
        for idx, urow in enumerate(user_rows):
            uid = int(urow["id"])
            res = create_order(
                conn,
                user_id=uid,
                lane="STUDENT",
                items=[{"menu_item_id": info["item_plenty"], "qty": 1}],
                idempotency_key=f"slot-conc-order-{idx}",
            )
            order_pairs.append((uid, res["order_id"]))

    barrier = threading.Barrier(50)
    results: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker(idx: int, uid: int, oid: int) -> None:
        barrier.wait()
        try:
            with managed_conn(db_path, timeout_ms=10000) as tconn:
                reserve_pickup_slot(
                    tconn,
                    order_id=oid,
                    user_id=uid,
                    slot_id=info["slot_a"],
                    idempotency_key=f"slot-conc-res-{idx}",
                )
            with lock:
                results.append(("OK", ""))
        except SmartCanteenDBError as exc:
            with lock:
                results.append(("ERR", exc.code))
        except Exception as exc:
            with lock:
                results.append(("EXC", repr(exc)))

    threads = [
        threading.Thread(target=worker, args=(idx, uid, oid))
        for idx, (uid, oid) in enumerate(order_pairs)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok_count = sum(1 for k, _ in results if k == "OK")
    slot_full_count = sum(1 for k, c in results if k == "ERR" and c == "SLOT_FULL")
    unexpected = [r for r in results if not (r[0] == "OK" or (r[0] == "ERR" and r[1] == "SLOT_FULL"))]

    with managed_conn(db_path) as conn:
        slot = conn.execute("SELECT capacity, booked FROM pickup_slots WHERE id = ?", (info["slot_a"],)).fetchone()
        active_res = conn.execute(
            "SELECT COUNT(*) FROM slot_reservations WHERE slot_id = ? AND status IN ('HELD', 'CONFIRMED', 'COLLECTED')",
            (info["slot_a"],),
        ).fetchone()[0]
        mismatches = reconcile_slot_occupancy(conn)

    passed = (
        ok_count == 10
        and slot_full_count == 40
        and not unexpected
        and int(slot["booked"]) == 10
        and int(slot["booked"]) <= int(slot["capacity"])
        and active_res == 10
        and len(mismatches) == 0
    )
    msg = (
        f"50 threads -> ok={ok_count}, SLOT_FULL={slot_full_count}, "
        f"booked={slot['booked']}/{slot['capacity']}, active_res={active_res}, unexpected={unexpected}"
    )
    return passed, msg


def run_test_b_inventory_capacity(db_path: Path, info: dict[str, int]) -> tuple[bool, str]:
    with managed_conn(db_path) as conn:
        user_rows = conn.execute("SELECT id FROM users ORDER BY id LIMIT 25").fetchall()
    user_ids = [int(r["id"]) for r in user_rows]

    barrier = threading.Barrier(25)
    results: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker(idx: int, uid: int) -> None:
        barrier.wait()
        try:
            with managed_conn(db_path, timeout_ms=10000) as tconn:
                create_order(
                    tconn,
                    user_id=uid,
                    lane="STUDENT",
                    items=[{"menu_item_id": info["item_five"], "qty": 1}],
                    idempotency_key=f"inv-conc-order-{idx}",
                )
            with lock:
                results.append(("OK", ""))
        except SmartCanteenDBError as exc:
            with lock:
                results.append(("ERR", exc.code))
        except Exception as exc:
            with lock:
                results.append(("EXC", repr(exc)))

    threads = [threading.Thread(target=worker, args=(idx, uid)) for idx, uid in enumerate(user_ids)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok_count = sum(1 for k, _ in results if k == "OK")
    oos_count = sum(1 for k, c in results if k == "ERR" and c == "OUT_OF_STOCK")
    unexpected = [r for r in results if not (r[0] == "OK" or (r[0] == "ERR" and r[1] == "OUT_OF_STOCK"))]

    with managed_conn(db_path) as conn:
        inv = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?", (info["item_five"],)).fetchone()
        mismatches = reconcile_inventory(conn)

    passed = (
        ok_count == 5
        and oos_count == 20
        and not unexpected
        and int(inv["reserved"]) == 5
        and int(inv["reserved"]) <= int(inv["on_hand"])
        and len(mismatches) == 0
    )
    msg = (
        f"25 threads -> ok={ok_count}, OUT_OF_STOCK={oos_count}, "
        f"reserved={inv['reserved']}/{inv['on_hand']}, mismatches={len(mismatches)}, unexpected={unexpected}"
    )
    return passed, msg


def run_test_c_duplicate_idempotency(db_path: Path, info: dict[str, int]) -> tuple[bool, str]:
    with managed_conn(db_path) as conn:
        uid = int(conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()["id"])
        order_res = create_order(
            conn,
            user_id=uid,
            lane="STUDENT",
            items=[{"menu_item_id": info["item_plenty"], "qty": 1}],
            idempotency_key="idem-test-order-parent",
        )
        oid = order_res["order_id"]

    shared_key = "idem-shared-booking-key-123"
    barrier = threading.Barrier(20)
    results: list[tuple[str, bool | str]] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait()
        try:
            with managed_conn(db_path, timeout_ms=10000) as tconn:
                res = reserve_pickup_slot(
                    tconn,
                    order_id=oid,
                    user_id=uid,
                    slot_id=info["slot_c"],
                    idempotency_key=shared_key,
                )
            with lock:
                results.append(("OK", bool(res["idempotent_replay"])))
        except SmartCanteenDBError as exc:
            with lock:
                results.append(("ERR", exc.code))
        except Exception as exc:
            with lock:
                results.append(("EXC", repr(exc)))

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok_count = sum(1 for k, _ in results if k == "OK")
    fresh_count = sum(1 for k, replay in results if k == "OK" and replay is False)
    replay_count = sum(1 for k, replay in results if k == "OK" and replay is True)

    with managed_conn(db_path) as conn:
        res_rows = conn.execute("SELECT COUNT(*) FROM slot_reservations WHERE order_id = ?", (oid,)).fetchone()[0]
        slot_booked = conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (info["slot_c"],)).fetchone()[0]

    passed = ok_count == 20 and fresh_count == 1 and replay_count == 19 and res_rows == 1 and slot_booked == 1
    msg = (
        f"20 threads -> ok={ok_count} (fresh={fresh_count}, replay={replay_count}), "
        f"slot_reservations={res_rows}, slot_booked={slot_booked}"
    )
    return passed, msg


def run_test_d_duplicate_rescue_claim(db_path: Path, info: dict[str, int]) -> tuple[bool, str]:
    with managed_conn(db_path) as conn:
        user_ids = [int(r["id"]) for r in conn.execute("SELECT id FROM users ORDER BY id LIMIT 25").fetchall()]

    barrier = threading.Barrier(25)
    results: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker(uid: int) -> None:
        barrier.wait()
        try:
            with managed_conn(db_path, timeout_ms=10000) as tconn:
                claim_rescue_offer(tconn, offer_id=info["offer_id"], user_id=uid)
            with lock:
                results.append(("OK", ""))
        except SmartCanteenDBError as exc:
            with lock:
                results.append(("ERR", exc.code))
        except Exception as exc:
            with lock:
                results.append(("EXC", repr(exc)))

    threads = [threading.Thread(target=worker, args=(uid,)) for uid in user_ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok_count = sum(1 for k, _ in results if k == "OK")
    taken_count = sum(1 for k, c in results if k == "ERR" and c == "OFFER_TAKEN")
    unexpected = [r for r in results if not (r[0] == "OK" or (r[0] == "ERR" and r[1] == "OFFER_TAKEN"))]

    with managed_conn(db_path) as conn:
        claims_count = conn.execute(
            "SELECT COUNT(*) FROM rescue_claims WHERE offer_id = ?", (info["offer_id"],)
        ).fetchone()[0]
        offer_status = conn.execute(
            "SELECT status FROM rescue_offers WHERE id = ?", (info["offer_id"],)
        ).fetchone()[0]

    passed = ok_count == 1 and taken_count == 24 and not unexpected and claims_count == 1 and offer_status == "CLAIMED"
    msg = (
        f"25 threads -> ok={ok_count}, OFFER_TAKEN={taken_count}, "
        f"rescue_claims={claims_count}, offer_status={offer_status}, unexpected={unexpected}"
    )
    return passed, msg



def _mp_slot_worker(db_path_str: str, slot_id: int, orders_slice: list[tuple[int, int]], barrier: Any, out_q: Any) -> None:
    barrier.wait()
    local_res: list[tuple[str, str]] = []
    for idx, (uid, oid) in enumerate(orders_slice):
        try:
            with managed_conn(Path(db_path_str), timeout_ms=10000) as pconn:
                reserve_pickup_slot(
                    pconn,
                    order_id=oid,
                    user_id=uid,
                    slot_id=slot_id,
                    idempotency_key=f"mp-slot-{os.getpid()}-{idx}",
                )
            local_res.append(("OK", ""))
        except SmartCanteenDBError as exc:
            local_res.append(("ERR", exc.code))
        except Exception as exc:
            local_res.append(("EXC", repr(exc)))
    out_q.put(local_res)


def run_test_e_multiprocess_slot_capacity(db_path: Path, info: dict[str, int]) -> tuple[bool, str]:
    """8 separate OS processes (no shared Python lock) racing for a capacity-6 slot across 80 orders."""
    now = utc_now_iso()
    mp_start, mp_end = utc_now_iso(10800), utc_now_iso(11100)
    with managed_conn(db_path) as conn:
        with begin_immediate(conn):
            mp_slot = int(conn.execute(
                "INSERT INTO pickup_slots (service_date, lane, starts_at, ends_at, duration_min, capacity, booked, status) "
                "VALUES ('2026-12-19', 'STUDENT', ?, ?, 5, 6, 0, 'OPEN')",
                (mp_start, mp_end),
            ).lastrowid)
        uid = int(conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()["id"])
        order_pairs: list[tuple[int, int]] = []
        for i in range(80):
            res = create_order(
                conn,
                user_id=uid,
                lane="STUDENT",
                items=[{"menu_item_id": info["item_plenty"], "qty": 1}],
                idempotency_key=f"mp-ord-{i}",
                now_utc=now,
            )
            order_pairs.append((uid, res["order_id"]))

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(8)
    out_q = ctx.Queue()
    procs = [
        ctx.Process(
            target=_mp_slot_worker,
            args=(str(db_path), mp_slot, order_pairs[i * 10:(i + 1) * 10], barrier, out_q),
        )
        for i in range(8)
    ]
    for p in procs:
        p.start()
    all_res: list[tuple[str, str]] = []
    for _ in range(8):
        all_res.extend(out_q.get())
    for p in procs:
        p.join()

    ok_c = sum(1 for k, _ in all_res if k == "OK")
    full_c = sum(1 for k, c in all_res if k == "ERR" and c == "SLOT_FULL")
    unexpected = [r for r in all_res if not (r[0] == "OK" or (r[0] == "ERR" and r[1] == "SLOT_FULL"))]
    with managed_conn(db_path) as conn:
        booked = int(conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (mp_slot,)).fetchone()["booked"])
        active_res = int(conn.execute(
            "SELECT COUNT(*) FROM slot_reservations WHERE slot_id = ? AND status IN ('HELD', 'CONFIRMED', 'COLLECTED')",
            (mp_slot,),
        ).fetchone()[0])
    passed = ok_c == 6 and full_c == 74 and not unexpected and booked == 6 and active_res == 6
    return passed, f"8 OS processes x 10 attempts -> ok={ok_c}, SLOT_FULL={full_c}, booked={booked}/6, active_res={active_res}, unexpected={unexpected}"

def main() -> int:
    with tempfile.TemporaryDirectory(prefix="smartcanteen_conc_") as tmp:
        db_path, info = _setup_temp_db(Path(tmp))

        tests = [
            ("Test A: Slot capacity (50 threads -> capacity 10)", run_test_a_slot_capacity),
            ("Test B: Inventory capacity (25 threads -> on_hand 5)", run_test_b_inventory_capacity),
            ("Test C: Duplicate idempotency (20 threads -> 1 booking)", run_test_c_duplicate_idempotency),
            ("Test D: Duplicate rescue claim (25 threads -> 1 claim)", run_test_d_duplicate_rescue_claim),
            ("Test E: Multi-process SQLite lock (8 procs x 10 -> cap 6)", run_test_e_multiprocess_slot_capacity),
        ]

        all_passed = True
        for label, fn in tests:
            passed, detail = fn(db_path, info)
            status = "PASS" if passed else "FAIL"
            print(f"[{status}] {label}: {detail}")
            if not passed:
                all_passed = False

        with managed_conn(db_path) as conn:
            integrity = check_database_integrity(conn)
            slot_mismatches = reconcile_slot_occupancy(conn)
            inv_mismatches = reconcile_inventory(conn)
            print(
                f"Post-concurrency integrity: ok={integrity['ok']}, "
                f"slot_mismatches={len(slot_mismatches)}, inv_mismatches={len(inv_mismatches)}"
            )
            if not integrity["ok"] or slot_mismatches or inv_mismatches:
                all_passed = False

        return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
