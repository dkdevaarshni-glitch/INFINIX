"""No-show detection and food rescue claim tests."""

from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

from app.db import get_connection, immediate_transaction
from app.services.no_show_service import process_no_shows
from app.utils.datetime_utils import to_utc_iso, utc_now


def _seed_rescue_offer(db_path, *, expires_delta_min: int = 20, safe_delta_min: int = 20) -> int:
    now = utc_now()
    now_iso = to_utc_iso(now)
    exp_iso = to_utc_iso(now + timedelta(minutes=expires_delta_min))
    safe_iso = to_utc_iso(now + timedelta(minutes=safe_delta_min))
    conn = get_connection(db_path)
    try:
        with immediate_transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO rescue_offers (
                    order_id, menu_item_id, item_name, qty, price_paise,
                    status, expires_at, safe_until, created_at, updated_at
                ) VALUES (NULL, 1, 'Masala Dosa', 1, 2250, 'OPEN', ?, ?, ?, ?)
                """,
                (exp_iso, safe_iso, now_iso, now_iso),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def test_rescue_claim_two_users_and_same_user_retry(client: TestClient, auth_headers, test_db_path) -> None:
    offer_id = _seed_rescue_offer(test_db_path)
    h1 = auth_headers("student01@demo.local")
    h2 = auth_headers("student02@demo.local")

    offers = client.get("/api/v1/rescue/offers", headers=h1)
    assert offers.status_code == 200
    assert any(o["id"] == offer_id for o in offers.json())

    k1 = str(uuid.uuid4())
    r1 = client.post(
        f"/api/v1/rescue/offers/{offer_id}/claim",
        headers={**h1, "Idempotency-Key": k1},
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "CLAIMED"

    # Same-user retry returns existing claim
    r1_retry = client.post(
        f"/api/v1/rescue/offers/{offer_id}/claim",
        headers={**h1, "Idempotency-Key": k1},
    )
    assert r1_retry.status_code == 200
    assert r1_retry.json()["claim_id"] == r1.json()["claim_id"]

    # Second user gets OFFER_TAKEN
    r2 = client.post(
        f"/api/v1/rescue/offers/{offer_id}/claim",
        headers={**h2, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "OFFER_TAKEN"


def test_expired_and_unsafe_rescue_offers(client: TestClient, auth_headers, test_db_path) -> None:
    expired_id = _seed_rescue_offer(test_db_path, expires_delta_min=-5, safe_delta_min=15)
    unsafe_id = _seed_rescue_offer(test_db_path, expires_delta_min=20, safe_delta_min=-2)
    h1 = auth_headers("student01@demo.local")

    # Neither appears in open listing
    listed_ids = {o["id"] for o in client.get("/api/v1/rescue/offers", headers=h1).json()}
    assert expired_id not in listed_ids
    assert unsafe_id not in listed_ids

    r_exp = client.post(
        f"/api/v1/rescue/offers/{expired_id}/claim",
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_exp.status_code == 409
    assert r_exp.json()["error"]["code"] == "OFFER_EXPIRED"

    r_unsafe = client.post(
        f"/api/v1/rescue/offers/{unsafe_id}/claim",
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_unsafe.status_code == 409
    assert r_unsafe.json()["error"]["code"] == "OFFER_EXPIRED"


def test_no_show_detection_creates_safe_offer_only_when_safe(client: TestClient, auth_headers, test_db_path) -> None:
    h1 = auth_headers("student01@demo.local")
    kitchen_hdrs = auth_headers("kitchen01@demo.local")

    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 1}]},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    ).json()["id"]
    slot_id = client.get("/api/v1/slots?lane=STUDENT", headers=h1).json()[0]["id"]
    client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    )
    client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    )
    client.post(f"/api/v1/kitchen/orders/{order_id}/status", json={"to": "PREPARING"}, headers=kitchen_hdrs)
    client.post(f"/api/v1/kitchen/orders/{order_id}/status", json={"to": "READY"}, headers=kitchen_hdrs)

    # Backdate ready_at by 20 mins (> grace_min=15, < max_hold_minutes=45) -> safe rescue offer created
    conn = get_connection(test_db_path)
    try:
        with immediate_transaction(conn):
            conn.execute(
                "UPDATE orders SET ready_at = ? WHERE id = ?",
                (to_utc_iso(utc_now() - timedelta(minutes=20)), order_id),
            )
        flagged = process_no_shows(conn)
        assert flagged == 1
        order_row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
        offer_row = conn.execute("SELECT * FROM rescue_offers WHERE order_id = ?", (order_id,)).fetchone()
        assert order_row["status"] == "NO_SHOW_FLAGGED"
        assert offer_row is not None and offer_row["status"] == "OPEN"
    finally:
        conn.close()


def test_unsafe_no_show_food_never_creates_rescue_offer(client: TestClient, auth_headers, test_db_path) -> None:
    h1 = auth_headers("student01@demo.local")
    kitchen_hdrs = auth_headers("kitchen01@demo.local")

    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 1}]},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    ).json()["id"]
    slot_id = client.get("/api/v1/slots?lane=STUDENT", headers=h1).json()[0]["id"]
    client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    )
    client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    )
    client.post(f"/api/v1/kitchen/orders/{order_id}/status", json={"to": "PREPARING"}, headers=kitchen_hdrs)
    client.post(f"/api/v1/kitchen/orders/{order_id}/status", json={"to": "READY"}, headers=kitchen_hdrs)

    # Backdate ready_at by 60 mins (> max_hold_minutes=45) -> food is unsafe to offer!
    conn = get_connection(test_db_path)
    try:
        with immediate_transaction(conn):
            conn.execute(
                "UPDATE orders SET ready_at = ? WHERE id = ?",
                (to_utc_iso(utc_now() - timedelta(minutes=60)), order_id),
            )
        flagged = process_no_shows(conn)
        assert flagged == 1
        order_row = conn.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()
        offer_row = conn.execute("SELECT * FROM rescue_offers WHERE order_id = ?", (order_id,)).fetchone()
        assert order_row["status"] == "NO_SHOW_FLAGGED"
        assert offer_row is None
    finally:
        conn.close()


def test_seeded_no_show_ready_order_produces_rescue_offer(test_db_path) -> None:
    import seed  # type: ignore[import-not-found]

    seed.seed_database(test_db_path, include_demo_ready_order=True)
    # Rerun is safe and does not duplicate
    seed.seed_database(test_db_path, include_demo_ready_order=True)

    conn = get_connection(test_db_path)
    try:
        ready_cnt = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE status = 'READY'").fetchone()["c"]
        assert ready_cnt == 1
        assert process_no_shows(conn) == 1
        offers = conn.execute("SELECT * FROM rescue_offers WHERE status = 'OPEN'").fetchall()
        assert len(offers) == 1
    finally:
        conn.close()
