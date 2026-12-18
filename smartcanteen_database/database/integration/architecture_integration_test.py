"""
Architecture-Wide Database Integration Simulation (Module L — Phase 4).

Simulates the complete 20-step SmartCanteen data lifecycle using actual
database helpers and SQLite transactions (no FastAPI or mocked DB results),
covering both successful checkout/collection and no-show/rescue/recovery paths.

Usage:
    python database/integration/architecture_integration_test.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    append_ai_message,
    cancel_order,
    check_database_integrity,
    claim_rescue_offer,
    collect_order,
    confirm_and_execute_ai_action,
    confirm_payment,
    create_ai_conversation,
    create_ai_pending_action,
    create_order,
    create_preparation_batch,
    create_rescue_offer,
    create_station_assignments_for_order,
    create_timetable_entry,
    get_admin_analytics,
    get_available_slots,
    get_break_periods,
    get_kitchen_workload,
    get_menu_items,
    get_order,
    get_orders_approaching_deadline,
    get_preparation_batches,
    get_preparation_queue,
    get_scheduling_rules,
    get_user_bita_decisions,
    get_user_by_email,
    get_user_notifications,
    get_user_timetable_for_date,
    managed_conn,
    mark_notification_read,
    process_no_show,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reconcile_workload,
    record_payment_failure,
    record_rescue_recovery_refund,
    reserve_pickup_slot,
    save_bita_decision,
    submit_feedback,
    update_order_status,
    update_preparation_batch_status,
    utc_now_iso,
    verify_password,
    verify_qr_token,
    withdraw_rescue_offer,
)
from seed import seed_database  # noqa: E402


def run_architecture_integration() -> int:
    with tempfile.TemporaryDirectory(prefix="smartcanteen_arch_sim_") as tmp:
        db_path = seed_database(Path(tmp) / "arch_sim.db", reset=True)

        with managed_conn(db_path) as conn:
            # 1. Student, staff, kitchen, admin account lookup & password verify
            s01_auth = get_user_by_email(conn, "student01@demo.local", include_password_hash=True)
            assert s01_auth is not None and verify_password("demo123", s01_auth["password_hash"])
            s01_id = int(s01_auth["id"])
            s07_id = int(get_user_by_email(conn, "student07@demo.local")["id"])
            staff_id = int(get_user_by_email(conn, "staff01@demo.local")["id"])
            kitchen_id = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])
            admin_id = int(get_user_by_email(conn, "admin01@demo.local")["id"])

            # Find tomorrow's slots (future clean service_date)
            service_date = conn.execute(
                "SELECT MAX(service_date) FROM pickup_slots"
            ).fetchone()[0]

            # 2. Student timetable creation + retrieval
            tt_dow = datetime.strptime(service_date, "%Y-%m-%d").weekday()
            # Ensure no clash for tomorrow's weekday
            tt = create_timetable_entry(conn, s01_id, tt_dow, "CS410", "11:00", "12:25", building="Block D")
            assert tt["course_code"] == "CS410"
            day_classes = get_user_timetable_for_date(conn, s01_id, service_date)
            assert any(c["course_code"] == "CS410" for c in day_classes)

            # 3. Break availability & scheduling rules retrieval
            breaks = get_break_periods(conn, service_date, target_role="STUDENT")
            rules = get_scheduling_rules(conn)
            assert len(breaks) >= 2 and len(rules) >= 4

            # 4 & 5. Menu retrieval & inventory validation
            menu = get_menu_items(conn, only_available=True)
            dosa = next(m for m in menu if m["name"] == "Dosa")
            samosa = next(m for m in menu if m["name"] == "Samosa")
            assert dosa["available_qty"] >= 2

            # 6 & 7. Pickup slot selection input + Order creation + Inventory reservation
            student_slots = get_available_slots(conn, service_date, "STUDENT")
            staff_slots = get_available_slots(conn, service_date, "STAFF")
            offline_slots = get_available_slots(conn, service_date, "OFFLINE")
            chosen_slot = student_slots[4]  # Lunch break slot
            matching_staff_slot = next(s for s in staff_slots if s["starts_at"] == chosen_slot["starts_at"])
            matching_offline_slot = next(s for s in offline_slots if s["starts_at"] == chosen_slot["starts_at"])

            # 8 & 9. Create order + reserve inventory
            ord1 = create_order(
                conn,
                user_id=s01_id,
                lane="STUDENT",
                items=[{"menu_item_id": dosa["id"], "qty": 2}],
                idempotency_key="arch-ord-1",
            )
            assert ord1["total_paise"] == dosa["price_paise"] * 2

            # Persist BITA decision evidence
            bita = save_bita_decision(
                conn,
                user_id=s01_id,
                order_id=ord1["order_id"],
                slack_min=15.0,
                base_priority=60.0,
                urgency_boost=12.0,
                reliability_adjustment=0.0,
                aging_adjustment=0.0,
                final_priority=72.0,
                feasible=True,
                selected_slot_id=chosen_slot["id"],
                reasoning="CS410 ends at 12:25; assigned 12:30 lunch slot.",
                candidate_slots=[{"slot_id": chosen_slot["id"], "remaining": chosen_slot["remaining"]}],
            )
            assert bita["feasible"] is True
            assert len(get_user_bita_decisions(conn, s01_id)) >= 1

            # 10. Shared kitchen workload reservation across STUDENT + STAFF + OFFLINE
            reserve_pickup_slot(conn, ord1["order_id"], s01_id, chosen_slot["id"], "arch-sr-1")

            ord_staff = create_order(conn, staff_id, "STAFF", [{"menu_item_id": dosa["id"], "qty": 1}], "arch-ord-staff")
            reserve_pickup_slot(conn, ord_staff["order_id"], staff_id, matching_staff_slot["id"], "arch-sr-staff")

            ord_off = create_order(conn, kitchen_id, "OFFLINE", [{"menu_item_id": dosa["id"], "qty": 1}], "arch-ord-off")
            reserve_pickup_slot(conn, ord_off["order_id"], kitchen_id, matching_offline_slot["id"], "arch-sr-off")

            wl_summary = get_kitchen_workload(conn, service_date)
            tawa_shared = next(
                w for w in wl_summary["shared_windows"]
                if w["starts_at"] == chosen_slot["starts_at"] and w["station_name"] == "TAWA"
            )
            # 2 + 1 + 1 = 4 Dosas * 35s = 140s shared across all 3 lanes!
            assert int(tawa_shared["shared_workload_sec"]) == 140

            # 11 & 12. Payment failure path -> Payment confirmation -> Token generation
            p_fail = record_payment_failure(conn, ord1["order_id"], s01_id, "arch-pay-fail")
            assert p_fail["status"] == "FAILED"
            pay = confirm_payment(conn, ord1["order_id"], s01_id, "arch-pay-ok")
            assert pay["status"] == "SUCCEEDED"
            assert verify_qr_token(conn, ord1["order_id"], pay["qr_secret"])["valid"] is True

            # 13 & 14. Kitchen station assignments, batch planning, deadline check, PREPARING -> READY
            assigns = create_station_assignments_for_order(conn, ord1["order_id"], kitchen_id)
            assert len(assigns) == 1 and assigns[0]["assigned_workload_sec"] == 70
            batch = create_preparation_batch(conn, "TAWA", chosen_slot["id"], chosen_slot["starts_at"], chosen_slot["ends_at"], kitchen_id)
            update_preparation_batch_status(conn, batch["batch_id"], "PREPARING", kitchen_id)
            update_order_status(conn, ord1["order_id"], "PREPARING", kitchen_id, "On tawa")
            assert len(get_preparation_queue(conn, service_date)) >= 1
            assert len(get_orders_approaching_deadline(conn, horizon_minutes=15, now_utc=chosen_slot["starts_at"])) >= 1
            update_order_status(conn, ord1["order_id"], "READY", kitchen_id, "Ready at counter")
            update_preparation_batch_status(conn, batch["batch_id"], "COMPLETED", kitchen_id)
            assert len(get_preparation_batches(conn, service_date=service_date, station_name="TAWA")) >= 1

            # 15. Collection & feedback
            col = collect_order(conn, ord1["order_id"], pay["qr_secret"], kitchen_id)
            assert col["status"] == "COLLECTED"
            assert get_order(conn, ord1["order_id"], s01_id)["status"] == "COLLECTED"
            fb = submit_feedback(conn, s01_id, ord1["order_id"], 5, "Fast pickup")
            assert fb["rating"] == 5

            # 16, 17, 18. Failed path: No-show -> Food rescue -> Claim -> Recovery refund
            ord_ns = create_order(conn, s07_id, "STUDENT", [{"menu_item_id": samosa["id"], "qty": 2}], "arch-ord-ns")
            reserve_pickup_slot(conn, ord_ns["order_id"], s07_id, chosen_slot["id"], "arch-sr-ns")
            confirm_payment(conn, ord_ns["order_id"], s07_id, "arch-pay-ns")
            update_order_status(conn, ord_ns["order_id"], "PREPARING", kitchen_id)
            update_order_status(conn, ord_ns["order_id"], "READY", kitchen_id)

            slot_end_dt = datetime.strptime(chosen_slot["ends_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            ready_ts = (slot_end_dt - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
            after_grace_ts = (slot_end_dt + timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (ready_ts, ord_ns["order_id"]))
            conn.execute("COMMIT;")

            ns = process_no_show(conn, ord_ns["order_id"], kitchen_id, reliability_penalty=-10, now_utc=after_grace_ts)
            assert ns["status"] == "FLAGGED"

            oi_ns_id = int(conn.execute("SELECT id FROM order_items WHERE order_id = ?", (ord_ns["order_id"],)).fetchone()["id"])
            # Withdraw flow first, then re-create and claim, then confirm duplicate active offer is blocked
            offer_wd = create_rescue_offer(conn, oi_ns_id, 3200, kitchen_id, expires_in_min=15, now_utc=after_grace_ts)
            wd = withdraw_rescue_offer(conn, offer_wd["offer_id"], kitchen_id, "Repricing item")
            assert wd["status"] == "WITHDRAWN"

            offer = create_rescue_offer(conn, oi_ns_id, 3000, kitchen_id, expires_in_min=20, now_utc=after_grace_ts)
            claim = claim_rescue_offer(conn, offer["offer_id"], s01_id, now_utc=after_grace_ts)
            assert claim["status"] == "CLAIMED"

            try:
                create_rescue_offer(conn, oi_ns_id, 2500, kitchen_id, expires_in_min=15, now_utc=after_grace_ts)
                raise AssertionError("Expected IDEMPOTENCY_CONFLICT for duplicate offer on CLAIMED item")
            except SmartCanteenDBError as exc:
                assert exc.code == "IDEMPOTENCY_CONFLICT"

            rec_ref = record_rescue_recovery_refund(conn, offer["offer_id"], admin_id, 2000, now_utc=after_grace_ts)
            assert rec_ref["amount_paise"] == 2000

            # Also test AI cancel flow on a fresh order
            ord_ai = create_order(conn, s01_id, "STUDENT", [{"menu_item_id": dosa["id"], "qty": 1}], "arch-ord-ai")
            conv = create_ai_conversation(conn, s01_id)
            append_ai_message(conn, conv["conversation_id"], s01_id, "USER", "Cancel my pending dosa order")
            pa = create_ai_pending_action(conn, s01_id, "cancel_order", {"order_id": ord_ai["order_id"]})
            ai_res = confirm_and_execute_ai_action(
                conn,
                pa["pending_action_id"],
                s01_id,
                lambda c, uid, _t, a: cancel_order(c, int(a["order_id"]), uid, "AI confirmed cancel"),
            )
            assert ai_res["result"]["status"] == "CANCELLED"

            # 19. Notifications persistence & read state
            notifs = get_user_notifications(conn, s01_id, unread_only=True)
            assert len(notifs) >= 1
            mark_notification_read(conn, notifs[0]["id"], s01_id)

            # 20. Admin analytics & reconciliations
            analytics = get_admin_analytics(conn, start_date=service_date, end_date=service_date)
            assert len(analytics["daily_orders"]) >= 1
            assert len(analytics["shared_kitchen_workload"]) >= 1
            assert analytics["simulation_comparisons"] == []  # SIMULATED stays isolated until simulator runs

            integrity = check_database_integrity(conn)
            assert integrity["ok"] is True
            assert reconcile_slot_occupancy(conn) == []
            assert reconcile_inventory(conn) == []
            assert reconcile_workload(conn) == []

    print("PASS: Complete 20-step architecture-wide integration simulation succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_architecture_integration())
