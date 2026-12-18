"""Order creation, idempotency, and ownership tests."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient


def test_create_order_valid_and_idempotent(client: TestClient, auth_headers) -> None:
    hdrs = auth_headers("student01@demo.local")
    idem_key = str(uuid.uuid4())
    payload = {"items": [{"item_id": 1, "qty": 2}]}

    r1 = client.post("/api/v1/orders", json=payload, headers={**hdrs, "Idempotency-Key": idem_key})
    assert r1.status_code == 201
    b1 = r1.json()
    assert b1["status"] == "PLACED"
    assert b1["total_paise"] == 9000
    assert len(b1["items"]) == 1

    # Identical retry returns the same order
    r2 = client.post("/api/v1/orders", json=payload, headers={**hdrs, "Idempotency-Key": idem_key})
    assert r2.status_code == 201
    assert r2.json()["id"] == b1["id"]

    # Reused key with different payload -> 409 IDEMPOTENCY_CONFLICT
    r3 = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 3}]},
        headers={**hdrs, "Idempotency-Key": idem_key},
    )
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_create_order_invalid_item_and_qty(client: TestClient, auth_headers) -> None:
    hdrs = auth_headers("student01@demo.local")

    r_missing = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 99999, "qty": 1}]},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_missing.status_code == 404
    assert r_missing.json()["error"]["code"] == "NOT_FOUND"

    r_bad_qty = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 0}]},
        headers={**hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_bad_qty.status_code == 422
    assert r_bad_qty.json()["error"]["code"] == "VALIDATION_ERROR"


def test_order_ownership_enforcement(client: TestClient, auth_headers) -> None:
    h1 = auth_headers("student01@demo.local")
    h2 = auth_headers("student02@demo.local")
    kitchen_hdrs = auth_headers("kitchen01@demo.local")

    created = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 1}]},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    ).json()
    order_id = created["id"]

    # Other student forbidden
    r_other = client.get(f"/api/v1/orders/{order_id}", headers=h2)
    assert r_other.status_code == 403
    assert r_other.json()["error"]["code"] == "FORBIDDEN"

    # Owner and kitchen allowed
    assert client.get(f"/api/v1/orders/{order_id}", headers=h1).status_code == 200
    assert client.get(f"/api/v1/orders/{order_id}", headers=kitchen_hdrs).status_code == 200

    # List orders returns only owner's orders
    h1_list = client.get("/api/v1/orders", headers=h1).json()
    h2_list = client.get("/api/v1/orders", headers=h2).json()
    assert any(o["id"] == order_id for o in h1_list)
    assert all(o["id"] != order_id for o in h2_list)


def test_cancel_confirmed_order_restores_inventory_and_slot(client: TestClient, auth_headers, test_db_path) -> None:
    from app.db import get_connection
    from app.security.rbac import AuthenticatedUser
    from app.services.notification_service import list_user_notifications
    from app.services.order_service import cancel_order

    h1 = auth_headers("student01@demo.local")
    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 3}]},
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

    conn = get_connection(test_db_path)
    try:
        inv_before = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = 1").fetchone()
        assert int(inv_before["on_hand"]) == 22
        assert int(inv_before["reserved"]) == 0

        user = AuthenticatedUser(id=1, name="Student One", email="student01@demo.local", role="STUDENT", is_active=True, reliability_score=100.0)
        cancel_order(conn, user=user, order_id=order_id, reason="Changed mind before prep")

        inv_after = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = 1").fetchone()
        slot_after = conn.execute("SELECT booked FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
        tok_after = conn.execute("SELECT status FROM pickup_tokens WHERE order_id = ?", (order_id,)).fetchone()
        notifs = list_user_notifications(conn, user_id=1)

        assert int(inv_after["on_hand"]) == 25
        assert int(inv_after["reserved"]) == 0
        assert int(slot_after["booked"]) == 0
        assert tok_after["status"] == "CANCELLED"
        assert any(n["event_type"] == "ORDER_CANCELLED" for n in notifs)
    finally:
        conn.close()


def test_http_cancel_order_and_notifications_endpoint(client: TestClient, auth_headers) -> None:
    h1 = auth_headers("student01@demo.local")
    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 1}]},
        headers={**h1, "Idempotency-Key": str(uuid.uuid4())},
    ).json()["id"]

    cancel_resp = client.post(
        f"/api/v1/orders/{order_id}/cancel",
        json={"reason": "Customer requested cancel"},
        headers=h1,
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"

    notif_resp = client.get("/api/v1/notifications", headers=h1)
    assert notif_resp.status_code == 200
    events = [n["event_type"] for n in notif_resp.json()]
    assert "ORDER_PLACED" in events
    assert "ORDER_CANCELLED" in events
