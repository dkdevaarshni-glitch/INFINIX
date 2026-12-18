"""
Critical transaction & distributed concurrency tests against REAL TiDB Cloud Serverless.

Covers all 10 Phase 6 scenarios using parallel threads with independent TLS connections.
"""

from __future__ import annotations

import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest

from database.tidb.db_helpers_tidb import (
    SmartCanteenDBError,
    adjust_inventory,
    begin_immediate,
    cancel_order,
    claim_rescue_offer,
    confirm_and_execute_ai_action,
    confirm_payment,
    create_ai_pending_action,
    create_menu_item,
    create_order,
    create_pickup_slot,
    create_rescue_offer,
    create_user,
    get_order,
    process_no_show,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reconcile_workload,
    record_offline_operation,
    record_rescue_recovery_refund,
    reserve_pickup_slot,
    update_order_status,
    utc_now_iso,
)
from database.tidb.tests.conftest import TEST_DB_NAME, get_seed_ids, open_worker_conn


def _barrier_run(workers: list):
    """Run callables concurrently in a thread pool and collect results."""
    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        futures = [pool.submit(fn) for fn in workers]
        return [f.result() for f in futures]


def test_concurrency_1_two_plus_users_final_pickup_slot(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 1: Multiple users racing for a pickup slot with capacity=1 -> exactly 1 wins."""
    ids = get_seed_ids(tidb_conn)
    admin = ids["users"]["admin01@demo.local"]
    idli = ids["items"]["Idli"]["id"]

    # Create a capacity=1 slot in the future
    slot = create_pickup_slot(
        tidb_conn,
        "2027-04-01",
        "STUDENT",
        "2027-04-01T05:00:00Z",
        "2027-04-01T05:05:00Z",
        5,
        1,
        admin,
    )
    slot_id = slot["slot_id"]

    user_orders: list[tuple[int, int]] = []
    for i in range(4):
        u = create_user(tidb_conn, f"slotrace_{i}_{secrets.token_hex(3)}@demo.local", "pass1234", f"Racer {i}")
        o = create_order(tidb_conn, u["id"], "STUDENT", [{"menu_item_id": idli, "qty": 1}], idempotency_key=f"sr-ord-{i}-{secrets.token_hex(4)}")
        user_orders.append((u["id"], o["order_id"]))

    def make_worker(uid: int, oid: int, idx: int):
        def _run():
            with open_worker_conn(TEST_DB_NAME) as wconn:
                try:
                    res = reserve_pickup_slot(wconn, oid, uid, slot_id, idempotency_key=f"sr-res-{idx}-{secrets.token_hex(4)}")
                    return ("OK", res)
                except SmartCanteenDBError as exc:
                    return ("ERR", exc.code)
        return _run

    outcomes = _barrier_run([make_worker(uid, oid, idx) for idx, (uid, oid) in enumerate(user_orders)])
    wins = [o for o in outcomes if o[0] == "OK"]
    slot_full = [o for o in outcomes if o == ("ERR", "SLOT_FULL")]
    assert len(wins) == 1, f"Expected exactly 1 winner, got {outcomes}"
    assert len(slot_full) == 3, f"Expected 3 SLOT_FULL errors, got {outcomes}"
    assert reconcile_slot_occupancy(tidb_conn) == []


def test_concurrency_2_last_inventory_item(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 2: Multiple users racing for the last available inventory units (on_hand=2)."""
    ids = get_seed_ids(tidb_conn)
    admin = ids["users"]["admin01@demo.local"]
    limited_item = create_menu_item(
        tidb_conn,
        ids["category_id"],
        f"LastPuff_{secrets.token_hex(4)}",
        3000,
        30,
        30,
        admin,
        initial_on_hand=2,
        station_requirements=[{"station_name": "COLD_FOOD", "workload_sec_per_unit": 8, "counter_workload_sec_per_order": 12}],
    )
    limited_id = limited_item["id"]

    racers = [
        create_user(tidb_conn, f"invrace_{i}_{secrets.token_hex(3)}@demo.local", "pass1234", f"Buyer {i}")["id"]
        for i in range(5)
    ]

    def make_worker(uid: int, idx: int):
        def _run():
            with open_worker_conn(TEST_DB_NAME) as wconn:
                try:
                    res = create_order(wconn, uid, "STUDENT", [{"menu_item_id": limited_id, "qty": 1}], idempotency_key=f"inv-race-{idx}-{secrets.token_hex(4)}")
                    return ("OK", res)
                except SmartCanteenDBError as exc:
                    return ("ERR", exc.code)
        return _run

    outcomes = _barrier_run([make_worker(uid, idx) for idx, uid in enumerate(racers)])
    wins = [o for o in outcomes if o[0] == "OK"]
    oos = [o for o in outcomes if o == ("ERR", "OUT_OF_STOCK")]
    assert len(wins) == 2, f"Item has on_hand=2, expected 2 wins, got {outcomes}"
    assert len(oos) == 3, f"Expected 3 OUT_OF_STOCK, got {outcomes}"

    with tidb_conn.cursor() as cur:
        cur.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = %s", (limited_id,))
        inv = cur.fetchone()
    assert int(inv["on_hand"]) == 2 and int(inv["reserved"]) == 2
    assert reconcile_inventory(tidb_conn) == []


def test_concurrency_3_same_idempotency_key(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 3: Concurrent duplicate requests with identical idempotency_key produce 1 record."""
    ids = get_seed_ids(tidb_conn)
    s01 = ids["users"]["student01@demo.local"]
    idli = ids["items"]["Idli"]["id"]
    slot = ids["student_slot"]

    shared_ord_key = f"idem-ord-{secrets.token_hex(6)}"

    def _ord_worker():
        with open_worker_conn(TEST_DB_NAME) as wconn:
            return create_order(wconn, s01, "STUDENT", [{"menu_item_id": idli, "qty": 1}], idempotency_key=shared_ord_key)

    ord_results = _barrier_run([_ord_worker for _ in range(4)])
    order_ids = {r["order_id"] for r in ord_results}
    assert len(order_ids) == 1
    assert sum(1 for r in ord_results if not r["idempotent_replay"]) == 1
    assert sum(1 for r in ord_results if r["idempotent_replay"]) == 3

    target_oid = next(iter(order_ids))
    shared_res_key = f"idem-res-{secrets.token_hex(6)}"

    def _res_worker():
        with open_worker_conn(TEST_DB_NAME) as wconn:
            return reserve_pickup_slot(wconn, target_oid, s01, slot["id"], idempotency_key=shared_res_key)

    res_results = _barrier_run([_res_worker for _ in range(4)])
    assert len({r["reservation_id"] for r in res_results}) == 1

    shared_pay_key = f"idem-pay-{secrets.token_hex(6)}"

    def _pay_worker():
        with open_worker_conn(TEST_DB_NAME) as wconn:
            return confirm_payment(wconn, target_oid, s01, idempotency_key=shared_pay_key)

    pay_results = _barrier_run([_pay_worker for _ in range(4)])
    assert len({r["payment_id"] for r in pay_results}) == 1
    assert len({r["token_no"] for r in pay_results}) == 1


def test_concurrency_4_rescue_offer_claim_race(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 4: Multiple users racing to claim the same OPEN rescue offer -> 1 wins, rest OFFER_TAKEN."""
    ids = get_seed_ids(tidb_conn)
    s01 = ids["users"]["student01@demo.local"]
    kitchen = ids["users"]["kitchen01@demo.local"]
    idli = ids["items"]["Idli"]["id"]
    slot = ids["student_slot"]

    now = utc_now_iso()
    o = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": idli, "qty": 1}], idempotency_key=f"rc-ord-{secrets.token_hex(6)}", now_utc=now)
    reserve_pickup_slot(tidb_conn, o["order_id"], s01, slot["id"], idempotency_key=f"rc-res-{secrets.token_hex(6)}", now_utc=now)
    confirm_payment(tidb_conn, o["order_id"], s01, idempotency_key=f"rc-pay-{secrets.token_hex(6)}", now_utc=now)
    update_order_status(tidb_conn, o["order_id"], "PREPARING", kitchen, now_utc=now)
    update_order_status(tidb_conn, o["order_id"], "READY", kitchen, now_utc=now)
    oi_id = get_order(tidb_conn, o["order_id"])["items"][0]["id"]
    offer = create_rescue_offer(tidb_conn, oi_id, 1500, kitchen, expires_in_min=15, now_utc=now)
    offer_id = int(offer["offer_id"])

    claimers = [
        create_user(tidb_conn, f"rescuer_{i}_{secrets.token_hex(3)}@demo.local", "pass1234", f"Rescuer {i}")["id"]
        for i in range(5)
    ]

    def make_worker(uid: int):
        def _run():
            with open_worker_conn(TEST_DB_NAME) as wconn:
                try:
                    return ("OK", claim_rescue_offer(wconn, offer_id, uid))
                except SmartCanteenDBError as exc:
                    return ("ERR", exc.code)
        return _run

    outcomes = _barrier_run([make_worker(uid) for uid in claimers])
    assert sum(1 for o in outcomes if o[0] == "OK") == 1, f"Expected 1 claim winner, got {outcomes}"
    assert sum(1 for o in outcomes if o == ("ERR", "OFFER_TAKEN")) == 4, f"Expected 4 OFFER_TAKEN, got {outcomes}"

    with tidb_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM rescue_claims WHERE offer_id = %s", (offer_id,))
        assert int(cur.fetchone()["cnt"]) == 1


def test_concurrency_5_concurrent_order_creation_and_tokens(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 5: Multiple users creating, holding slots, and paying concurrently -> unique tokens & clean workload."""
    ids = get_seed_ids(tidb_conn)
    dosa = ids["items"]["Dosa"]["id"]
    slot = ids["student_slot"]

    buyers = [
        create_user(tidb_conn, f"ordconc_{i}_{secrets.token_hex(3)}@demo.local", "pass1234", f"Conc {i}")["id"]
        for i in range(4)
    ]

    def make_worker(uid: int, idx: int):
        def _run():
            with open_worker_conn(TEST_DB_NAME) as wconn:
                o = create_order(wconn, uid, "STUDENT", [{"menu_item_id": dosa, "qty": 1}], idempotency_key=f"co-ord-{idx}-{secrets.token_hex(4)}")
                reserve_pickup_slot(wconn, o["order_id"], uid, slot["id"], idempotency_key=f"co-res-{idx}-{secrets.token_hex(4)}")
                p = confirm_payment(wconn, o["order_id"], uid, idempotency_key=f"co-pay-{idx}-{secrets.token_hex(4)}")
                return p["token_no"]
        return _run

    token_nos = _barrier_run([make_worker(uid, idx) for idx, uid in enumerate(buyers)])
    assert len(set(token_nos)) == 4
    assert reconcile_slot_occupancy(tidb_conn) == []
    assert reconcile_inventory(tidb_conn) == []
    assert reconcile_workload(tidb_conn) == []


def test_concurrency_6_and_7_concurrent_cancel_and_refund_consistency(fresh_tidb_db, tidb_conn) -> None:
    """Scenarios 6 & 7: Concurrent order cancellation & payment/refund consistency."""
    ids = get_seed_ids(tidb_conn)
    s01 = ids["users"]["student01@demo.local"]
    admin = ids["users"]["admin01@demo.local"]
    idli = ids["items"]["Idli"]["id"]
    slot = ids["student_slot"]

    o = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": idli, "qty": 2}], idempotency_key=f"cc-ord-{secrets.token_hex(6)}")
    reserve_pickup_slot(tidb_conn, o["order_id"], s01, slot["id"], idempotency_key=f"cc-res-{secrets.token_hex(6)}")
    confirm_payment(tidb_conn, o["order_id"], s01, idempotency_key=f"cc-pay-{secrets.token_hex(6)}")

    def make_canceller(actor_id: int):
        def _run():
            with open_worker_conn(TEST_DB_NAME) as wconn:
                try:
                    return ("OK", cancel_order(wconn, o["order_id"], actor_id, reason="Race cancel"))
                except SmartCanteenDBError as exc:
                    return ("ERR", exc.code)
        return _run

    outcomes = _barrier_run([make_canceller(s01), make_canceller(admin), make_canceller(s01)])
    assert sum(1 for x in outcomes if x[0] == "OK") == 1
    assert sum(1 for x in outcomes if x == ("ERR", "INVALID_ORDER_STATUS")) == 2

    with tidb_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt, COALESCE(SUM(amount_paise), 0) AS total FROM refunds WHERE order_id = %s", (o["order_id"],))
        ref_row = cur.fetchone()
        assert int(ref_row["cnt"]) == 1
        assert int(ref_row["total"]) == o["total_paise"]
        cur.execute("SELECT status FROM payments WHERE order_id = %s", (o["order_id"],))
        assert cur.fetchone()["status"] == "REFUNDED"
    assert reconcile_slot_occupancy(tidb_conn) == []
    assert reconcile_inventory(tidb_conn) == []
    assert reconcile_workload(tidb_conn) == []


def test_concurrency_8_ai_pending_action_confirmation(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 8: Concurrent confirmation of the same AI pending action -> exactly 1 executes."""
    ids = get_seed_ids(tidb_conn)
    s01 = ids["users"]["student01@demo.local"]
    idli = ids["items"]["Idli"]["id"]

    o = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": idli, "qty": 1}], idempotency_key=f"ai-race-{secrets.token_hex(6)}")
    pa = create_ai_pending_action(tidb_conn, s01, "cancel_order", {"order_id": o["order_id"]})

    def _confirm_worker():
        with open_worker_conn(TEST_DB_NAME) as wconn:
            try:
                res = confirm_and_execute_ai_action(
                    wconn,
                    pa["pending_action_id"],
                    s01,
                    lambda c, uid, t, args: cancel_order(c, args["order_id"], uid, reason="AI concurrent confirm"),
                )
                return ("OK", res["status"])
            except SmartCanteenDBError as exc:
                return ("ERR", exc.code)

    outcomes = _barrier_run([_confirm_worker for _ in range(3)])
    assert sum(1 for x in outcomes if x == ("OK", "CONFIRMED")) == 1
    assert sum(1 for x in outcomes if x[0] == "ERR" and x[1] in ("IDEMPOTENCY_CONFLICT", "INVALID_ORDER_STATUS")) == 2

    with tidb_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM ai_action_logs WHERE pending_action_id = %s AND result_status = 'SUCCESS'", (pa["pending_action_id"],))
        assert int(cur.fetchone()["cnt"]) == 1


def test_concurrency_9_offline_operation_sync(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 9: Concurrent offline operation sync with duplicate op_id and conflicting (device_id, seq)."""
    shared_op = f"sync-op-{secrets.token_hex(6)}"

    def _sync_same_op():
        with open_worker_conn(TEST_DB_NAME) as wconn:
            return record_offline_operation(wconn, shared_op, "dev-conc", 1, "CREATE_OFFLINE_ORDER", {"k": 1}, "2026-12-18T12:00:00")

    res_same = _barrier_run([_sync_same_op for _ in range(4)])
    assert sum(1 for r in res_same if not r["idempotent_replay"]) == 1
    assert sum(1 for r in res_same if r["idempotent_replay"] and r["status"] == "DUPLICATE") == 3

    # Distinct op_id with same (device_id, seq) -> 1 succeeds, other gets IDEMPOTENCY_CONFLICT
    def _sync_seq_conflict(idx: int):
        def _run():
            with open_worker_conn(TEST_DB_NAME) as wconn:
                try:
                    return ("OK", record_offline_operation(wconn, f"seq-conf-{idx}-{secrets.token_hex(4)}", "dev-seq", 99, "COLLECT", {"idx": idx}, "2026-12-18T12:01:00"))
                except SmartCanteenDBError as exc:
                    return ("ERR", exc.code)
        return _run

    seq_outcomes = _barrier_run([_sync_seq_conflict(0), _sync_seq_conflict(1)])
    assert sum(1 for x in seq_outcomes if x[0] == "OK") == 1
    assert sum(1 for x in seq_outcomes if x == ("ERR", "IDEMPOTENCY_CONFLICT")) == 1


def test_concurrency_10_transaction_rollback_after_intentional_failure(fresh_tidb_db, tidb_conn) -> None:
    """Scenario 10: Intentional failure mid-transaction leaves zero partial orders or leaked holds."""
    ids = get_seed_ids(tidb_conn)
    s01 = ids["users"]["student01@demo.local"]
    dosa = ids["items"]["Dosa"]["id"]
    slot = ids["student_slot"]

    with tidb_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM orders")
        orders_before = int(cur.fetchone()["cnt"])
        cur.execute("SELECT reserved FROM inventory WHERE menu_item_id = %s", (dosa,))
        reserved_before = int(cur.fetchone()["reserved"])
        cur.execute("SELECT booked FROM pickup_slots WHERE id = %s", (slot["id"],))
        booked_before = int(cur.fetchone()["booked"])

    idem = f"rb-ord-{secrets.token_hex(6)}"
    with pytest.raises(RuntimeError, match="intentional_mid_txn_failure"):
        with begin_immediate(tidb_conn):
            o = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": dosa, "qty": 2}], idempotency_key=idem)
            reserve_pickup_slot(tidb_conn, o["order_id"], s01, slot["id"], idempotency_key=f"rb-res-{secrets.token_hex(6)}")
            raise RuntimeError("intentional_mid_txn_failure")

    with tidb_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM orders")
        assert int(cur.fetchone()["cnt"]) == orders_before
        cur.execute("SELECT reserved FROM inventory WHERE menu_item_id = %s", (dosa,))
        assert int(cur.fetchone()["reserved"]) == reserved_before
        cur.execute("SELECT booked FROM pickup_slots WHERE id = %s", (slot["id"],))
        assert int(cur.fetchone()["booked"]) == booked_before
    assert reconcile_slot_occupancy(tidb_conn) == []
    assert reconcile_inventory(tidb_conn) == []
    assert reconcile_workload(tidb_conn) == []
