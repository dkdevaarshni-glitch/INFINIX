"""
Verified FastAPI-ready Python usage examples calling `database/db_helpers.py` directly.

Demonstrates all 14 contract operations cleanly without FastAPI routes, JWT middleware,
Gemini HTTP calls, or external environment setup:
1.  Creating an order (STUDENT & OFFLINE POS walk-in attribution)
2.  Booking a pickup slot
3.  Reading available regular slots (`include_exceptional=False`)
4.  Using an exceptional buffer slot (`include_exceptional=True`)
5.  Updating order status (`CONFIRMED -> PREPARING -> READY`)
6.  Processing a payment result (`record_payment_failure` & `confirm_payment`)
7.  Processing refunds (`cancel_order` full refund & `record_rescue_recovery_refund`)
8.  Verifying a QR token & collecting an order (`verify_qr_token` & `collect_order`)
9.  Processing a no-show (`process_no_show`)
10. Creating & claiming a rescue offer (`create_rescue_offer`, `list_open_rescue_offers`, `claim_rescue_offer`)
11. Creating & confirming an AI pending action (`create_ai_conversation`, `create_ai_pending_action`, `confirm_and_execute_ai_action`)
12. Reading admin analytics (`get_admin_analytics`)
13. Managing complaints (`create_complaint`, `get_complaints`, `update_complaint_status`)
14. Managing menu items (`create_menu_item`, `update_menu_item`, `set_menu_item_availability`, `adjust_inventory`)

Run standalone:
    python database/integration/backend_usage_examples.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    adjust_inventory,
    append_ai_message,
    cancel_order,
    claim_rescue_offer,
    collect_order,
    confirm_and_execute_ai_action,
    confirm_payment,
    create_ai_conversation,
    create_ai_pending_action,
    create_complaint,
    create_menu_item,
    create_order,
    create_rescue_offer,
    create_user_session,
    get_admin_analytics,
    get_available_slots,
    get_complaints,
    get_menu_items,
    get_system_config,
    get_user_by_email,
    get_user_by_id,
    get_user_session,
    hash_qr_secret,
    list_open_rescue_offers,
    managed_conn,
    process_no_show,
    record_payment_failure,
    record_rescue_recovery_refund,
    reserve_pickup_slot,
    set_menu_item_availability,
    update_complaint_status,
    update_menu_item,
    update_order_status,
    utc_now_iso,
    verify_qr_token,
)
from seed import seed_database  # noqa: E402


def run_all_examples(db_path: str | Path | None = None) -> dict[str, Any]:
    """Execute all 14 contract examples against an isolated database (never touches caller defaults unless given)."""
    if db_path is None:
        with tempfile.TemporaryDirectory(prefix="smartcanteen_examples_") as tmp:
            seeded = seed_database(Path(tmp) / "examples.db", reset=True)
            return _execute_examples(seeded)
    return _execute_examples(Path(db_path))


def _execute_examples(db_path: Path) -> dict[str, Any]:
    results: dict[str, Any] = {}
    with managed_conn(db_path) as conn:
        student = get_user_by_email(conn, "student01@demo.local")
        student2 = get_user_by_email(conn, "student07@demo.local")
        kitchen = get_user_by_email(conn, "kitchen01@demo.local")
        admin = get_user_by_email(conn, "admin01@demo.local")
        assert student and student2 and kitchen and admin

        s_id = int(student["id"])
        s2_id = int(student2["id"])
        k_id = int(kitchen["id"])
        a_id = int(admin["id"])
        service_date = str(conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date LIMIT 1").fetchone()["service_date"])
        # Anchor at 03:00Z (08:30 IST) so examples pass reliably at any time of day
        now = f"{service_date}T03:00:00Z"

        # Example 0: User lookup & Session lookup
        profile = get_user_by_id(conn, s_id)
        assert profile is not None and profile["role"] == "STUDENT"
        jti_hash = hash_qr_secret("handover-demo-jti-1")
        create_user_session(conn, s_id, jti_hash, utc_now_iso(3600), now_utc=now)
        sess = get_user_session(conn, jti_hash, now_utc=now)
        assert sess is not None and sess["is_valid"] is True
        results["0_session_and_user_lookup"] = {"user_id": s_id, "session_id": sess["id"], "is_valid": sess["is_valid"]}

        menu = get_menu_items(conn, only_available=True)
        dosa = next(m for m in menu if m["name"] == "Dosa")
        dosa_id = int(dosa["id"])

        # Adjust stock generously so isolated example flows never run dry
        adjust_inventory(conn, dosa_id, delta_qty=30, actor_id=k_id, reason="Example scenario restock", now_utc=now)

        # Example 3: Reading available regular slots (excludes exceptional buffer slots by default)
        regular_slots = get_available_slots(conn, service_date, "STUDENT", now_utc=now)
        assert len(regular_slots) >= 1 and all(int(s["is_exceptional_final"]) == 0 for s in regular_slots)
        results["3_regular_slots_count"] = len(regular_slots)
        target_slot_id = int(regular_slots[-1]["id"])

        # Example 1: Creating an order (student online + offline POS walk-in attribution)
        order1 = create_order(conn, s_id, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], idempotency_key="ex-ord-1", now_utc=now)
        offline_pos = create_order(
            conn,
            user_id=s_id,
            lane="OFFLINE",
            items=[{"menu_item_id": dosa_id, "qty": 1}],
            idempotency_key="ex-ord-pos-1",
            now_utc=now,
            pos_actor_id=k_id,
        )
        assert order1["status"] == "PLACED" and offline_pos["lane"] == "OFFLINE"
        results["1_order_created"] = order1

        # Example 2: Booking a regular pickup slot
        res1 = reserve_pickup_slot(conn, order1["order_id"], s_id, target_slot_id, idempotency_key="ex-res-1", now_utc=now)
        assert res1["status"] == "HELD"
        results["2_slot_reserved"] = res1

        # Example 6: Processing payment failure + payment success
        fail_res = record_payment_failure(conn, order1["order_id"], s_id, idempotency_key="ex-pay-fail-1", now_utc=now)
        assert fail_res["status"] == "FAILED"
        pay_res = confirm_payment(conn, order1["order_id"], s_id, idempotency_key="ex-pay-ok-1", now_utc=now)
        assert pay_res["status"] == "SUCCEEDED" and pay_res.get("qr_secret")
        results["6_payment_confirmed"] = {"payment_id": pay_res["payment_id"], "token_no": pay_res["token_no"]}

        # Example 5: Updating order status (CONFIRMED -> PREPARING -> READY)
        s_prep = update_order_status(conn, order1["order_id"], "PREPARING", k_id, reason="Cooking started", now_utc=now)
        s_ready = update_order_status(conn, order1["order_id"], "READY", k_id, reason="Ready at counter", now_utc=now)
        assert s_prep["status"] == "PREPARING" and s_ready["status"] == "READY"
        results["5_order_status_ready"] = s_ready

        # Example 8: Verifying QR token & collecting order
        qr_check = verify_qr_token(conn, order1["order_id"], pay_res["qr_secret"])
        assert qr_check["valid"] is True
        coll = collect_order(conn, order1["order_id"], pay_res["qr_secret"], staff_actor_id=k_id, now_utc=now)
        assert coll["status"] == "COLLECTED"
        results["8_collected"] = coll

        # Example 4: Using an exceptional buffer slot (`include_exceptional=True`)
        exc_slots = [s for s in get_available_slots(conn, service_date, "STUDENT", include_exceptional=True, now_utc=now) if int(s["is_exceptional_final"]) == 1]
        assert len(exc_slots) >= 1
        exc_slot_id = int(exc_slots[0]["id"])
        order_exc = create_order(conn, s_id, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], idempotency_key="ex-ord-exc", now_utc=now)
        exc_hold = reserve_pickup_slot(conn, order_exc["order_id"], s_id, exc_slot_id, idempotency_key="ex-res-exc", now_utc=now)
        assert exc_hold["slot_id"] == exc_slot_id
        results["4_exceptional_buffer_slot"] = exc_hold

        # Example 7 (part 1) & 11: AI pending action executing nested cancel_order + full cancellation refund
        conv = create_ai_conversation(conn, s_id, session_reference="ex-ai-conv-1", now_utc=now)
        append_ai_message(conn, conv["conversation_id"], s_id, "USER", "Cancel my extra order please", now_utc=now)
        confirm_payment(conn, order_exc["order_id"], s_id, idempotency_key="ex-pay-exc", now_utc=now)
        pending = create_ai_pending_action(
            conn,
            user_id=s_id,
            tool="cancel_order",
            args_dict={"order_id": order_exc["order_id"]},
            now_utc=now,
            conversation_id=conv["conversation_id"],
        )

        def _dispatch_ai_tool(tx_conn: Any, uid: int, tool: str, args: dict[str, Any]) -> dict[str, Any]:
            if tool == "cancel_order":
                # MUST reuse tx_conn so nested writes execute via SAVEPOINT atomically
                return cancel_order(tx_conn, int(args["order_id"]), actor_id=uid, reason="Cancelled via AI confirmation", now_utc=now)
            raise ValueError(f"Unsupported tool: {tool}")

        ai_exec = confirm_and_execute_ai_action(conn, pending["pending_action_id"], s_id, _dispatch_ai_tool, now_utc=now)
        assert ai_exec["status"] == "CONFIRMED" and ai_exec["result"]["status"] == "CANCELLED"
        assert ai_exec["result"]["refund_id"] is not None
        results["11_ai_action_executed"] = ai_exec

        # Example 9, 10 & 7 (part 2): Processing a no-show -> rescue offer -> claim -> resale recovery refund
        order_ns = create_order(conn, s_id, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], idempotency_key="ex-ord-ns", now_utc=now)
        reserve_pickup_slot(conn, order_ns["order_id"], s_id, target_slot_id, idempotency_key="ex-res-ns", now_utc=now)
        confirm_payment(conn, order_ns["order_id"], s_id, idempotency_key="ex-pay-ns", now_utc=now)
        update_order_status(conn, order_ns["order_id"], "PREPARING", k_id, now_utc=now)
        update_order_status(conn, order_ns["order_id"], "READY", k_id, now_utc=now)

        slot_end = str(conn.execute("SELECT ends_at FROM pickup_slots WHERE id = ?", (target_slot_id,)).fetchone()["ends_at"])
        grace_min = int(get_system_config(conn, "grace_min")["value"])
        from datetime import datetime, timedelta, timezone

        after_grace_utc = (datetime.fromisoformat(slot_end.replace("Z", "+00:00")) + timedelta(minutes=grace_min + 2)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        no_show = process_no_show(conn, order_ns["order_id"], k_id, reliability_penalty=-10, now_utc=after_grace_utc)
        assert no_show["status"] == "FLAGGED"
        results["9_no_show_flagged"] = no_show

        ns_item_id = int(conn.execute("SELECT id FROM order_items WHERE order_id = ? LIMIT 1", (order_ns["order_id"],)).fetchone()["id"])
        offer = create_rescue_offer(conn, ns_item_id, price_paise=2500, actor_id=k_id, expires_in_min=15, now_utc=after_grace_utc)
        open_offers = list_open_rescue_offers(conn, now_utc=after_grace_utc)
        assert any(int(o["id"]) == offer["offer_id"] for o in open_offers)
        claim = claim_rescue_offer(conn, offer["offer_id"], user_id=s2_id, now_utc=after_grace_utc)
        rec_refund = record_rescue_recovery_refund(conn, offer["offer_id"], actor_id=k_id, recovery_refund_paise=1500, now_utc=after_grace_utc)
        assert claim["status"] == "CLAIMED" and rec_refund["amount_paise"] == 1500
        results["10_rescue_claimed"] = claim
        results["7_rescue_recovery_refund"] = rec_refund

        # Example 13: Managing complaints
        comp = create_complaint(conn, s_id, "FOOD_QUALITY", "Dosa arrived cold during rush", order_id=order1["order_id"])
        open_comps = get_complaints(conn, status="OPEN")
        assert any(int(c["id"]) == comp["complaint_id"] for c in open_comps)
        comp_upd = update_complaint_status(conn, comp["complaint_id"], "RESOLVED", admin_actor_id=a_id, assigned_admin_id=a_id, resolution="Issued replacement voucher", now_utc=now)
        assert comp_upd["status"] == "RESOLVED"
        results["13_complaint_resolved"] = comp_upd

        # Example 14: Managing menu items
        cat_id = int(conn.execute("SELECT id FROM menu_categories LIMIT 1").fetchone()["id"])
        new_item = create_menu_item(
            conn,
            category_id=cat_id,
            name="Contract Test Vada Pav",
            price_paise=2500,
            prep_elapsed_sec=90,
            max_hold_minutes=25,
            actor_id=k_id,
            initial_on_hand=20,
            station_requirements=[{"station_name": "FRYER", "workload_sec_per_unit": 45, "counter_workload_sec_per_order": 15}],
            now_utc=now,
        )
        upd_item = update_menu_item(conn, new_item["id"], actor_id=a_id, price_paise=3000, now_utc=now)
        avail_item = set_menu_item_availability(conn, new_item["id"], is_available=False, actor_id=k_id, now_utc=now)
        assert upd_item["price_paise"] == 3000 and avail_item["is_available"] == 0
        results["14_menu_managed"] = avail_item

        # Example 12: Reading admin analytics
        analytics = get_admin_analytics(conn, start_date=service_date, end_date=service_date)
        assert "daily_orders" in analytics and "revenue_summaries" in analytics
        results["12_analytics_keys"] = sorted(analytics.keys())

    return results


if __name__ == "__main__":
    summary = run_all_examples()
    print("PASS: Verified all 14 SmartCanteen backend usage examples:")
    for key in sorted(summary):
        print(f"  - {key}: OK")
