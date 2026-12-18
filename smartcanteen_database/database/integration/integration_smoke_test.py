"""
API Contract & Backend Integration Smoke Test (Phase 7 & Phase 8).

Simulates every FastAPI-to-database contract call and verifies predictable
SmartCanteenDBError -> HTTP /api/v1 error mapping.

Usage:
    python database/integration/integration_smoke_test.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    begin_immediate,
    claim_rescue_offer,
    confirm_and_execute_ai_action,
    confirm_payment,
    create_ai_pending_action,
    create_order,
    get_admin_analytics,
    get_user_by_email,
    managed_conn,
    record_payment_failure,
    reserve_pickup_slot,
    update_order_status,
)
from integration_examples import (  # noqa: E402
    example_full_order_checkout_flow,
    example_login_flow,
    map_db_error_to_http,
)
from seed import seed_database  # noqa: E402


def run_smoke_tests() -> int:
    with tempfile.TemporaryDirectory(prefix="smartcanteen_api_smoke_") as tmp:
        db_path = seed_database(Path(tmp) / "smoke.db", reset=True)

        # 1. Valid & invalid user lookup
        user_info = example_login_flow(db_path, "student01@demo.local", "demo123")
        assert user_info["role"] == "STUDENT"

        try:
            example_login_flow(db_path, "missing@demo.local", "demo123")
            raise AssertionError("Expected UNAUTHORIZED")
        except SmartCanteenDBError as exc:
            status, body = map_db_error_to_http(exc, "req_1")
            assert status == 401 and body["error"]["code"] == "UNAUTHORIZED"

        with managed_conn(db_path) as conn:
            assert get_user_by_email(conn, "missing@demo.local") is None
            s01 = int(user_info["id"])
            s07 = int(get_user_by_email(conn, "student07@demo.local")["id"])
            kitchen = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            puff_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Veg Puff'").fetchone()["id"])
            low_slot = conn.execute("SELECT id, service_date FROM pickup_slots WHERE is_exceptional_final = 1 LIMIT 1").fetchone()
            reg_slot = conn.execute("SELECT id, service_date FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at DESC LIMIT 1").fetchone()

            # 2. Valid order creation & invalid order creation
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "smoke-o1")
            assert o1["status"] == "PLACED"

            try:
                create_order(conn, s01, "STUDENT", [], "smoke-empty")
                raise AssertionError("Expected VALIDATION_ERROR")
            except SmartCanteenDBError as exc:
                status, body = map_db_error_to_http(exc, "req_2")
                assert status == 422 and body["error"]["code"] == "VALIDATION_ERROR"

            # 3. Duplicate idempotency request
            o1_dup = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "smoke-o1")
            assert o1_dup["idempotent_replay"] is True

            # 4. Inventory unavailable response (Veg Puff has stock 2)
            try:
                create_order(conn, s01, "STUDENT", [{"menu_item_id": puff_id, "qty": 3}], "smoke-oos")
                raise AssertionError("Expected OUT_OF_STOCK")
            except SmartCanteenDBError as exc:
                status, body = map_db_error_to_http(exc, "req_3")
                assert status == 409 and body["error"]["code"] == "OUT_OF_STOCK"

            # 5. Slot full response (low_slot capacity = 2)
            o_a = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "smoke-oa")
            o_b = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "smoke-ob")
            o_c = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "smoke-oc")
            reserve_pickup_slot(conn, o_a["order_id"], s01, low_slot["id"], "smoke-sra")
            reserve_pickup_slot(conn, o_b["order_id"], s01, low_slot["id"], "smoke-srb")
            try:
                reserve_pickup_slot(conn, o_c["order_id"], s01, low_slot["id"], "smoke-src")
                raise AssertionError("Expected SLOT_FULL")
            except SmartCanteenDBError as exc:
                status, body = map_db_error_to_http(exc, "req_4")
                assert status == 409 and body["error"]["code"] == "SLOT_FULL"

            # 6. Payment failure then payment success
            reserve_pickup_slot(conn, o1["order_id"], s01, reg_slot["id"], "smoke-sr1")
            fail = record_payment_failure(conn, o1["order_id"], s01, "smoke-pfail")
            assert fail["status"] == "FAILED"
            pay = confirm_payment(conn, o1["order_id"], s01, "smoke-pok")
            assert pay["status"] == "SUCCEEDED" and pay["token_no"] >= 1

            # 7. Invalid order transition (CONFIRMED -> READY skipping PREPARING)
            try:
                update_order_status(conn, o1["order_id"], "READY", kitchen)
                raise AssertionError("Expected INVALID_ORDER_STATUS")
            except SmartCanteenDBError as exc:
                status, body = map_db_error_to_http(exc, "req_5")
                assert status == 409 and body["error"]["code"] == "INVALID_ORDER_STATUS"

            # 8. Unauthorized AI action
            pa = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": o1["order_id"]})
            try:
                confirm_and_execute_ai_action(conn, pa["pending_action_id"], s07, lambda *_: {"ok": True})
                raise AssertionError("Expected FORBIDDEN")
            except SmartCanteenDBError as exc:
                status, body = map_db_error_to_http(exc, "req_6")
                assert status == 403 and body["error"]["code"] == "FORBIDDEN"

            # 9. Duplicate rescue claim
            offer_id = int(conn.execute("SELECT id FROM rescue_offers WHERE status = 'OPEN' LIMIT 1").fetchone()["id"])
            claim_rescue_offer(conn, offer_id, s01)
            try:
                claim_rescue_offer(conn, offer_id, s07)
                raise AssertionError("Expected OFFER_TAKEN")
            except SmartCanteenDBError as exc:
                status, body = map_db_error_to_http(exc, "req_7")
                assert status == 409 and body["error"]["code"] == "OFFER_TAKEN"

            analytics = get_admin_analytics(conn)
            assert "daily_orders" in analytics

        # 10. Full checkout helper
        flow_res = example_full_order_checkout_flow(db_path, s01, kitchen, reg_slot["service_date"])
        assert flow_res["final_status"] == "COLLECTED"

    print("PASS: All 10 backend integration smoke checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_smoke_tests())
