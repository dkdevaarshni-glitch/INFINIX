"""Admin analytics, config audit, health, and OpenAPI docs tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db import get_connection


def test_health_and_openapi_routes(client: TestClient) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "service": "smartcanteen_backend"}

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    paths = set(openapi.json()["paths"].keys())
    expected = {
        "/api/v1/auth/login",
        "/api/v1/menu",
        "/api/v1/orders",
        "/api/v1/orders/{order_id}",
        "/api/v1/slots",
        "/api/v1/orders/{order_id}/book-slot",
        "/api/v1/orders/{order_id}/cancel",
        "/api/v1/payments",
        "/api/v1/kitchen/board",
        "/api/v1/kitchen/orders/{order_id}/status",
        "/api/v1/kitchen/tokens/verify",
        "/api/v1/rescue/offers",
        "/api/v1/rescue/offers/{offer_id}/claim",
        "/api/v1/notifications",
        "/api/v1/assistant/chat",
        "/api/v1/assistant/actions/{action_id}/confirm",
        "/api/v1/assistant/actions/{action_id}/cancel",
        "/api/v1/admin/analytics/summary",
        "/api/v1/admin/analytics/operational",
        "/api/v1/admin/config",
    }
    assert expected.issubset(paths)


def test_admin_analytics_is_labelled_simulated(client: TestClient, auth_headers) -> None:
    admin_hdrs = auth_headers("admin01@demo.local")
    resp = client.get("/api/v1/admin/analytics/summary", headers=admin_hdrs)
    assert resp.status_code == 200
    body = resp.json()
    assert body["label"] == "SIMULATED"
    assert body["baseline"]["avg_wait_min"] > body["smart"]["avg_wait_min"]


def test_admin_config_validation_and_audit(client: TestClient, auth_headers, test_db_path) -> None:
    admin_hdrs = auth_headers("admin01@demo.local")

    # Unsafe config rejected
    bad = client.patch(
        "/api/v1/admin/config",
        json={"grace_min": 50, "max_hold_minutes": 20},
        headers=admin_hdrs,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

    # Valid config update persisted and audited (including fractional handover_min)
    good = client.patch(
        "/api/v1/admin/config",
        json={"offline_pct": 15, "grace_min": 12, "handover_min": 0.75},
        headers=admin_hdrs,
    )
    assert good.status_code == 200
    assert good.json()["offline_pct"] == 15
    assert good.json()["grace_min"] == 12
    assert good.json()["handover_min"] == 0.75

    conn = get_connection(test_db_path)
    try:
        logs = conn.execute("SELECT config_key, new_value FROM config_audit_logs").fetchall()
        keys = {r["config_key"]: r["new_value"] for r in logs}
        assert keys["offline_pct"] == "15"
        assert keys["grace_min"] == "12"
        assert keys["handover_min"] == "0.75"
    finally:
        conn.close()

    # Future slot listing reflects updated offline_pct with ceil rounding (capacity=30, ceil(30*0.15)=5 -> remaining=25)
    slots = client.get("/api/v1/slots?lane=STUDENT", headers=admin_hdrs).json()
    assert slots[0]["capacity"] == 30
    assert slots[0]["remaining"] == 25


def test_operational_analytics_and_idempotent_pickup_reminders(client: TestClient, auth_headers, test_db_path) -> None:
    import uuid
    from app.services.scheduler_service import send_pickup_reminders

    student_hdrs = auth_headers("student01@demo.local")
    admin_hdrs = auth_headers("admin01@demo.local")

    before_op = client.get("/api/v1/admin/analytics/operational", headers=admin_hdrs).json()
    before_rev = before_op["orders"]["confirmed_or_later_revenue_paise"]

    order_id = client.post(
        "/api/v1/orders",
        json={"items": [{"item_id": 1, "qty": 2}]},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    ).json()["id"]
    slot_id = client.get("/api/v1/slots?lane=STUDENT", headers=student_hdrs).json()[0]["id"]
    client.post(
        f"/api/v1/orders/{order_id}/book-slot",
        json={"slot_id": slot_id},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )
    client.post(
        "/api/v1/payments",
        json={"order_id": order_id, "method": "MOCK"},
        headers={**student_hdrs, "Idempotency-Key": str(uuid.uuid4())},
    )

    op_resp = client.get("/api/v1/admin/analytics/operational", headers=admin_hdrs)
    assert op_resp.status_code == 200
    op_body = op_resp.json()
    assert op_body["label"] == "OPERATIONAL"
    assert op_body["orders"]["total_orders"] >= 1
    assert op_body["orders"]["confirmed_or_later_revenue_paise"] - before_rev == 9000
    assert op_body["slots"]["total_booked"] == 1
    assert op_body["workload"]["active_prep_load_min"] == 8.0

    # Pickup reminders run idempotently
    conn = get_connection(test_db_path)
    try:
        assert send_pickup_reminders(conn) == 1
        assert send_pickup_reminders(conn) == 0
    finally:
        conn.close()
