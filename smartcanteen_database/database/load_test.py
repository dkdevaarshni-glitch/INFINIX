"""
Realistic synthetic multithreaded load test suite for SmartCanteen (Phase 3 / Phase K).

Executes 10 configurable concurrent scenarios against an isolated temporary
file-backed SQLite WAL database using independent per-thread connections and
reproducible seeding. Separates lock acquisition time, SQL execution time,
and commit time. Synthetic metrics do not represent real production traffic.

Usage:
    python database/load_test.py --seed 42
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    begin_immediate,
    check_database_integrity,
    claim_rescue_offer,
    confirm_payment,
    create_order,
    get_menu_items,
    get_user_orders,
    hash_password,
    init_db,
    managed_conn,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reconcile_workload,
    reserve_pickup_slot,
    utc_now_iso,
)

EXPECTED_BUSINESS_ERRORS = {
    "SLOT_FULL",
    "OUT_OF_STOCK",
    "OFFER_TAKEN",
    "OFFER_EXPIRED",
    "WORKLOAD_LIMIT_EXCEEDED",
}


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def _run_concurrent_tasks(
    task_fns: list[Callable[[dict[str, Any]], str]],
) -> dict[str, Any]:
    barrier = threading.Barrier(len(task_fns))
    latencies_ms: list[float] = []
    lock_waits_ms: list[float] = []
    execs_ms: list[float] = []
    commits_ms: list[float] = []
    outcomes: list[str] = []
    retry_totals = {"retries": 0, "failures": 0}
    lock = threading.Lock()

    def runner(fn: Callable[[dict[str, Any]], str]) -> None:
        local_stats: dict[str, Any] = {
            "busy_retries": 0,
            "busy_failures": 0,
            "lock_wait_ms": 0.0,
            "exec_ms": 0.0,
            "commit_ms": 0.0,
        }
        barrier.wait()
        t0 = time.perf_counter()
        try:
            res_tag = fn(local_stats)
        except Exception as exc:
            res_tag = f"UNEXPECTED:{type(exc).__name__}"
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with lock:
            latencies_ms.append(elapsed_ms)
            lock_waits_ms.append(float(local_stats.get("lock_wait_ms", 0.0)))
            execs_ms.append(float(local_stats.get("exec_ms", 0.0)))
            commits_ms.append(float(local_stats.get("commit_ms", 0.0)))
            retry_totals["retries"] += int(local_stats.get("busy_retries", 0))
            retry_totals["failures"] += int(local_stats.get("busy_failures", 0))
            outcomes.append(res_tag)

    threads = [threading.Thread(target=runner, args=(fn,)) for fn in task_fns]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    lat_sorted = sorted(latencies_ms)
    lw_sorted = sorted(lock_waits_ms)
    ex_sorted = sorted(execs_ms)
    cm_sorted = sorted(commits_ms)

    succeeded = sum(1 for o in outcomes if o == "OK")
    expected_rejections = sum(1 for o in outcomes if o in EXPECTED_BUSINESS_ERRORS)
    unexpected_failures = len(outcomes) - succeeded - expected_rejections
    breakdown: dict[str, int] = {}
    for o in outcomes:
        breakdown[o] = breakdown.get(o, 0) + 1

    return {
        "total_ops": len(task_fns),
        "succeeded": succeeded,
        "expected_rejections": expected_rejections,
        "unexpected_failures": unexpected_failures,
        "outcome_breakdown": breakdown,
        "busy_retries": retry_totals["retries"],
        "busy_failures": retry_totals["failures"],
        "lock_wait_avg_ms": round(statistics.mean(lw_sorted), 2) if lw_sorted else 0.0,
        "lock_wait_p95_ms": round(_percentile(lw_sorted, 95.0), 2),
        "exec_avg_ms": round(statistics.mean(ex_sorted), 2) if ex_sorted else 0.0,
        "exec_p95_ms": round(_percentile(ex_sorted, 95.0), 2),
        "commit_avg_ms": round(statistics.mean(cm_sorted), 2) if cm_sorted else 0.0,
        "commit_p95_ms": round(_percentile(cm_sorted, 95.0), 2),
        "avg_ms": round(statistics.mean(lat_sorted), 2) if lat_sorted else 0.0,
        "median_ms": round(statistics.median(lat_sorted), 2) if lat_sorted else 0.0,
        "p95_ms": round(_percentile(lat_sorted, 95.0), 2),
        "p99_ms": round(_percentile(lat_sorted, 99.0), 2),
        "max_ms": round(max(lat_sorted), 2) if lat_sorted else 0.0,
    }


def _setup_load_db(tmp_dir: Path, seed: int) -> tuple[Path, dict[str, Any]]:
    rng = random.Random(seed)
    db_path = tmp_dir / "load_test.db"
    init_db(db_path=db_path, reset=True)
    now = utc_now_iso()
    pw_hash = hash_password("loadtest123")

    with managed_conn(db_path) as conn:
        with begin_immediate(conn):
            for st in ("TAWA", "FRYER", "BEVERAGE", "COLD_FOOD"):
                conn.execute(
                    "INSERT INTO kitchen_stations (station_name, capacity_sec, is_available) VALUES (?, 6000, 1)",
                    (st,),
                )
            for k, v in (
                ("slot_minutes", "5"),
                ("counters_student", "3"),
                ("counters_staff", "1"),
                ("counters_offline", "1"),
                ("handover_min_student", "0.5"),
                ("handover_min_staff", "0.75"),
                ("handover_min_offline", "0.5"),
                ("counter_capacity_sec", "5000"),
            ):
                conn.execute("INSERT INTO system_config (key, value) VALUES (?, ?)", (k, v))

            user_ids: list[int] = []
            for idx in range(360):
                role = "KITCHEN" if idx == 0 else ("STAFF" if idx < 20 else "STUDENT")
                uid = int(
                    conn.execute(
                        "INSERT INTO users (email, password_hash, name, role, is_active) VALUES (?, ?, ?, ?, 1)",
                        (f"load_u_{idx}@campus.local", pw_hash, f"Load User {idx}", role),
                    ).lastrowid
                )
                conn.execute("INSERT INTO user_reliability (user_id, score) VALUES (?, 100)", (uid,))
                user_ids.append(uid)

            cat_id = int(
                conn.execute("INSERT INTO menu_categories (name, display_order) VALUES ('Campus', 1)").lastrowid
            )
            item_ids: list[int] = []
            for name, price, st, wsec, stock in (
                ("Dosa", 4500, "TAWA", 30, 1000),
                ("Samosa", 3000, "FRYER", 10, 1000),
                ("Tea", 1500, "BEVERAGE", 8, 1000),
                ("Limited Puff", 3000, "COLD_FOOD", 8, 15),
            ):
                mid = int(
                    conn.execute(
                        """
                        INSERT INTO menu_items (category_id, name, price_paise, prep_elapsed_sec, cook_to_order, max_hold_minutes, is_available)
                        VALUES (?, ?, ?, 45, 0, 30, 1)
                        """,
                        (cat_id, name, price),
                    ).lastrowid
                )
                conn.execute(
                    "INSERT INTO menu_item_resource_requirements (menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order) VALUES (?, ?, ?, 10)",
                    (mid, st, wsec),
                )
                conn.execute(
                    "INSERT INTO inventory (menu_item_id, on_hand, reserved, updated_at) VALUES (?, ?, 0, ?)",
                    (mid, stock, now),
                )
                item_ids.append(mid)

            w1_start, w1_end = utc_now_iso(3600), utc_now_iso(3900)
            w2_start, w2_end = utc_now_iso(4200), utc_now_iso(4500)
            w3_start, w3_end = utc_now_iso(4800), utc_now_iso(5100)
            slots: dict[str, int] = {}
            for w_key, (st, en) in (("w1", (w1_start, w1_end)), ("w2", (w2_start, w2_end)), ("w3", (w3_start, w3_end))):
                for lane, cap in (("STUDENT", 30), ("STAFF", 6), ("OFFLINE", 10)):
                    slots[f"{w_key}_{lane}"] = int(
                        conn.execute(
                            "INSERT INTO pickup_slots (service_date, lane, starts_at, ends_at, duration_min, capacity) VALUES ('2026-12-19', ?, ?, ?, 5, ?)",
                            (lane, st, en, cap),
                        ).lastrowid
                    )

            src_ord = int(
                conn.execute(
                    "INSERT INTO orders (user_id, lane, status, total_paise, idempotency_key) VALUES (?, 'STUDENT', 'NO_SHOW_FLAGGED', 3000, 'load-rescue-src')",
                    (user_ids[0],),
                ).lastrowid
            )
            src_oi = int(
                conn.execute(
                    "INSERT INTO order_items (order_id, menu_item_id, item_name_snapshot, qty, unit_price_paise, preparation_snapshot_json) VALUES (?, ?, 'Samosa', 1, 3000, '{}')",
                    (src_ord, item_ids[1]),
                ).lastrowid
            )
            offer_id = int(
                conn.execute(
                    "INSERT INTO rescue_offers (order_item_id, item_name, qty, price_paise, safe_until, expires_at, status) VALUES (?, 'Samosa', 1, 1500, ?, ?, 'OPEN')",
                    (src_oi, utc_now_iso(3600), utc_now_iso(1800)),
                ).lastrowid
            )

    return db_path, {"rng": rng, "user_ids": user_ids, "item_ids": item_ids, "slots": slots, "offer_id": offer_id}


def run_load_suite(seed: int = 42) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="smartcanteen_load_") as tmp:
        db_path, ctx = _setup_load_db(Path(tmp), seed=seed)
        rng: random.Random = ctx["rng"]
        user_ids: list[int] = ctx["user_ids"]
        item_ids: list[int] = ctx["item_ids"]
        slots: dict[str, int] = ctx["slots"]

        report: dict[str, Any] = {"seed": seed, "label": "SYNTHETIC_LOAD_TEST", "scenarios": {}}

        def make_order_batch(prefix: str, count: int, out_list: list[tuple[int, int]] | None = None) -> dict[str, Any]:
            batch_lock = threading.Lock()
            def _make_fn(idx: int) -> Callable[[dict[str, Any]], str]:
                uid = user_ids[20 + (idx % 300)]
                mid = item_ids[rng.randrange(3)]
                def _fn(stats: dict[str, Any]) -> str:
                    try:
                        with managed_conn(db_path, timeout_ms=15000) as c:
                            res = create_order(c, uid, "STUDENT", [{"menu_item_id": mid, "qty": 1}], f"{prefix}-{idx}", retry_stats=stats)
                        if out_list is not None:
                            with batch_lock:
                                out_list.append((uid, res["order_id"]))
                        return "OK"
                    except SmartCanteenDBError as exc:
                        return exc.code
                return _fn
            return _run_concurrent_tasks([_make_fn(i) for i in range(count)])

        # Scenarios 1, 2, 3: 50, 100, and 200 simultaneous order creations
        report["scenarios"]["1_50_simultaneous_orders"] = make_order_batch("s1-50", 50)
        s2_orders: list[tuple[int, int]] = []
        report["scenarios"]["2_100_simultaneous_orders"] = make_order_batch("s2-100", 100, out_list=s2_orders)
        report["scenarios"]["3_200_simultaneous_orders"] = make_order_batch("s3-200", 200)

        # Scenario 4: 100 simultaneous slot reservations targeting capacity-30 w1_STUDENT
        def s4_fn(uid: int, oid: int, idx: int) -> Callable[[dict[str, Any]], str]:
            def _fn(stats: dict[str, Any]) -> str:
                try:
                    with managed_conn(db_path, timeout_ms=15000) as c:
                        reserve_pickup_slot(c, oid, uid, slots["w1_STUDENT"], f"s4-sr-{idx}", retry_stats=stats)
                    return "OK"
                except SmartCanteenDBError as exc:
                    return exc.code
            return _fn

        report["scenarios"]["4_100_simultaneous_slot_reservations"] = _run_concurrent_tasks(
            [s4_fn(uid, oid, i) for i, (uid, oid) in enumerate(s2_orders)]
        )

        # Scenario 5: 200 simultaneous menu reads
        def s5_fn(_idx: int) -> Callable[[dict[str, Any]], str]:
            def _fn(_stats: dict[str, Any]) -> str:
                with managed_conn(db_path, timeout_ms=15000) as c:
                    _ = get_menu_items(c)
                return "OK"
            return _fn

        report["scenarios"]["5_200_simultaneous_menu_reads"] = _run_concurrent_tasks([s5_fn(i) for i in range(200)])

        # Scenario 6: Mixed reads (120) and writes (40) concurrently
        mixed_tasks: list[Callable[[dict[str, Any]], str]] = []
        for i in range(160):
            if i % 4 == 0:
                uid = user_ids[20 + i]
                mid = item_ids[i % 3]
                def _w(u: int = uid, m: int = mid, k: int = i) -> Callable[[dict[str, Any]], str]:
                    def _fn(stats: dict[str, Any]) -> str:
                        try:
                            with managed_conn(db_path, timeout_ms=15000) as c:
                                create_order(c, u, "STUDENT", [{"menu_item_id": m, "qty": 1}], f"s6-w-{k}", retry_stats=stats)
                            return "OK"
                        except SmartCanteenDBError as exc:
                            return exc.code
                    return _fn
                mixed_tasks.append(_w())
            else:
                uid = user_ids[20 + (i % 100)]
                def _r(u: int = uid) -> Callable[[dict[str, Any]], str]:
                    def _fn(_stats: dict[str, Any]) -> str:
                        with managed_conn(db_path, timeout_ms=15000) as c:
                            _ = get_menu_items(c)
                            _ = get_user_orders(c, u)
                        return "OK"
                    return _fn
                mixed_tasks.append(_r())

        report["scenarios"]["6_mixed_120_reads_40_writes"] = _run_concurrent_tasks(mixed_tasks)

        # Scenario 7: Simultaneous STUDENT, STAFF, OFFLINE orders sharing 300s TAWA kitchen resource in w3
        with managed_conn(db_path) as c:
            with begin_immediate(c):
                c.execute("UPDATE kitchen_stations SET capacity_sec = 300 WHERE station_name = 'TAWA'")

        s7_specs: list[tuple[int, int, str, int]] = []
        pos_kitchen_id = user_ids[0]
        with managed_conn(db_path) as c:
            for i in range(30):
                lane = ("STUDENT", "STAFF", "OFFLINE")[i % 3]
                if lane == "STAFF":
                    uid = user_ids[1 + (i // 3)]
                    o = create_order(c, uid, lane, [{"menu_item_id": item_ids[0], "qty": 1}], f"s7-o-{i}")
                elif lane == "OFFLINE":
                    uid = user_ids[150 + i]
                    o = create_order(c, uid, lane, [{"menu_item_id": item_ids[0], "qty": 1}], f"s7-o-{i}", pos_actor_id=pos_kitchen_id)
                else:
                    uid = user_ids[150 + i]
                    o = create_order(c, uid, lane, [{"menu_item_id": item_ids[0], "qty": 1}], f"s7-o-{i}")
                s7_specs.append((uid, o["order_id"], lane, i))

        def s7_fn(uid: int, oid: int, lane: str, idx: int) -> Callable[[dict[str, Any]], str]:
            def _fn(stats: dict[str, Any]) -> str:
                try:
                    with managed_conn(db_path, timeout_ms=15000) as c:
                        reserve_pickup_slot(c, oid, uid, slots[f"w3_{lane}"], f"s7-sr-{idx}", retry_stats=stats)
                    return "OK"
                except SmartCanteenDBError as exc:
                    return exc.code
            return _fn

        report["scenarios"]["7_shared_kitchen_student_staff_offline"] = _run_concurrent_tasks(
            [s7_fn(u, o, l, i) for u, o, l, i in s7_specs]
        )

        # Scenario 8: Concurrent inventory reservations (60 threads -> 15 Limited Puffs)
        def s8_fn(idx: int) -> Callable[[dict[str, Any]], str]:
            uid = user_ids[180 + idx]
            def _fn(stats: dict[str, Any]) -> str:
                try:
                    with managed_conn(db_path, timeout_ms=15000) as c:
                        create_order(c, uid, "STUDENT", [{"menu_item_id": item_ids[3], "qty": 1}], f"s8-inv-{idx}", retry_stats=stats)
                    return "OK"
                except SmartCanteenDBError as exc:
                    return exc.code
            return _fn

        report["scenarios"]["8_concurrent_inventory_15_units"] = _run_concurrent_tasks([s8_fn(i) for i in range(60)])

        # Scenario 9: Concurrent payment confirmations & token mints (30 held orders)
        with managed_conn(db_path) as c:
            held_rows = c.execute(
                "SELECT id, user_id FROM orders WHERE pickup_slot_id = ? AND status = 'SLOT_HELD'",
                (slots["w1_STUDENT"],),
            ).fetchall()

        def s9_fn(oid: int, uid: int, idx: int) -> Callable[[dict[str, Any]], str]:
            def _fn(stats: dict[str, Any]) -> str:
                try:
                    with managed_conn(db_path, timeout_ms=15000) as c:
                        confirm_payment(c, oid, uid, f"s9-pay-{idx}", retry_stats=stats)
                    return "OK"
                except SmartCanteenDBError as exc:
                    return exc.code
            return _fn

        report["scenarios"]["9_concurrent_payment_confirmations"] = _run_concurrent_tasks(
            [s9_fn(int(r["id"]), int(r["user_id"]), i) for i, r in enumerate(held_rows)]
        )

        # Scenario 10: 50 concurrent rescue claims on 1 offer
        def s10_fn(idx: int) -> Callable[[dict[str, Any]], str]:
            uid = user_ids[240 + idx]
            def _fn(stats: dict[str, Any]) -> str:
                try:
                    with managed_conn(db_path, timeout_ms=15000) as c:
                        claim_rescue_offer(c, ctx["offer_id"], uid, retry_stats=stats)
                    return "OK"
                except SmartCanteenDBError as exc:
                    return exc.code
            return _fn

        report["scenarios"]["10_50_concurrent_rescue_claims"] = _run_concurrent_tasks([s10_fn(i) for i in range(50)])

        with managed_conn(db_path) as c:
            integrity = check_database_integrity(c)
            slot_mis = reconcile_slot_occupancy(c)
            inv_mis = reconcile_inventory(c)
            wl_mis = reconcile_workload(c)
            report["post_load_checks"] = {
                "integrity_ok": integrity["ok"],
                "slot_mismatches": len(slot_mis),
                "inventory_mismatches": len(inv_mis),
                "workload_mismatches": len(wl_mis),
            }
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run SmartCanteen synthetic load test suite.")
    parser.add_argument("--seed", type=int, default=42, help="Reproducible RNG seed.")
    args = parser.parse_args()
    result = run_load_suite(seed=args.seed)
    print(json.dumps(result, indent=2))
    checks = result["post_load_checks"]
    any_unexpected = any(s["unexpected_failures"] > 0 for s in result["scenarios"].values())
    ok = (
        not any_unexpected
        and checks["integrity_ok"]
        and checks["slot_mismatches"] == 0
        and checks["inventory_mismatches"] == 0
        and checks["workload_mismatches"] == 0
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
