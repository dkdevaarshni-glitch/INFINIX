"""Smart pickup slot booking, workload capacity, BITA, and expiry tests."""

from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

from app.db import get_connection, immediate_transaction
from app.services.scheduler_service import expire_held_reservations
from app.utils.datetime_utils import to_utc_iso, utc_now


def _create_order(client: TestClient, hdrs: dict[str, str], item_id: int = 1, qty: int = 1) -> int:
    resp = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": item_id, "qty": qty}]},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def test_available_slot_booking_and_bita_log(client: TestClient, auth_headers, test_db_path) -> None:
    hdrs = auth_headers("student01@demo.local")
    slots = client.get("/api/v1/slots?lane=STUDENT", headers=hdrs).json()
    assert len(slots) >= 4
    slot_id = slots[0]["id"]

    order_id = _create_order(client, hdrs, item_id=1, qty=2)
    book_resp = client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert book_resp.status_code == 200, book_resp.text
    body = book_resp.json()
    assert body["status"] == "HELD"
    assert body["slot"]["booked"] == 1

    conn = get_connection(test_db_path)
    try:
        bita = conn.execute("SELECT * FROM bita_decision_logs WHERE order_id = ?", (order_id,)).fetchone()
        assert bita is not None
        assert "BITA" in bita["reasoning"]
    finally:
        conn.close()


def test_full_slot_rejection_and_alternatives(client: TestClient, auth_headers, test_db_path) -> None:
    hdrs = auth_headers("student01@demo.local")
    slots = client.get("/api/v1/slots?lane=STUDENT", headers=hdrs).json()
    target_slot_id = slots[0]["id"]

    conn = get_connection(test_db_path)
    try:
        with immediate_transaction(conn):
            conn.execute("UPDATE pickup_slots SET capacity = 5, booked = 4 WHERE id = ?", (target_slot_id,))
    finally:
        conn.close()

    order_id = _create_order(client, hdrs, item_id=1, qty=1)
    resp = client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": target_slot_id},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert resp.status_code == 409
    err = resp.json()["error"]
    assert err["code"] == "SLOT_FULL"
    assert 1 <= len(err["details"]["alternatives"]) <= 3


def test_inventory_shortage_rolls_back_slot_booking(client: TestClient, auth_headers, test_db_path) -> None:
    hdrs = auth_headers("student01@demo.local")
    slots = client.get("/api/v1/slots?lane=STUDENT", headers=hdrs).json()
    slot_id = slots[0]["id"]

    order_id = _create_order(client, hdrs, item_id=1, qty=2)

    # Simulate stock dropping to 1 before booking
    conn = get_connection(test_db_path)
    try:
        with immediate_transaction(conn):
            conn.execute("UPDATE inventory SET on_hand = 1, reserved = 0 WHERE menu_item_id = 1")
    finally:
        conn.close()

    resp = client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "OUT_OF_STOCK"

    conn = get_connection(test_db_path)
    try:
        slot_row = conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
        assert int(slot_row["booked"]) == 0
    finally:
        conn.close()


def test_expired_reservation_releases_resources(client: TestClient, auth_headers, test_db_path) -> None:
    hdrs = auth_headers("student01@demo.local")
    slots = client.get("/api/v1/slots?lane=STUDENT", headers=hdrs).json()
    slot_id = slots[0]["id"]

    order_id = _create_order(client, hdrs, item_id=1, qty=2)
    book_resp = client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert book_resp.status_code == 200
    res_id = book_resp.json()["reservation_id"]

    conn = get_connection(test_db_path)
    try:
        past_iso = to_utc_iso(utc_now() - timedelta(minutes=10))
        with immediate_transaction(conn):
            conn.execute("UPDATE slot_reservations SET expires_at = ? WHERE id = ?", (past_iso, res_id))

        expired_count = expire_held_reservations(conn)
        assert expired_count == 1

        slot_row = conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
        inv_row = conn.execute("SELECT reserved FROM inventory WHERE menu_item_id = 1").fetchone()
        order_row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
        wl_row = conn.execute("SELECT status FROM workload_reservations WHERE reservation_id = ?", (res_id,)).fetchone()

        assert int(slot_row["booked"]) == 0
        assert int(inv_row["reserved"]) == 0
        assert order_row["status"] == "EXPIRED"
        assert wl_row["status"] == "RELEASED"
    finally:
        conn.close()


def test_workload_capacity_and_cross_lane_shared_kitchen(client: TestClient, auth_headers, test_db_path) -> None:
    staff_hdrs = auth_headers("staff01@demo.local")
    student_hdrs = auth_headers("student01@demo.local")

    # Configure tight shared prep capacity (10 min) and high station cap so shared prep triggers cross-lane
    conn = get_connection(test_db_path)
    try:
        with immediate_transaction(conn):
            conn.execute("UPDATE system_config SET value = '10' WHERE key = 'prep_workload_capacity_min'")
            conn.execute("UPDATE system_config SET value = '10' WHERE key = 'station_workload_capacity_min'")
    finally:
        conn.close()

    staff_slots = client.get("/api/v1/slots?lane=STAFF", headers=staff_hdrs).json()
    student_slots = client.get("/api/v1/slots?lane=STUDENT", headers=student_hdrs).json()
    # First slot in STAFF and STUDENT share the exact same starts_at/ends_at window
    assert staff_slots[0]["starts_at"] == student_slots[0]["starts_at"]

    # Staff books 2 Masala Dosas (2 * 4 min = 8 min shared kitchen prep load)
    staff_order = _create_order(client, staff_hdrs, item_id=1, qty=2)
    r1 = client.post(
        f"/api/v1/orders/{staff_order}/book-slot",
        json={"slot_id": staff_slots[0]["id"]},
        headers={**staff_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r1.status_code == 200

    # Student tries to book 1 Masala Dosa (4 min) in the overlapping STUDENT slot -> 8 + 4 = 12 > 10 -> SLOT_FULL!
    student_order = _create_order(client, student_hdrs, item_id=1, qty=1)
    r2 = client.post(
        f"/api/v1/orders/{student_order}/book-slot",
        json={"slot_id": student_slots[0]["id"]},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "SLOT_FULL"


def test_bita_infeasible_suppression_and_smart_buffer_alternatives(client: TestClient, auth_headers, test_db_path) -> None:
    hdrs = auth_headers("student01@demo.local")
    slots = client.get("/api/v1/slots?lane=STUDENT", headers=hdrs).json()
    slot_0_id, slot_1_id, slot_2_id = slots[0]["id"], slots[1]["id"], slots[2]["id"]

    # Make slot_0 full, slot_1 heavily loaded (booked=20), slot_2 empty (booked=0), and set tight break_end_utc for student01
    conn = get_connection(test_db_path)
    try:
        tight_break_end = to_utc_iso(utc_now() + timedelta(minutes=2))
        with immediate_transaction(conn):
            conn.execute("UPDATE pickup_slots SET capacity = 5, booked = 4 WHERE id = ?", (slot_0_id,))
            conn.execute("UPDATE pickup_slots SET booked = 20 WHERE id = ?", (slot_1_id,))
            conn.execute(
                "UPDATE users SET break_end_utc = ?, walk_to_canteen_min = 5, walk_back_min = 5 WHERE id = 1",
                (tight_break_end,),
            )
    finally:
        conn.close()

    order_id = _create_order(client, hdrs, item_id=1, qty=1)
    r_full = client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_0_id},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_full.status_code == 409
    alts = r_full.json()["error"]["details"]["alternatives"]
    assert len(alts) == 3
    # Smart Buffer load balancing ranks empty slot_2 in top 3 and pushes heavily loaded slot_1 out of top 3
    alt_ids = [a["id"] for a in alts]
    assert slot_2_id in alt_ids
    assert slot_1_id not in alt_ids

    # Booking slot_2 with tight break_end_utc returns 422 TIMETABLE_INFEASIBLE with alternatives and still logs BITA
    r_book = client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_2_id},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_book.status_code == 422
    err = r_book.json()["error"]
    assert err["code"] == "TIMETABLE_INFEASIBLE"
    assert "alternatives" in err["details"]

    conn = get_connection(test_db_path)
    try:
        bita = conn.execute("SELECT * FROM bita_decision_logs WHERE order_id = ?", (order_id,)).fetchone()
        order_row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
        assert bita is not None
        assert int(bita["feasible"]) == 0
        assert "INSUFFICIENT_BREAK_SLACK" in bita["reasoning"]
        # Base 50 + rel(+10) + aging(~0) = ~60 (no +30 urgency boost)
        assert float(bita["priority_score"]) < 65.0
        assert order_row["status"] == "PLACED"
    finally:
        conn.close()


def test_fix1_fractional_handover_capacity_and_ceil_floor(client: TestClient, auth_headers, test_db_path) -> None:
    from app.services.slot_service import compute_slot_capacity

    assert compute_slot_capacity(counters=3, slot_minutes=5, handover_min=0.5) == 30
    assert compute_slot_capacity(counters=1, slot_minutes=5, handover_min=0.75) == 6

    # Verify ceil offline floor: capacity=10, offline_pct=15 -> ceil(1.5) = 2 -> remaining = 8
    admin_hdrs = auth_headers("admin01@demo.local")
    hdrs = auth_headers("student01@demo.local")
    conn = get_connection(test_db_path)
    try:
        with immediate_transaction(conn):
            conn.execute("UPDATE pickup_slots SET capacity = 10, booked = 0 WHERE lane = 'STUDENT'")
            conn.execute("UPDATE system_config SET value = '15' WHERE key = 'offline_pct'")
    finally:
        conn.close()

    slots = client.get("/api/v1/slots?lane=STUDENT", headers=hdrs).json()
    assert slots[0]["capacity"] == 10
    assert slots[0]["remaining"] == 8

    # Confirm fractional handover update via admin config API
    patch = client.patch("/api/v1/admin/config", json={"handover_min": 0.5}, headers=admin_hdrs)
    assert patch.status_code == 200
    assert patch.json()["handover_min"] == 0.5


def test_fix2_slot_generator_equal_exceptional_invalid_and_idempotent(test_db_path) -> None:
    from datetime import date
    import pytest
    from app.exceptions import InvalidSlotConfigError
    from app.services.slot_service import generate_today_slots
    from app.utils.datetime_utils import parse_utc_iso

    conn = get_connection(test_db_path)
    try:
        # Verify pure generator output on a clean future date
        target_day = date(2026, 12, 25)
        with immediate_transaction(conn):
            conn.execute("UPDATE system_config SET value = '10:30-10:43' WHERE key = 'break_windows'")
            conn.execute("UPDATE system_config SET value = '5' WHERE key = 'slot_minutes'")
            conn.execute("UPDATE system_config SET value = '3' WHERE key = 'min_final_slot_min'")
            conn.execute("UPDATE system_config SET value = '1' WHERE key = 'counters'")
            conn.execute("UPDATE system_config SET value = '0.75' WHERE key = 'handover_min'")

        created_1 = generate_today_slots(conn, target_date=target_day)
        # 13 min / 5 = 2 equal 5-min slots + 1 exceptional final 3-min slot = 3 slots * 3 lanes = 9 rows
        assert created_1 == 9

        # Idempotent rerun creates 0 duplicates
        created_2 = generate_today_slots(conn, target_date=target_day)
        assert created_2 == 0

        rows = conn.execute(
            """
            SELECT lane, starts_at, ends_at, capacity, is_exceptional_final
            FROM pickup_slots
            WHERE starts_at LIKE '2026-12-25%'
            ORDER BY lane, starts_at
            """
        ).fetchall()
        assert {r["lane"] for r in rows} == {"STUDENT", "STAFF", "OFFLINE"}
        student_rows = [r for r in rows if r["lane"] == "STUDENT"]
        assert len(student_rows) == 3
        for r in student_rows:
            assert int(r["capacity"]) == 6  # 1 * floor(5 / 0.75) = 6
        durations = [
            int((parse_utc_iso(r["ends_at"]) - parse_utc_iso(r["starts_at"])).total_seconds() // 60)
            for r in student_rows
        ]
        assert durations == [5, 5, 3]
        assert [int(r["is_exceptional_final"]) for r in student_rows] == [0, 0, 1]

        # Remainder < min_final_slot_min leaves remainder unused
        target_day_2 = date(2026, 12, 26)
        with immediate_transaction(conn):
            conn.execute("UPDATE system_config SET value = '10:30-10:42' WHERE key = 'break_windows'")
        created_3 = generate_today_slots(conn, target_date=target_day_2)
        assert created_3 == 6  # 2 slots * 3 lanes (2-min remainder dropped)

        # Invalid config (window shorter than slot_minutes -> unequal/impossible slots) rejected with 422 INVALID_SLOT_CONFIG
        with immediate_transaction(conn):
            conn.execute("UPDATE system_config SET value = '10:30-10:33' WHERE key = 'break_windows'")
        with pytest.raises(InvalidSlotConfigError) as exc_info:
            generate_today_slots(conn, target_date=date(2026, 12, 27))
        assert exc_info.value.code == "INVALID_SLOT_CONFIG"
        assert exc_info.value.status_code == 422
    finally:
        conn.close()


def test_fix3_low_reliability_policy_and_timetable_infeasible(client: TestClient, auth_headers) -> None:
    low_rel_hdrs = auth_headers("student07@demo.local")
    slots = client.get("/api/v1/slots?lane=STUDENT", headers=low_rel_hdrs).json()
    slot_id = slots[0]["id"]

    # 3 items -> blocked with 403 RELIABILITY_RESTRICTION
    order_3 = _create_order(client, low_rel_hdrs, item_id=1, qty=3)
    r_block_3 = client.post(
        f"/api/v1/orders/{order_3}/book-slot",
        json={"slot_id": slot_id, "full_prepay": True},
        headers={**low_rel_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_block_3.status_code == 403
    err_3 = r_block_3.json()["error"]
    assert err_3["code"] == "RELIABILITY_RESTRICTION"
    assert err_3["details"]["policy"]["max_items_qty"] == 2
    assert err_3["details"]["policy"]["requires_full_prepay"] is True

    # 2 items with full_prepay=False -> blocked with 403 RELIABILITY_RESTRICTION
    order_2 = _create_order(client, low_rel_hdrs, item_id=1, qty=2)
    r_block_prepay = client.post(
        f"/api/v1/orders/{order_2}/book-slot",
        json={"slot_id": slot_id, "full_prepay": False},
        headers={**low_rel_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_block_prepay.status_code == 403
    assert r_block_prepay.json()["error"]["code"] == "RELIABILITY_RESTRICTION"

    # 2 items with full_prepay=True -> allowed (200 HELD)
    r_allow_2 = client.post(
        f"/api/v1/orders/{order_2}/book-slot",
        json={"slot_id": slot_id, "full_prepay": True},
        headers={**low_rel_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_allow_2.status_code == 200
    assert r_allow_2.json()["status"] == "HELD"
