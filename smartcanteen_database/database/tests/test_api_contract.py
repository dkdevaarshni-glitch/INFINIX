"""API Contract & Error Mapping Tests (Phase 7)."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
INT_DIR = DB_DIR / "integration"
for p in (str(DB_DIR), str(INT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    claim_rescue_offer,
    confirm_and_execute_ai_action,
    confirm_payment,
    create_ai_pending_action,
    create_order,
    get_user_by_email,
    managed_conn,
    record_payment_failure,
    reserve_pickup_slot,
    update_order_status,
)
from integration_examples import example_login_flow, map_db_error_to_http  # noqa: E402
from integration_smoke_test import run_smoke_tests  # noqa: E402
from seed import seed_database  # noqa: E402


def test_api_contract_error_mapping_and_smoke() -> None:
    assert run_smoke_tests() == 0

    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "contract.db", reset=True)

        # Valid login vs invalid login
        user = example_login_flow(db_path, "student01@demo.local", "demo123")
        assert user["role"] == "STUDENT"

        with pytest.raises(SmartCanteenDBError) as exc_auth:
            example_login_flow(db_path, "student01@demo.local", "badpass")
        code, body = map_db_error_to_http(exc_auth.value, "r_auth")
        assert code == 401 and body["error"]["code"] == "UNAUTHORIZED" and body["error"]["request_id"] == "r_auth"

        with managed_conn(db_path) as conn:
            assert get_user_by_email(conn, "no_such@demo.local") is None
            s01 = int(user["id"])
            s07 = int(get_user_by_email(conn, "student07@demo.local")["id"])
            kitchen = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            puff_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Veg Puff'").fetchone()["id"])
            low_slot_id = int(conn.execute("SELECT id FROM pickup_slots WHERE is_exceptional_final = 1 LIMIT 1").fetchone()["id"])
            reg_slot_id = int(conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 LIMIT 1").fetchone()["id"])

            # Invalid order creation (empty items)
            with pytest.raises(SmartCanteenDBError) as exc_val:
                create_order(conn, s01, "STUDENT", [], "c-empty")
            assert map_db_error_to_http(exc_val.value)[0] == 422

            # Inventory unavailable
            with pytest.raises(SmartCanteenDBError) as exc_oos:
                create_order(conn, s01, "STUDENT", [{"menu_item_id": puff_id, "qty": 10}], "c-oos")
            assert map_db_error_to_http(exc_oos.value)[0] == 409

            # Duplicate idempotency conflict (different user reusing key)
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "c-dup-key")
            with pytest.raises(SmartCanteenDBError) as exc_idem:
                create_order(conn, s07, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "c-dup-key")
            assert map_db_error_to_http(exc_idem.value)[0] == 409

            # Slot full
            o2 = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "c-o2")
            o3 = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "c-o3")
            reserve_pickup_slot(conn, o1["order_id"], s01, low_slot_id, "c-sr1")
            reserve_pickup_slot(conn, o2["order_id"], s01, low_slot_id, "c-sr2")
            with pytest.raises(SmartCanteenDBError) as exc_full:
                reserve_pickup_slot(conn, o3["order_id"], s01, low_slot_id, "c-sr3")
            assert map_db_error_to_http(exc_full.value)[0] == 409

            # Payment failure -> success -> invalid transition
            reserve_pickup_slot(conn, o3["order_id"], s01, reg_slot_id, "c-sr3-reg")
            assert record_payment_failure(conn, o3["order_id"], s01, "c-pfail")["status"] == "FAILED"
            assert confirm_payment(conn, o3["order_id"], s01, "c-psucc")["status"] == "SUCCEEDED"

            with pytest.raises(SmartCanteenDBError) as exc_trans:
                update_order_status(conn, o3["order_id"], "READY", kitchen)
            assert map_db_error_to_http(exc_trans.value)[0] == 409

            # Unauthorized AI action & duplicate rescue claim
            pa = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": o3["order_id"]})
            with pytest.raises(SmartCanteenDBError) as exc_ai:
                confirm_and_execute_ai_action(conn, pa["pending_action_id"], s07, lambda *_: {"ok": True})
            assert map_db_error_to_http(exc_ai.value)[0] == 403

            offer_id = int(conn.execute("SELECT id FROM rescue_offers WHERE status = 'OPEN' LIMIT 1").fetchone()["id"])
            claim_rescue_offer(conn, offer_id, s01)
            with pytest.raises(SmartCanteenDBError) as exc_res:
                claim_rescue_offer(conn, offer_id, s07)
            assert map_db_error_to_http(exc_res.value)[0] == 409
