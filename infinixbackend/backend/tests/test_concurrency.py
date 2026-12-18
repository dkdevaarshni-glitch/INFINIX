"""Multi-threaded SQLite WAL concurrency tests with independent connections."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

from app.db import get_connection, immediate_transaction
from app.exceptions import InvalidStatusTransitionError, OfferTakenError, OutOfStockError, SlotFullError
from app.schemas.orders import OrderItemInput
from app.security.rbac import AuthenticatedUser
from app.services.order_service import create_order
from app.services.payment_service import process_mock_payment
from app.services.rescue_service import claim_rescue_offer
from app.services.slot_service import book_slot_for_order
from app.utils.datetime_utils import to_utc_iso, utc_now
from datetime import timedelta


def _make_student(user_id: int = 1, email: str = "student01@demo.local") -> AuthenticatedUser:
    return AuthenticatedUser(
        id=user_id,
        name=f"Student {user_id}",
        email=email,
        role="STUDENT",
        is_active=True,
        reliability_score=100.0,
    )


def test_five_duplicate_payments_create_one_payment_and_one_token(test_db_path) -> None:
    student = _make_student(1)
    conn = get_connection(test_db_path)
    try:
        order = create_order(
            conn,
            user=student,
            items=[OrderItemInput(item_id=1, qty=1)],
            idempotency_key=str(uuid.uuid4()),
        )
        slot_id = int(
            conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' ORDER BY id ASC LIMIT 1").fetchone()["id"]
        )
        book_slot_for_order(
            conn,
            user=student,
            order_id=order.id,
            slot_id=slot_id,
            idempotency_key=str(uuid.uuid4()),
        )
    finally:
        conn.close()

    shared_pay_key = str(uuid.uuid4())

    def _worker(idx: int):
        c = get_connection(test_db_path)
        try:
            key = shared_pay_key if idx % 2 == 0 else str(uuid.uuid4())
            return process_mock_payment(
                c,
                user=student,
                order_id=order.id,
                method="MOCK",
                idempotency_key=key,
            )
        except InvalidStatusTransitionError as exc:
            return exc
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_worker, range(5)))

    successes = [r for r in results if not isinstance(r, Exception)]
    assert len(successes) >= 1
    token_nos = {r.token.token_no for r in successes}
    assert len(token_nos) == 1

    check_conn = get_connection(test_db_path)
    try:
        p_count = check_conn.execute("SELECT COUNT(*) AS c FROM payments WHERE order_id = ?", (order.id,)).fetchone()["c"]
        t_count = check_conn.execute("SELECT COUNT(*) AS c FROM pickup_tokens WHERE order_id = ?", (order.id,)).fetchone()["c"]
        assert p_count == 1
        assert t_count == 1
    finally:
        check_conn.close()


def test_two_users_booking_last_available_slot(test_db_path) -> None:
    u1 = _make_student(1, "student01@demo.local")
    u2 = _make_student(2, "student02@demo.local")

    conn = get_connection(test_db_path)
    try:
        o1 = create_order(conn, user=u1, items=[OrderItemInput(item_id=1, qty=1)], idempotency_key=str(uuid.uuid4()))
        o2 = create_order(conn, user=u2, items=[OrderItemInput(item_id=1, qty=1)], idempotency_key=str(uuid.uuid4()))
        slot_id = int(
            conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' ORDER BY id ASC LIMIT 1").fetchone()["id"]
        )
        with immediate_transaction(conn):
            conn.execute("UPDATE pickup_slots SET capacity = 5, booked = 3 WHERE id = ?", (slot_id,))
            # offline_pct=20 -> offline_floor=1 -> online_limit=4 -> exactly 1 slot remaining
    finally:
        conn.close()

    def _book(args):
        user, order_id = args
        c = get_connection(test_db_path)
        try:
            return book_slot_for_order(
                c,
                user=user,
                order_id=order_id,
                slot_id=slot_id,
                idempotency_key=str(uuid.uuid4()),
            )
        except SlotFullError as exc:
            return exc
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_book, [(u1, o1.id), (u2, o2.id)]))

    ok = [r for r in results if not isinstance(r, Exception)]
    errs = [r for r in results if isinstance(r, SlotFullError)]
    assert len(ok) == 1
    assert len(errs) == 1


def test_fifty_concurrent_bookings_never_exceed_capacity(test_db_path) -> None:
    u1 = _make_student(1, "student01@demo.local")
    conn = get_connection(test_db_path)
    order_ids: list[int] = []
    try:
        slot_id = int(
            conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' ORDER BY id ASC LIMIT 1").fetchone()["id"]
        )
        with immediate_transaction(conn):
            # Allow large stock & workloads so capacity=10 (offline_floor=2 -> online_limit=8) is the strict bound
            conn.execute("UPDATE inventory SET on_hand = 500 WHERE menu_item_id = 3")
            conn.execute("UPDATE pickup_slots SET capacity = 10, booked = 0 WHERE id = ?", (slot_id,))
            conn.execute("UPDATE system_config SET value = '500' WHERE key = 'prep_workload_capacity_min'")
            conn.execute("UPDATE system_config SET value = '500' WHERE key = 'station_workload_capacity_min'")
            conn.execute("UPDATE system_config SET value = '5000' WHERE key = 'counter_workload_capacity_sec'")

        for _ in range(50):
            o = create_order(
                conn,
                user=u1,
                items=[OrderItemInput(item_id=3, qty=1)],
                idempotency_key=str(uuid.uuid4()),
            )
            order_ids.append(o.id)
    finally:
        conn.close()

    def _book(oid: int) -> str:
        c = get_connection(test_db_path)
        try:
            book_slot_for_order(
                c,
                user=u1,
                order_id=oid,
                slot_id=slot_id,
                idempotency_key=str(uuid.uuid4()),
            )
            return "OK"
        except SlotFullError:
            return "SLOT_FULL"
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(_book, order_ids))

    assert outcomes.count("OK") == 8
    assert outcomes.count("SLOT_FULL") == 42

    check_conn = get_connection(test_db_path)
    try:
        booked = check_conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()["booked"]
        assert int(booked) == 8
    finally:
        check_conn.close()


def test_fifty_concurrent_inventory_reservations_never_oversell(test_db_path) -> None:
    u1 = _make_student(1, "student01@demo.local")
    conn = get_connection(test_db_path)
    order_ids: list[int] = []
    try:
        slot_id = int(
            conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' ORDER BY id ASC LIMIT 1").fetchone()["id"]
        )
        with immediate_transaction(conn):
            conn.execute("UPDATE inventory SET on_hand = 7, reserved = 0 WHERE menu_item_id = 4")
            conn.execute("UPDATE pickup_slots SET capacity = 100, booked = 0 WHERE id = ?", (slot_id,))
            conn.execute("UPDATE system_config SET value = '500' WHERE key = 'prep_workload_capacity_min'")
            conn.execute("UPDATE system_config SET value = '500' WHERE key = 'station_workload_capacity_min'")
            conn.execute("UPDATE system_config SET value = '5000' WHERE key = 'counter_workload_capacity_sec'")

        for _ in range(50):
            o = create_order(
                conn,
                user=u1,
                items=[OrderItemInput(item_id=4, qty=1)],
                idempotency_key=str(uuid.uuid4()),
            )
            order_ids.append(o.id)
    finally:
        conn.close()

    def _reserve(oid: int) -> str:
        c = get_connection(test_db_path)
        try:
            book_slot_for_order(
                c,
                user=u1,
                order_id=oid,
                slot_id=slot_id,
                idempotency_key=str(uuid.uuid4()),
            )
            return "OK"
        except OutOfStockError:
            return "OUT_OF_STOCK"
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(_reserve, order_ids))

    assert outcomes.count("OK") == 7
    assert outcomes.count("OUT_OF_STOCK") == 43

    check_conn = get_connection(test_db_path)
    try:
        inv = check_conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = 4").fetchone()
        booked = check_conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()["booked"]
        assert int(inv["on_hand"]) == 7
        assert int(inv["reserved"]) == 7
        assert int(booked) == 7
    finally:
        check_conn.close()


def test_twenty_concurrent_rescue_claims_produce_one_winner(test_db_path) -> None:
    conn = get_connection(test_db_path)
    try:
        now = utc_now()
        now_iso = to_utc_iso(now)
        future_iso = to_utc_iso(now + timedelta(minutes=25))
        with immediate_transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO rescue_offers (
                    order_id, menu_item_id, item_name, qty, price_paise,
                    status, expires_at, safe_until, created_at, updated_at
                ) VALUES (NULL, 1, 'Masala Dosa', 1, 2000, 'OPEN', ?, ?, ?, ?)
                """,
                (future_iso, future_iso, now_iso, now_iso),
            )
            offer_id = int(cur.lastrowid)
            # Ensure 20 distinct users exist in DB
            for i in range(100, 120):
                conn.execute(
                    """
                    INSERT INTO users (
                        id, name, email, password_hash, role, is_active, reliability_score, created_at, updated_at
                    ) VALUES (?, ?, ?, 'hash', 'STUDENT', 1, 100.0, ?, ?)
                    """,
                    (i, f"Racer {i}", f"racer{i}@demo.local", now_iso, now_iso),
                )
    finally:
        conn.close()

    def _claim(uid: int) -> str:
        user = _make_student(uid, f"racer{uid}@demo.local")
        c = get_connection(test_db_path)
        try:
            claim_rescue_offer(c, user=user, offer_id=offer_id, idempotency_key=str(uuid.uuid4()))
            return "WINNER"
        except OfferTakenError:
            return "TAKEN"
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=20) as pool:
        outcomes = list(pool.map(_claim, range(100, 120)))

    assert outcomes.count("WINNER") == 1
    assert outcomes.count("TAKEN") == 19

    check_conn = get_connection(test_db_path)
    try:
        claims = check_conn.execute("SELECT COUNT(*) AS c FROM rescue_claims WHERE offer_id = ?", (offer_id,)).fetchone()["c"]
        assert claims == 1
    finally:
        check_conn.close()


def test_concurrent_cancellation_and_expiry_never_double_release_resources(test_db_path) -> None:
    from app.services.order_service import cancel_order
    from app.services.scheduler_service import expire_held_reservations

    u1 = _make_student(1, "student01@demo.local")
    conn = get_connection(test_db_path)
    try:
        order = create_order(
            conn,
            user=u1,
            items=[OrderItemInput(item_id=1, qty=2)],
            idempotency_key=str(uuid.uuid4()),
        )
        slot_id = int(
            conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' ORDER BY id ASC LIMIT 1").fetchone()["id"]
        )
        res = book_slot_for_order(
            conn,
            user=u1,
            order_id=order.id,
            slot_id=slot_id,
            idempotency_key=str(uuid.uuid4()),
        )
        with immediate_transaction(conn):
            conn.execute(
                "UPDATE slot_reservations SET expires_at = ? WHERE id = ?",
                (to_utc_iso(utc_now() - timedelta(minutes=2)), res.reservation_id),
            )
    finally:
        conn.close()

    def _cancel_worker():
        c = get_connection(test_db_path)
        try:
            return cancel_order(c, user=u1, order_id=order.id, reason="Race cancel")
        except InvalidStatusTransitionError:
            return "ALREADY_TRANSITIONED"
        finally:
            c.close()

    def _expire_worker():
        c = get_connection(test_db_path)
        try:
            return expire_held_reservations(c)
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_cancel_worker)
        f2 = pool.submit(_expire_worker)
        _ = (f1.result(), f2.result())

    check_conn = get_connection(test_db_path)
    try:
        inv = check_conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = 1").fetchone()
        slot = check_conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
        wl = check_conn.execute(
            "SELECT COUNT(*) AS c FROM workload_reservations WHERE order_id = ? AND status != 'RELEASED'",
            (order.id,),
        ).fetchone()
        assert int(inv["on_hand"]) == 25
        assert int(inv["reserved"]) == 0
        assert int(slot["booked"]) == 0
        assert int(wl["c"]) == 0
    finally:
        check_conn.close()
