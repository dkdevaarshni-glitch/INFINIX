"""Kitchen board and order transition tests."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient


def _confirm_student_order(client: TestClient, student_hdrs: dict[str, str]) -> int:
    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 1}]},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    ).json()["id"]
    slot_id = client.get("/api/v1/slots?lane=STUDENT", headers=student_hdrs).json()[0]["id"]
    client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    pay = client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert pay.status_code == 200
    return int(order_id)


def test_kitchen_progression_and_invalid_transitions(client: TestClient, auth_headers) -> None:
    student_hdrs = auth_headers("student01@demo.local")
    kitchen_hdrs = auth_headers("kitchen01@demo.local")
    order_id = _confirm_student_order(client, student_hdrs)

    board = client.get("/api/v1/kitchen/board", headers=kitchen_hdrs)
    assert board.status_code == 200
    assert any(c["order_id"] == order_id for c in board.json()["CONFIRMED"])

    # Invalid skipped transition CONFIRMED -> READY
    r_skip = client.post(
        f"/api/v1/kitchen/orders/{order_id}/status",
        json={"to": "READY"},
        headers=kitchen_hdrs,
    )
    assert r_skip.status_code == 409
    assert r_skip.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"

    # Valid CONFIRMED -> PREPARING
    r_prep = client.post(
        f"/api/v1/kitchen/orders/{order_id}/status",
        json={"to": "PREPARING"},
        headers=kitchen_hdrs,
    )
    assert r_prep.status_code == 200
    assert r_prep.json()["to_status"] == "PREPARING"

    # Invalid backward transition PREPARING -> CONFIRMED
    r_back = client.post(
        f"/api/v1/kitchen/orders/{order_id}/status",
        json={"to": "CONFIRMED"},
        headers=kitchen_hdrs,
    )
    assert r_back.status_code == 409
    assert r_back.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"

    # Valid PREPARING -> READY -> COLLECTED
    assert (
        client.post(
            f"/api/v1/kitchen/orders/{order_id}/status",
            json={"to": "READY"},
            headers=kitchen_hdrs,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/kitchen/orders/{order_id}/status",
            json={"to": "COLLECTED"},
            headers=kitchen_hdrs,
        ).status_code
        == 200
    )

    # Duplicate collection prevented
    r_dup = client.post(
        f"/api/v1/kitchen/orders/{order_id}/status",
        json={"to": "COLLECTED"},
        headers=kitchen_hdrs,
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"


def test_kitchen_token_verify_endpoint(client: TestClient, auth_headers) -> None:
    student_hdrs = auth_headers("student01@demo.local")
    kitchen_hdrs = auth_headers("kitchen01@demo.local")

    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 1}]},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    ).json()["id"]
    slot_id = client.get("/api/v1/slots?lane=STUDENT", headers=student_hdrs).json()[0]["id"]
    client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    pay = client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    ).json()

    # Student forbidden from kitchen token verify
    assert client.post(
        "/api/v1/kitchen/tokens/verify",
        json={"qr": pay["token"]["qr"]},
        headers=student_hdrs,
    ).status_code == 403

    # Kitchen verifies active token
    v_ok = client.post(
        "/api/v1/kitchen/tokens/verify",
        json={"qr": pay["token"]["qr"]},
        headers=kitchen_hdrs,
    )
    assert v_ok.status_code == 200
    assert v_ok.json()["order_id"] == order_id
    assert v_ok.json()["token_status"] == "ACTIVE"
