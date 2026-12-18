"""Mock payment and token generation tests."""

from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

from app.db import get_connection, immediate_transaction
from app.utils.datetime_utils import to_utc_iso, utc_now


def _create_and_hold(client: TestClient, hdrs: dict[str, str], item_id: int = 1, qty: int = 2) -> tuple[int, int]:
    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": item_id, "qty": qty}]},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    ).json()["id"]
    slot_id = client.get("/api/v1/slots?lane=STUDENT", headers=hdrs).json()[0]["id"]
    res = client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert res.status_code == 200
    return int(order_id), int(res.json()["reservation_id"])


def test_mock_payment_retry_and_duplicate_prevention(client: TestClient, auth_headers, test_db_path) -> None:
    hdrs = auth_headers("student01@demo.local")
    order_id, _ = _create_and_hold(client, hdrs, item_id=1, qty=2)
    pay_key = str(uuid.uuid4())

    r1 = client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**hdrs, "Idempotency-Key": pay_key},
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["status"] == "SUCCESS"
    assert b1["provider"] == "MOCK"
    assert b1["token"]["qr"].startswith("SMARTCANTEEN:")

    # Retry with same key returns exact same payment and token
    r2 = client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**hdrs, "Idempotency-Key": pay_key},
    )
    assert r2.status_code == 200
    assert r2.json() == b1

    # Different key on already paid order is rejected
    r3 = client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"

    conn = get_connection(test_db_path)
    try:
        pay_cnt = conn.execute("SELECT COUNT(*) AS c FROM payments WHERE order_id = ?", (order_id,)).fetchone()["c"]
        tok_cnt = conn.execute("SELECT COUNT(*) AS c FROM pickup_tokens WHERE order_id = ?", (order_id,)).fetchone()["c"]
        inv = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = 1").fetchone()
        assert pay_cnt == 1
        assert tok_cnt == 1
        assert int(inv["on_hand"]) == 23
        assert int(inv["reserved"]) == 0
    finally:
        conn.close()


def test_expired_reservation_payment_rejected(client: TestClient, auth_headers, test_db_path) -> None:
    hdrs = auth_headers("student01@demo.local")
    order_id, res_id = _create_and_hold(client, hdrs)

    conn = get_connection(test_db_path)
    try:
        past_iso = to_utc_iso(utc_now() - timedelta(minutes=2))
        with immediate_transaction(conn):
            conn.execute("UPDATE slot_reservations SET expires_at = ? WHERE id = ?", (past_iso, res_id))
    finally:
        conn.close()

    resp = client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "RESERVATION_EXPIRED"


def test_pickup_token_qr_verification_and_reuse_rejection(client: TestClient, auth_headers, test_db_path) -> None:
    import pytest
    from app.exceptions import InvalidStatusTransitionError, NotFoundError
    from app.services.token_service import verify_pickup_token

    hdrs = auth_headers("student01@demo.local")
    kitchen_hdrs = auth_headers("kitchen01@demo.local")
    order_id, _ = _create_and_hold(client, hdrs, item_id=1, qty=1)
    pay = client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    ).json()
    qr = pay["token"]["qr"]

    conn = get_connection(test_db_path)
    try:
        verified = verify_pickup_token(conn, qr_payload=qr)
        assert verified["order_id"] == order_id
        assert verified["token_status"] == "ACTIVE"

        with pytest.raises(NotFoundError):
            verify_pickup_token(conn, qr_payload="SMARTCANTEEN:999:999:tampered")
    finally:
        conn.close()

    # Collect order and verify QR cannot be reused
    client.post(f"/api/v1/kitchen/orders/{order_id}/status", json={"to": "PREPARING"}, headers=kitchen_hdrs)
    client.post(f"/api/v1/kitchen/orders/{order_id}/status", json={"to": "READY"}, headers=kitchen_hdrs)
    client.post(f"/api/v1/kitchen/orders/{order_id}/status", json={"to": "COLLECTED"}, headers=kitchen_hdrs)

    conn = get_connection(test_db_path)
    try:
        with pytest.raises(InvalidStatusTransitionError):
            verify_pickup_token(conn, qr_payload=qr)
    finally:
        conn.close()
