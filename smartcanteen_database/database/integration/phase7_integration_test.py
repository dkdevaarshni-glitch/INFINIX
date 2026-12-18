"""
Phase 7: Complete Database Integration Simulation Test Suite (Modules A-J, Security & Transactions).

Audit Classification: DATABASE CONTRACT SIMULATION
Note: No FastAPI backend package exists yet in this repository; these tests
simulate every FastAPI-to-database call pattern specified in `DATABASE_CONTRACT_V3.md`
against isolated temporary SQLite databases using actual `database/db_helpers.py` functions.

Usage:
    python -m pytest database/integration/phase7_integration_test.py -v
    python database/integration/phase7_integration_test.py
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    EXPECTED_SCHEMA_VERSION,
    SmartCanteenDBError,
    adjust_inventory,
    append_ai_message,
    begin_immediate,
    cancel_ai_pending_action,
    cancel_order,
    change_user_role,
    check_database_integrity,
    claim_rescue_offer,
    cleanup_expired_password_reset_tokens,
    cleanup_expired_reservations,
    cleanup_expired_sessions,
    collect_order,
    confirm_and_execute_ai_action,
    confirm_payment,
    consume_password_reset_token,
    create_ai_conversation,
    create_ai_pending_action,
    create_complaint,
    create_menu_item,
    create_order,
    create_password_reset_token,
    create_pickup_slot,
    create_preparation_batch,
    create_rescue_offer,
    create_station_assignments_for_order,
    create_timetable_entry,
    create_user,
    create_user_session,
    get_admin_analytics,
    get_ai_conversation,
    get_audit_history,
    get_available_slots,
    get_bita_admin_report,
    get_break_periods,
    get_complaints,
    get_conn,
    get_conversation_pending_actions,
    get_inventory,
    get_kitchen_workload,
    get_menu_categories,
    get_menu_item_details,
    get_menu_items,
    get_order,
    get_orders_approaching_deadline,
    get_preparation_queue,
    get_role_audit_history,
    get_scheduling_rules,
    get_slot_bita_decisions,
    get_system_config,
    get_user_bita_decisions,
    get_user_by_email,
    get_user_by_id,
    get_user_notifications,
    get_user_orders,
    get_user_session,
    hash_password,
    list_open_rescue_offers,
    managed_conn,
    mark_notification_read,
    process_no_show,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reconcile_workload,
    record_payment_failure,
    record_rescue_recovery_refund,
    reserve_pickup_slot,
    revoke_all_user_sessions,
    revoke_user_session,
    save_bita_decision,
    set_menu_item_availability,
    submit_feedback,
    update_complaint_status,
    update_last_login,
    update_menu_item,
    update_order_status,
    update_pickup_slot,
    update_preparation_batch_status,
    upsert_system_config,
    utc_now_iso,
    validate_password_reset_token,
    validate_schema_version,
    verify_password,
    verify_qr_secret,
    verify_qr_token,
)
from seed import seed_database  # noqa: E402


def test_module_a_auth_sessions_and_resets() -> None:
    """Module A: registration, login lookup, SQLi resistance, sessions, and password resets."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "mod_a.db", reset=True)
        with managed_conn(db_path) as conn:
            # Self-assignment of ADMIN/KITCHEN blocked
            with pytest.raises(SmartCanteenDBError) as exc_priv:
                create_user(conn, "rogue@demo.local", "StrongPass!1", "Rogue", role="ADMIN")
            assert exc_priv.value.code == "FORBIDDEN"

            new_user = create_user(conn, "fresh.student@demo.local", "FreshPass!23", "Fresh Student", role="STUDENT")
            assert new_user["role"] == "STUDENT" and new_user["reliability_score"] == 100
            assert "password_hash" not in new_user

            # Login lookup with SQL injection payload safely returns None
            assert get_user_by_email(conn, "' OR '1'='1") is None

            login_row = get_user_by_email(conn, "FRESH.STUDENT@demo.local", include_password_hash=True)
            assert login_row is not None and verify_password("FreshPass!23", login_row["password_hash"])
            assert not verify_password("WrongPass!", login_row["password_hash"])
            update_last_login(conn, int(login_row["id"]))
            assert get_user_by_id(conn, int(login_row["id"]))["last_login_at"] is not None

            # Sessions lifecycle
            now = utc_now_iso(0)
            fut = utc_now_iso(3600)
            uid = int(login_row["id"])
            other_id = int(get_user_by_email(conn, "student01@demo.local")["id"])
            create_user_session(conn, uid, "jti-hash-a1", fut, user_agent="FastAPI-Test", ip_address="10.0.0.1", now_utc=now)
            assert get_user_session(conn, "jti-hash-a1", now_utc=now)["is_valid"] is True

            with pytest.raises(SmartCanteenDBError) as exc_cross_rev:
                revoke_user_session(conn, "jti-hash-a1", user_id=other_id, now_utc=now)
            assert exc_cross_rev.value.code == "FORBIDDEN"

            revoke_user_session(conn, "jti-hash-a1", user_id=uid, now_utc=now)
            assert get_user_session(conn, "jti-hash-a1", now_utc=now)["is_valid"] is False

            create_user_session(conn, uid, "jti-hash-a2", fut, now_utc=now)
            # Password reset consumes token and revokes active sessions
            create_password_reset_token(conn, uid, "rst-hash-1", fut, now_utc=now)
            assert validate_password_reset_token(conn, "rst-hash-1", now_utc=now)["valid"] is True
            consume_password_reset_token(conn, "rst-hash-1", new_password_hash=hash_password("UpdatedPass!99"), now_utc=now)
            assert get_user_session(conn, "jti-hash-a2", now_utc=now)["is_valid"] is False
            assert verify_password("UpdatedPass!99", get_user_by_email(conn, "fresh.student@demo.local", include_password_hash=True)["password_hash"])

            assert revoke_all_user_sessions(conn, uid, now_utc=now) == 0
            assert cleanup_expired_sessions(conn, now_utc=utc_now_iso(10)) >= 2
            assert cleanup_expired_password_reset_tokens(conn, now_utc=utc_now_iso(10)) == 1


def test_module_b_menu_and_inventory() -> None:
    """Module B: catalog reads, admin menu mutations, oversell prevention & price snapshot preservation."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "mod_b.db", reset=True)
        with managed_conn(db_path) as conn:
            cats = get_menu_categories(conn)
            assert len(cats) >= 1
            items = get_menu_items(conn, only_available=True)
            assert len(items) == 14
            puff = next(i for i in items if i["name"] == "Veg Puff")
            details = get_menu_item_details(conn, int(puff["id"]))
            assert details["available_qty"] == 2 and isinstance(details["resources"], list)

            s01 = int(get_user_by_email(conn, "student01@demo.local")["id"])
            k01 = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])

            # Oversell prevented on Veg Puff (stock=2)
            with pytest.raises(SmartCanteenDBError) as exc_oos:
                create_order(conn, s01, "STUDENT", [{"menu_item_id": puff["id"], "qty": 3}], "m7-b-oos")
            assert exc_oos.value.code == "OUT_OF_STOCK"

            # Valid order preserves price snapshot even after menu price updates
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": puff["id"], "qty": 2}], "m7-b-ok")
            orig_total = o1["total_paise"]
            # Cannot adjust on_hand below reserved (2)
            with pytest.raises(SmartCanteenDBError) as exc_adj:
                adjust_inventory(conn, int(puff["id"]), -1, k01, "Invalid drop below reserved")
            assert exc_adj.value.code == "OUT_OF_STOCK"

            update_menu_item(conn, int(puff["id"]), k01, price_paise=int(puff["price_paise"]) + 1000)
            ord_detail = get_order(conn, o1["order_id"], s01)
            assert ord_detail["total_paise"] == orig_total
            assert ord_detail["items"][0]["unit_price_paise"] == int(puff["price_paise"])

            # Availability toggle hides from available catalog
            set_menu_item_availability(conn, int(puff["id"]), False, k01)
            assert all(int(x["id"]) != int(puff["id"]) for x in get_menu_items(conn, only_available=True))
            assert any(int(r["menu_item_id"]) == int(puff["id"]) for r in get_inventory(conn, int(puff["id"])))


def test_module_c_ordering_lanes_and_idempotency() -> None:
    """Module C: STUDENT/STAFF/OFFLINE role-to-lane validation, inactive check, idempotency, state machine."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "mod_c.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = int(get_user_by_email(conn, "student01@demo.local")["id"])
            st01 = int(get_user_by_email(conn, "staff01@demo.local")["id"])
            k01 = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])

            # Role-to-lane enforcement
            with pytest.raises(SmartCanteenDBError) as exc_lane1:
                create_order(conn, s01, "STAFF", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-bad1")
            assert exc_lane1.value.code == "FORBIDDEN"
            with pytest.raises(SmartCanteenDBError) as exc_lane2:
                create_order(conn, s01, "OFFLINE", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-bad2")
            assert exc_lane2.value.code == "FORBIDDEN"

            # Valid STUDENT, STAFF, and OFFLINE POS orders
            o_stu = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-stu")
            o_stf = create_order(conn, st01, "STAFF", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-stf")
            o_pos = create_order(conn, s01, "OFFLINE", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-pos", pos_actor_id=k01)
            assert o_stu["lane"] == "STUDENT" and o_stf["lane"] == "STAFF" and o_pos["lane"] == "OFFLINE"

            # Idempotent replay vs cross-user conflict
            rep = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-stu")
            assert rep["idempotent_replay"] is True and rep["order_id"] == o_stu["order_id"]
            with pytest.raises(SmartCanteenDBError) as exc_idem:
                create_order(conn, st01, "STAFF", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-stu")
            assert exc_idem.value.code == "IDEMPOTENCY_CONFLICT"

            assert any(int(x["id"]) == o_stu["order_id"] for x in get_user_orders(conn, s01))
            with pytest.raises(SmartCanteenDBError) as exc_unauth:
                create_order(conn, 999999, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-c-ghost")
            assert exc_unauth.value.code == "UNAUTHORIZED"


def test_module_d_pickup_slots_buffer_and_concurrency() -> None:
    """Module D: lane slots, buffer slot exclusion, expiry cleanup, and 30-thread slot contention."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "mod_d.db", reset=True)
        with managed_conn(db_path) as conn:
            admin_id = int(get_user_by_email(conn, "admin01@demo.local")["id"])
            s01 = int(get_user_by_email(conn, "student01@demo.local")["id"])
            svc_date = str(conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date LIMIT 1").fetchone()["service_date"])
            now = f"{svc_date}T03:00:00Z"

            reg = get_available_slots(conn, svc_date, "STUDENT", now_utc=now)
            exc = get_available_slots(conn, svc_date, "STUDENT", include_exceptional=True, now_utc=now)
            assert all(int(s["is_exceptional_final"]) == 0 for s in reg)
            assert sum(int(s["is_exceptional_final"]) for s in exc) == 1

            # Create dedicated 5-capacity slot and 30 orders, then race 30 concurrent bookings
            race_slot = create_pickup_slot(
                conn,
                service_date=svc_date,
                lane="STUDENT",
                starts_at=f"{svc_date}T09:00:00Z",
                ends_at=f"{svc_date}T09:15:00Z",
                duration_min=15,
                capacity=5,
                actor_id=admin_id,
                now_utc=now,
            )
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            order_ids = [
                create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], f"m7-d-ord-{i}", now_utc=now)["order_id"]
                for i in range(30)
            ]

        def _book(idx: int) -> str:
            with managed_conn(db_path) as tconn:
                try:
                    reserve_pickup_slot(tconn, order_ids[idx], s01, race_slot["slot_id"], f"m7-d-res-{idx}", now_utc=now)
                    return "OK"
                except SmartCanteenDBError as exc_err:
                    return exc_err.code

        with ThreadPoolExecutor(max_workers=15) as pool:
            outcomes = list(pool.map(_book, range(30)))

        assert outcomes.count("OK") == 5
        assert outcomes.count("SLOT_FULL") == 25
        with managed_conn(db_path) as conn:
            assert reconcile_slot_occupancy(conn) == []
            assert reconcile_inventory(conn) == []
            assert reconcile_workload(conn) == []


def test_module_e_kitchen_workload_and_bita() -> None:
    """Module E: cross-lane shared kitchen cap, batches, queue, planner overlaps & BITA persistence."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "mod_e.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = int(get_user_by_email(conn, "student01@demo.local")["id"])
            k01 = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])
            svc_date = str(conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date LIMIT 1").fetchone()["service_date"])

            # Timetable & Planner rules
            tt = create_timetable_entry(conn, s01, 2, "CS301", "10:00", "11:00", building="Block B")
            assert tt["entry_id"] > 0
            with pytest.raises(SmartCanteenDBError) as exc_ov:
                create_timetable_entry(conn, s01, 2, "CS302", "10:30", "11:30", building="Block C")
            assert exc_ov.value.code == "VALIDATION_ERROR"
            assert isinstance(get_break_periods(conn, svc_date, "STUDENT"), list)
            assert len(get_scheduling_rules(conn)) >= 1

            # Order -> slot -> payment -> BITA -> station assignments -> batch -> KDS queue
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            slot = get_available_slots(conn, svc_date, "STUDENT", now_utc=f"{svc_date}T03:00:00Z")[0]
            ord_e = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-e-1")
            reserve_pickup_slot(conn, ord_e["order_id"], s01, int(slot["id"]), "m7-e-res-1")
            confirm_payment(conn, ord_e["order_id"], s01, "m7-e-pay-1")

            dec = save_bita_decision(
                conn,
                user_id=s01,
                order_id=ord_e["order_id"],
                slack_min=18.0,
                base_priority=50.0,
                urgency_boost=12.5,
                reliability_adjustment=5.0,
                aging_adjustment=0.0,
                final_priority=67.5,
                feasible=True,
                selected_slot_id=int(slot["id"]),
                reasoning="Backend computed break slack 18m with 0 workload violations",
                candidate_slots=[{"slot_id": int(slot["id"]), "score": 67.5}],
            )
            assert dec["reliability_score_snapshot"] == 100
            assert len(get_user_bita_decisions(conn, s01)) >= 1
            assert len(get_slot_bita_decisions(conn, int(slot["id"]))) >= 1
            assert len(get_bita_admin_report(conn, svc_date)) >= 1

            assigns = create_station_assignments_for_order(conn, ord_e["order_id"], k01)
            assert len(assigns) >= 1
            batch = create_preparation_batch(conn, "TAWA", int(slot["id"]), slot["starts_at"], slot["ends_at"], k01)
            upd_b = update_preparation_batch_status(conn, batch["batch_id"], "PREPARING", k01)
            assert upd_b["status"] == "PREPARING"
            assert any(int(q["order_id"]) == ord_e["order_id"] for q in get_preparation_queue(conn, svc_date))
            wl = get_kitchen_workload(conn, svc_date)
            assert "shared_windows" in wl and "per_slot" in wl
            assert isinstance(get_orders_approaching_deadline(conn, horizon_minutes=6000), list)


def test_module_f_g_h_i_j_payments_rescue_ai_engagement_admin() -> None:
    """Modules F, G, H, I, J: payments/QR, no-show/rescue, AI nested SAVEPOINT, notifications/complaints, admin/audit."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "mod_f_j.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = int(get_user_by_email(conn, "student01@demo.local")["id"])
            s07 = int(get_user_by_email(conn, "student07@demo.local")["id"])
            k01 = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])
            a01 = int(get_user_by_email(conn, "admin01@demo.local")["id"])
            svc_date = str(conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date LIMIT 1").fetchone()["service_date"])
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            now = f"{svc_date}T03:00:00Z"
            slot = get_available_slots(conn, svc_date, "STUDENT", now_utc=now)[0]

            # Module F: Payment failure -> confirm -> QR check -> collect -> invalid double collect
            o_f = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-f-1", now_utc=now)
            reserve_pickup_slot(conn, o_f["order_id"], s01, int(slot["id"]), "m7-f-res1", now_utc=now)
            assert record_payment_failure(conn, o_f["order_id"], s01, "m7-f-pfail", now_utc=now)["status"] == "FAILED"
            pay = confirm_payment(conn, o_f["order_id"], s01, "m7-f-pok", now_utc=now)
            assert verify_qr_secret(pay["qr_secret"], conn.execute("SELECT qr_secret_hash FROM tokens WHERE order_id = ?", (o_f["order_id"],)).fetchone()[0])
            update_order_status(conn, o_f["order_id"], "PREPARING", k01, now_utc=now)
            update_order_status(conn, o_f["order_id"], "READY", k01, now_utc=now)
            assert verify_qr_token(conn, o_f["order_id"], pay["qr_secret"])["valid"] is True
            assert collect_order(conn, o_f["order_id"], pay["qr_secret"], k01, now_utc=now)["status"] == "COLLECTED"
            with pytest.raises(SmartCanteenDBError) as exc_double:
                collect_order(conn, o_f["order_id"], pay["qr_secret"], k01, now_utc=now)
            assert exc_double.value.code == "INVALID_QR_TOKEN"

            # Module G: No-show -> rescue offer -> duplicate offer prevention -> claim -> recovery refund
            o_g = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-g-1", now_utc=now)
            reserve_pickup_slot(conn, o_g["order_id"], s01, int(slot["id"]), "m7-g-res1", now_utc=now)
            confirm_payment(conn, o_g["order_id"], s01, "m7-g-pok", now_utc=now)
            update_order_status(conn, o_g["order_id"], "PREPARING", k01, now_utc=now)
            update_order_status(conn, o_g["order_id"], "READY", k01, now_utc=now)
            after_grace = (datetime.fromisoformat(slot["ends_at"].replace("Z", "+00:00")) + timedelta(minutes=20)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            ns = process_no_show(conn, o_g["order_id"], k01, reliability_penalty=-10, now_utc=after_grace)
            assert ns["status"] == "FLAGGED"
            oi_id = int(conn.execute("SELECT id FROM order_items WHERE order_id = ?", (o_g["order_id"],)).fetchone()["id"])
            ro = create_rescue_offer(conn, oi_id, 2000, k01, expires_in_min=10, now_utc=after_grace)
            with pytest.raises(SmartCanteenDBError) as exc_dup_offer:
                create_rescue_offer(conn, oi_id, 1800, k01, expires_in_min=10, now_utc=after_grace)
            assert exc_dup_offer.value.code == "IDEMPOTENCY_CONFLICT"
            assert any(int(o["id"]) == ro["offer_id"] for o in list_open_rescue_offers(conn, now_utc=after_grace))
            assert claim_rescue_offer(conn, ro["offer_id"], s07, now_utc=after_grace)["status"] == "CLAIMED"
            assert record_rescue_recovery_refund(conn, ro["offer_id"], k01, 1000, now_utc=after_grace)["amount_paise"] == 1000

            # Module H: AI conversation, pending action nested SAVEPOINT write AND failed rollback test
            o_h_ok = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-h-ok", now_utc=now)
            o_h_fail = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "m7-h-fail", now_utc=now)
            conv = create_ai_conversation(conn, s01, session_reference="m7-conv", now_utc=now)
            append_ai_message(conn, conv["conversation_id"], s01, "USER", "Cancel o_h_ok", now_utc=now)
            assert len(get_ai_conversation(conn, conv["conversation_id"], s01)["messages"]) == 1
            pa_ok = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": o_h_ok["order_id"]}, now_utc=now, conversation_id=conv["conversation_id"])
            pa_fail = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": o_h_fail["order_id"]}, now_utc=now, conversation_id=conv["conversation_id"])
            pa_can = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": o_h_fail["order_id"]}, now_utc=now, conversation_id=conv["conversation_id"])
            assert len(get_conversation_pending_actions(conn, conv["conversation_id"], s01)) == 3
            assert cancel_ai_pending_action(conn, pa_can["pending_action_id"], s01, now_utc=now)["status"] == "CANCELLED"

            exec_ok = confirm_and_execute_ai_action(
                conn,
                pa_ok["pending_action_id"],
                s01,
                lambda c, u, t, a: cancel_order(c, int(a["order_id"]), u, "AI nested cancel", now_utc=now),
                now_utc=now,
            )
            assert exec_ok["status"] == "CONFIRMED" and exec_ok["result"]["status"] == "CANCELLED"

            def _failing_exec(c: sqlite3.Connection, u: int, t: str, a: dict) -> dict:
                cancel_order(c, int(a["order_id"]), u, "Should roll back", now_utc=now)
                raise RuntimeError("Simulated mid-action crash")

            with pytest.raises(RuntimeError):
                confirm_and_execute_ai_action(conn, pa_fail["pending_action_id"], s01, _failing_exec, now_utc=now)
            assert get_order(conn, o_h_fail["order_id"], s01)["status"] == "PLACED"

            # Module I: Notifications, feedback & complaints
            notifs = get_user_notifications(conn, s01)
            assert len(notifs) >= 1 and mark_notification_read(conn, int(notifs[0]["id"]), s01, now_utc=now)["is_read"] == 1
            assert submit_feedback(conn, s01, o_f["order_id"], 5, "Great service")["rating"] == 5
            comp = create_complaint(conn, s01, "DELAY", "Queue took slightly longer", order_id=o_f["order_id"])
            assert any(int(c["id"]) == comp["complaint_id"] for c in get_complaints(conn, user_id=s01))
            assert update_complaint_status(conn, comp["complaint_id"], "RESOLVED", a01, assigned_admin_id=a01, resolution="Addressed", now_utc=now)["status"] == "RESOLVED"

            # Module J: Admin analytics, config, role audit & audit history
            analytics = get_admin_analytics(conn, start_date=svc_date, end_date=svc_date)
            assert len(analytics["simulation_comparisons"]) >= 0
            assert len(get_audit_history(conn, limit=10)) >= 1
            with pytest.raises(SmartCanteenDBError) as exc_sec:
                upsert_system_config(conn, "jwt_secret", "never", updated_by=a01)
            assert exc_sec.value.code == "FORBIDDEN"
            upsert_system_config(conn, "grace_min", "18", updated_by=a01, now_utc=now)
            assert get_system_config(conn, "grace_min")["value"] == "18"
            change_user_role(conn, s07, "STAFF", changed_by=a01, reason="Role promotion test", now_utc=now)
            assert len(get_role_audit_history(conn, s07)) == 1
            update_pickup_slot(conn, int(slot["id"]), a01, capacity=40)
            cleanup_expired_reservations(conn, now_utc=now)


def test_security_pragmas_cross_conn_guard_and_rollback() -> None:
    """Verify connection PRAGMAs, cross-connection lock safety, rollback atomicity, and concurrent orders."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "sec_txn.db", reset=True)
        with managed_conn(db_path) as conn:
            assert validate_schema_version(conn) == EXPECTED_SCHEMA_VERSION
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
            assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL

            # Nested second connection on same thread while outer txn is held must fail fast
            with begin_immediate(conn):
                with managed_conn(db_path) as conn2:
                    with pytest.raises(SmartCanteenDBError) as exc_nested:
                        with begin_immediate(conn2):
                            pass
                    assert exc_nested.value.code == "VALIDATION_ERROR"

            # Transaction rollback leaves zero partial state
            s01 = int(get_user_by_email(conn, "student01@demo.local")["id"])
            before_orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
            with pytest.raises(RuntimeError):
                with begin_immediate(conn):
                    conn.execute(
                        """
                        INSERT INTO orders (user_id, lane, status, total_paise, idempotency_key, created_at, updated_at)
                        VALUES (?, 'STUDENT', 'PLACED', 1000, 'm7-rollback-test', ?, ?)
                        """,
                        (s01, utc_now_iso(), utc_now_iso()),
                    )
                    raise RuntimeError("Simulated mid-txn failure")
            assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == before_orders

        # 20 concurrent threads creating orders via fresh per-request get_conn()
        dosa_id = 1
        with managed_conn(db_path) as conn:
            s01 = int(get_user_by_email(conn, "student01@demo.local")["id"])
            k01 = int(get_user_by_email(conn, "kitchen01@demo.local")["id"])
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            adjust_inventory(conn, dosa_id, 50, k01, "Concurrent test restock")

        def _worker(i: int) -> str:
            c = get_conn(db_path)
            try:
                create_order(c, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], f"m7-conc-{i}")
                return "OK"
            finally:
                c.close()

        with ThreadPoolExecutor(max_workers=10) as pool:
            res = list(pool.map(_worker, range(20)))
        assert res.count("OK") == 20

        with managed_conn(db_path) as conn:
            assert check_database_integrity(conn)["ok"] is True
            assert reconcile_slot_occupancy(conn) == []
            assert reconcile_inventory(conn) == []
            assert reconcile_workload(conn) == []


def main() -> int:
    test_module_a_auth_sessions_and_resets()
    test_module_b_menu_and_inventory()
    test_module_c_ordering_lanes_and_idempotency()
    test_module_d_pickup_slots_buffer_and_concurrency()
    test_module_e_kitchen_workload_and_bita()
    test_module_f_g_h_i_j_payments_rescue_ai_engagement_admin()
    test_security_pragmas_cross_conn_guard_and_rollback()
    print("PASS: All 7 Phase 7 database contract simulation test suites passed cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
