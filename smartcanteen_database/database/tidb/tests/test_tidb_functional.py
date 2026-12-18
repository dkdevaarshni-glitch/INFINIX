"""End-to-end functional integration tests for SmartCanteen on real TiDB Cloud."""

from __future__ import annotations

import secrets
import pytest

from database.tidb.db_helpers_tidb import (
    SmartCanteenDBError,
    adjust_inventory,
    adjust_user_reliability,
    append_ai_message,
    cancel_ai_pending_action,
    cancel_order,
    change_user_role,
    check_reliability_policy,
    claim_rescue_offer,
    clear_cart,
    collect_order,
    confirm_and_execute_ai_action,
    confirm_payment,
    consume_password_reset_token,
    create_ai_conversation,
    create_ai_pending_action,
    create_calendar_exception,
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
    deactivate_timetable_entry,
    get_admin_analytics,
    get_ai_conversation,
    get_audit_history,
    get_available_slots,
    get_bita_admin_report,
    get_break_periods,
    get_complaints,
    get_conversation_pending_actions,
    get_effective_calendar,
    get_inventory,
    get_kitchen_workload,
    get_menu_categories,
    get_menu_item_details,
    get_menu_items,
    get_offline_operations,
    get_or_create_cart,
    get_order,
    get_orders_approaching_deadline,
    get_preparation_batches,
    get_preparation_queue,
    get_reliability_events,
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
    get_user_timetable_for_date,
    hash_password,
    hash_qr_secret,
    list_open_rescue_offers,
    list_user_ai_conversations,
    mark_notification_read,
    mark_order_wasted,
    process_no_show,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reconcile_workload,
    record_offline_operation,
    record_payment_failure,
    record_rescue_recovery_refund,
    remove_cart_item,
    reserve_pickup_slot,
    revoke_all_user_sessions,
    revoke_user_session,
    save_bita_decision,
    set_menu_item_availability,
    set_pickup_slot_status,
    submit_feedback,
    update_complaint_status,
    update_last_login,
    update_menu_item,
    update_order_status,
    update_pickup_slot,
    update_preparation_batch_status,
    update_timetable_entry,
    upsert_cart_item,
    upsert_system_config,
    utc_now_iso,
    validate_password_reset_token,
    verify_password,
    verify_qr_token,
    withdraw_rescue_offer,
)
from database.tidb.tests.conftest import get_seed_ids


def test_auth_sessions_resets_and_roles(tidb_conn) -> None:
    ids = get_seed_ids(tidb_conn)
    admin_id = ids["users"]["admin01@demo.local"]

    # Case-insensitive email lookup (utf8mb4_general_ci) & password check
    s01 = get_user_by_email(tidb_conn, "STUDENT01@DEMO.LOCAL", include_password_hash=True)
    assert s01 is not None
    assert verify_password("demo123", s01["password_hash"]) is True
    assert "password_hash" not in (get_user_by_id(tidb_conn, s01["id"]) or {})

    # Self-register privileged blocked
    with pytest.raises(SmartCanteenDBError) as exc:
        create_user(tidb_conn, "hacker@demo.local", "pass1234", "H", role="ADMIN", allow_privileged=False)
    assert exc.value.code == "FORBIDDEN"

    new_u = create_user(tidb_conn, f"user_{secrets.token_hex(4)}@demo.local", "secure123", "Test Student", role="STUDENT")
    update_last_login(tidb_conn, new_u["id"])

    # Session lifecycle
    jti_hash = hash_qr_secret(secrets.token_urlsafe(16))
    sess = create_user_session(tidb_conn, new_u["id"], jti_hash, utc_now_iso(3600), user_agent="pytest", ip_address="127.0.0.1")
    fetched_sess = get_user_session(tidb_conn, jti_hash)
    assert fetched_sess is not None and fetched_sess["is_valid"] is True
    revoke_user_session(tidb_conn, jti_hash, user_id=new_u["id"])
    assert get_user_session(tidb_conn, jti_hash)["is_valid"] is False

    # Password reset revokes active sessions
    jti2 = hash_qr_secret(secrets.token_urlsafe(16))
    create_user_session(tidb_conn, new_u["id"], jti2, utc_now_iso(3600))
    reset_hash = hash_qr_secret(secrets.token_urlsafe(16))
    create_password_reset_token(tidb_conn, new_u["id"], reset_hash, utc_now_iso(600))
    assert validate_password_reset_token(tidb_conn, reset_hash)["valid"] is True
    consume_password_reset_token(tidb_conn, reset_hash, new_password_hash=hash_password("newpass123"))
    assert get_user_session(tidb_conn, jti2)["is_valid"] is False
    with pytest.raises(SmartCanteenDBError) as used_exc:
        validate_password_reset_token(tidb_conn, reset_hash)
    assert used_exc.value.code == "INVALID_ORDER_STATUS"

    # Role change + audit
    rc = change_user_role(tidb_conn, new_u["id"], "STAFF", changed_by=admin_id, reason="Promoted")
    assert rc["old_role"] == "STUDENT" and rc["new_role"] == "STAFF"
    audits = get_role_audit_history(tidb_conn, user_id=new_u["id"])
    assert len(audits) == 1 and audits[0]["new_role"] == "STAFF"
    assert sess["session_id"] > 0


def test_menu_inventory_and_full_order_lifecycle(fresh_tidb_db, tidb_conn) -> None:
    ids = get_seed_ids(tidb_conn)
    s01 = ids["users"]["student01@demo.local"]
    kitchen = ids["users"]["kitchen01@demo.local"]
    admin = ids["users"]["admin01@demo.local"]
    dosa = ids["items"]["Dosa"]["id"]
    slot = ids["student_slot"]

    assert len(get_menu_categories(tidb_conn)) >= 4
    assert len(get_menu_items(tidb_conn)) >= 14
    details = get_menu_item_details(tidb_conn, dosa)
    assert details["resources"]
    assert len(get_inventory(tidb_conn, dosa)) == 1

    # Admin creates a new item and updates it
    created_item = create_menu_item(
        tidb_conn,
        ids["category_id"],
        f"TestUttapam_{secrets.token_hex(3)}",
        5500,
        90,
        20,
        admin,
        initial_on_hand=10,
        station_requirements=[{"station_name": "TAWA", "workload_sec_per_unit": 20, "counter_workload_sec_per_order": 15}],
    )
    updated_item = update_menu_item(tidb_conn, created_item["id"], admin, price_paise=6000)
    assert updated_item["price_paise"] == 6000
    assert set_menu_item_availability(tidb_conn, created_item["id"], False, admin)["is_available"] == 0
    assert set_menu_item_availability(tidb_conn, created_item["id"], True, admin)["is_available"] == 1

    # Create order -> Slot Hold -> Failed Payment -> Confirmed Payment -> Kitchen Prep -> Ready -> Collect
    order = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": dosa, "qty": 2}], idempotency_key=f"ord-{secrets.token_hex(6)}")
    assert order["total_paise"] == ids["items"]["Dosa"]["price_paise"] * 2
    assert create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": dosa, "qty": 2}], idempotency_key=get_order(tidb_conn, order["order_id"])["idempotency_key"])["idempotent_replay"] is True

    avail_slots = get_available_slots(tidb_conn, slot["service_date"], "STUDENT")
    assert any(s["id"] == slot["id"] for s in avail_slots)

    res = reserve_pickup_slot(tidb_conn, order["order_id"], s01, slot["id"], idempotency_key=f"res-{secrets.token_hex(6)}")
    assert res["status"] == "HELD"

    # Cannot drop inventory below reserved
    with pytest.raises(SmartCanteenDBError) as inv_exc:
        adjust_inventory(tidb_conn, dosa, -999, kitchen, "Over-reduce")
    assert inv_exc.value.code == "OUT_OF_STOCK"

    fail_pay = record_payment_failure(tidb_conn, order["order_id"], s01, idempotency_key=f"fail-{secrets.token_hex(6)}")
    assert fail_pay["status"] == "FAILED"

    pay = confirm_payment(tidb_conn, order["order_id"], s01, idempotency_key=f"pay-{secrets.token_hex(6)}", callback_ref=f"cb-{secrets.token_hex(6)}")
    assert pay["status"] == "SUCCEEDED"
    assert pay["qr_secret"]

    assert verify_qr_token(tidb_conn, order["order_id"], pay["qr_secret"])["valid"] is True
    assigns = create_station_assignments_for_order(tidb_conn, order["order_id"], kitchen)
    assert len(assigns) >= 1

    batch = create_preparation_batch(tidb_conn, "TAWA", slot["id"], slot["starts_at"], slot["ends_at"], kitchen)
    assert update_preparation_batch_status(tidb_conn, batch["batch_id"], "PREPARING", kitchen)["status"] == "PREPARING"
    assert len(get_preparation_batches(tidb_conn, slot["service_date"], "TAWA")) >= 1
    assert len(get_preparation_queue(tidb_conn, slot["service_date"])) >= 1
    assert len(get_orders_approaching_deadline(tidb_conn, horizon_minutes=24 * 60, now_utc=slot["starts_at"])) >= 1

    update_order_status(tidb_conn, order["order_id"], "PREPARING", kitchen)
    update_order_status(tidb_conn, order["order_id"], "READY", kitchen)

    collected = collect_order(tidb_conn, order["order_id"], pay["qr_secret"], kitchen)
    assert collected["status"] == "COLLECTED"

    # Re-collecting same QR fails
    with pytest.raises(SmartCanteenDBError) as qr_exc:
        collect_order(tidb_conn, order["order_id"], pay["qr_secret"], kitchen)
    assert qr_exc.value.code == "INVALID_QR_TOKEN"

    # Feedback & complaints
    fb = submit_feedback(tidb_conn, s01, order["order_id"], 5, "Fast pickup!")
    assert fb["rating"] == 5
    comp = create_complaint(tidb_conn, s01, "DELAY", "Slight queue", order_id=order["order_id"])
    update_complaint_status(tidb_conn, comp["complaint_id"], "RESOLVED", admin, assigned_admin_id=admin, resolution="Addressed")
    assert len(get_complaints(tidb_conn, user_id=s01, status="RESOLVED")) == 1

    # Reconciliations & analytics
    assert reconcile_slot_occupancy(tidb_conn) == []
    assert reconcile_inventory(tidb_conn) == []
    assert reconcile_workload(tidb_conn) == []
    assert get_user_orders(tidb_conn, s01)
    assert get_kitchen_workload(tidb_conn, slot["service_date"])["shared_windows"]
    analytics = get_admin_analytics(tidb_conn)
    assert len(analytics) == 8


def test_noshow_food_rescue_and_refund_cap(fresh_tidb_db, tidb_conn) -> None:
    ids = get_seed_ids(tidb_conn)
    s01 = ids["users"]["student01@demo.local"]
    staff01 = ids["users"]["staff01@demo.local"]
    kitchen = ids["users"]["kitchen01@demo.local"]
    admin = ids["users"]["admin01@demo.local"]
    idli = ids["items"]["Idli"]["id"]
    created_slot = create_pickup_slot(
        tidb_conn,
        f"2028-01-{10 + secrets.randbelow(18):02d}",
        "STUDENT",
        "2028-01-10T05:00:00Z",
        "2028-01-10T05:05:00Z",
        5,
        10,
        admin,
    )
    slot = {
        "id": created_slot["slot_id"],
        "service_date": created_slot["service_date"],
        "ends_at": created_slot["ends_at"],
    }

    order = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": idli, "qty": 1}], idempotency_key=f"ns-ord-{secrets.token_hex(6)}")
    reserve_pickup_slot(tidb_conn, order["order_id"], s01, slot["id"], idempotency_key=f"ns-res-{secrets.token_hex(6)}")
    confirm_payment(tidb_conn, order["order_id"], s01, idempotency_key=f"ns-pay-{secrets.token_hex(6)}")
    update_order_status(tidb_conn, order["order_id"], "PREPARING", kitchen)
    ready_ts = utc_now_iso()
    update_order_status(tidb_conn, order["order_id"], "READY", kitchen, now_utc=ready_ts)

    # Too early for no-show
    with pytest.raises(SmartCanteenDBError) as early_exc:
        process_no_show(tidb_conn, order["order_id"], kitchen, now_utc=slot["ends_at"])
    assert early_exc.value.code == "VALIDATION_ERROR"

    # Past grace_min (10 min -> 660s)
    from datetime import datetime, timedelta, timezone
    ends_dt = datetime.strptime(slot["ends_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    past_grace = (ends_dt + timedelta(minutes=11)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ns = process_no_show(tidb_conn, order["order_id"], kitchen, now_utc=past_grace)
    assert ns["status"] == "FLAGGED"

    oi_id = get_order(tidb_conn, order["order_id"])["items"][0]["id"]
    offer = create_rescue_offer(tidb_conn, oi_id, 1500, kitchen, expires_in_min=10, now_utc=ready_ts)
    assert offer["status"] == "OPEN"
    assert any(o["id"] == offer["offer_id"] for o in list_open_rescue_offers(tidb_conn, now_utc=ready_ts))

    # Partial unique column uq_rescue_offer_active_item blocks second active offer
    with pytest.raises(SmartCanteenDBError) as dup_offer:
        create_rescue_offer(tidb_conn, oi_id, 1400, kitchen, now_utc=ready_ts)
    assert dup_offer.value.code == "IDEMPOTENCY_CONFLICT"

    claim = claim_rescue_offer(tidb_conn, offer["offer_id"], staff01, now_utc=ready_ts)
    assert claim["status"] == "CLAIMED"

    # Refund cap guard (Idli price = 3500 paise)
    with pytest.raises(SmartCanteenDBError) as cap_exc:
        record_rescue_recovery_refund(tidb_conn, offer["offer_id"], kitchen, 999999)
    assert cap_exc.value.code == "VALIDATION_ERROR"
    assert "REFUND_EXCEEDS_PAYMENT" in cap_exc.value.message

    ref = record_rescue_recovery_refund(tidb_conn, offer["offer_id"], kitchen, 1500)
    assert ref["amount_paise"] == 1500

    # Withdraw & mark wasted on another order
    order2 = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": idli, "qty": 1}], idempotency_key=f"w-ord-{secrets.token_hex(6)}")
    reserve_pickup_slot(tidb_conn, order2["order_id"], s01, slot["id"], idempotency_key=f"w-res-{secrets.token_hex(6)}")
    confirm_payment(tidb_conn, order2["order_id"], s01, idempotency_key=f"w-pay-{secrets.token_hex(6)}")
    update_order_status(tidb_conn, order2["order_id"], "PREPARING", kitchen)
    update_order_status(tidb_conn, order2["order_id"], "READY", kitchen)
    oi2_id = get_order(tidb_conn, order2["order_id"])["items"][0]["id"]
    offer2 = create_rescue_offer(tidb_conn, oi2_id, 1500, kitchen, expires_in_min=10)
    assert withdraw_rescue_offer(tidb_conn, offer2["offer_id"], kitchen)["status"] == "WITHDRAWN"
    assert mark_order_wasted(tidb_conn, order2["order_id"], kitchen)["status"] == "WASTED"


def test_bita_timetable_ai_and_v8_mvp_modules(tidb_conn) -> None:
    ids = get_seed_ids(tidb_conn)
    s01 = create_user(tidb_conn, f"bita_stu_{secrets.token_hex(4)}@demo.local", "pass1234", "BITA Student")["id"]
    s07 = ids["users"]["student07@demo.local"]
    admin = ids["users"]["admin01@demo.local"]
    dosa = ids["items"]["Dosa"]["id"]
    slot = ids["student_slot"]

    # BITA decision logs
    ord_b = create_order(tidb_conn, s01, "STUDENT", [{"menu_item_id": dosa, "qty": 1}], idempotency_key=f"bita-{secrets.token_hex(6)}")
    dec = save_bita_decision(tidb_conn, s01, ord_b["order_id"], 10.0, 50.0, 20.0, 0.0, 1.0, 71.0, True, slot["id"], "Fits break")
    assert dec["reliability_score_snapshot"] == 100
    assert get_user_bita_decisions(tidb_conn, s01)
    assert get_slot_bita_decisions(tidb_conn, slot["id"])
    assert get_bita_admin_report(tidb_conn, slot["service_date"])
    assert get_break_periods(tidb_conn, slot["service_date"], "STUDENT")
    assert get_scheduling_rules(tidb_conn)

    # Timetable overlap guard (replaces SQLite triggers)
    tt = create_timetable_entry(tidb_conn, s01, 6, "TEST101", "14:00", "15:00", "Block Z")
    with pytest.raises(SmartCanteenDBError) as ov_exc:
        create_timetable_entry(tidb_conn, s01, 6, "TEST102", "14:30", "15:30", "Block Z")
    assert ov_exc.value.code == "VALIDATION_ERROR"
    update_timetable_entry(tidb_conn, tt["entry_id"], s01, ends_at_local="15:15")
    assert get_user_timetable_for_date(tidb_conn, s01, "2026-12-20")  # Sunday -> weekday 6
    assert deactivate_timetable_entry(tidb_conn, tt["entry_id"], s01)["is_active"] == 0

    # AI Conversations & Nested Pending Action Execution
    conv = create_ai_conversation(tidb_conn, s01)
    append_ai_message(tidb_conn, conv["conversation_id"], s01, "USER", "Cancel my order")
    assert len(get_ai_conversation(tidb_conn, conv["conversation_id"], s01)["messages"]) == 1
    assert list_user_ai_conversations(tidb_conn, s01)

    pa = create_ai_pending_action(tidb_conn, s01, "cancel_order", {"order_id": ord_b["order_id"]}, conversation_id=conv["conversation_id"])
    assert len(get_conversation_pending_actions(tidb_conn, conv["conversation_id"], s01)) == 1

    res_ai = confirm_and_execute_ai_action(
        tidb_conn,
        pa["pending_action_id"],
        s01,
        lambda c, uid, tool, args: cancel_order(c, args["order_id"], uid, reason="AI confirmed cancel"),
    )
    assert res_ai["status"] == "CONFIRMED"
    assert res_ai["result"]["status"] == "CANCELLED"
    with pytest.raises(SmartCanteenDBError) as replay_ai:
        confirm_and_execute_ai_action(tidb_conn, pa["pending_action_id"], s01, lambda c, u, t, a: {})
    assert replay_ai.value.code == "IDEMPOTENCY_CONFLICT"

    pa2 = create_ai_pending_action(tidb_conn, s01, "cancel_order", {"order_id": ord_b["order_id"]})
    assert cancel_ai_pending_action(tidb_conn, pa2["pending_action_id"], s01)["status"] == "CANCELLED"

    # Config validation & secret blocking
    with pytest.raises(SmartCanteenDBError) as sec_exc:
        upsert_system_config(tidb_conn, "gemini_api_key", "nope", admin)
    assert sec_exc.value.code == "FORBIDDEN"
    with pytest.raises(SmartCanteenDBError) as cfg_exc:
        upsert_system_config(tidb_conn, "slot_minutes", "abc", admin)
    assert cfg_exc.value.code == "VALIDATION_ERROR"
    assert get_system_config(tidb_conn, "grace_min")["value"] == "10"
    assert get_audit_history(tidb_conn)

    # Notifications
    notifs = get_user_notifications(tidb_conn, s01)
    if notifs:
        assert mark_notification_read(tidb_conn, notifs[0]["id"], s01)["is_read"] == 1

    # V8 MVP: Reliability Policy, Carts, Calendar Exceptions, Offline Ops
    pol = check_reliability_policy(tidb_conn, s07, requested_qty=3, action="ORDER", enforce=False)
    assert pol["restricted"] is True
    with pytest.raises(SmartCanteenDBError) as pol_exc:
        check_reliability_policy(tidb_conn, s07, requested_qty=3, action="ORDER", enforce=True)
    assert pol_exc.value.code == "RELIABILITY_RESTRICTION"
    adj = adjust_user_reliability(tidb_conn, s07, 5, "Good behavior credit", admin)
    assert adj["new_score"] == 50
    assert get_reliability_events(tidb_conn, s07)

    c0 = get_or_create_cart(tidb_conn, s01)
    c1 = upsert_cart_item(tidb_conn, s01, dosa, 2)
    assert c1["cart_id"] == c0["cart_id"] and c1["total_paise"] == ids["items"]["Dosa"]["price_paise"] * 2
    assert remove_cart_item(tidb_conn, s01, dosa)["items"] == []
    assert clear_cart(tidb_conn, s01, mark_status="CHECKED_OUT")["status"] == "CHECKED_OUT"

    create_calendar_exception(tidb_conn, "HOLIDAY", "Closed Day", "2027-02-01", "2027-02-01", admin, priority=300, closed=True)
    eff = get_effective_calendar(tidb_conn, "2027-02-01")
    assert eff["closed"] is True and eff["source"] == "EXCEPTION:HOLIDAY"

    op_id = f"op-{secrets.token_hex(6)}"
    op1 = record_offline_operation(tidb_conn, op_id, "pos-1", 1, "COLLECT", {"order_id": 1}, "2026-12-18T12:00:00")
    assert op1["status"] == "LOCAL"
    op_dup = record_offline_operation(tidb_conn, op_id, "pos-1", 1, "COLLECT", {"order_id": 1}, "2026-12-18T12:00:00")
    assert op_dup["status"] == "DUPLICATE" and op_dup["idempotent_replay"] is True
    assert get_offline_operations(tidb_conn, device_id="pos-1")

    # Slot admin updates
    new_slot = create_pickup_slot(tidb_conn, "2027-03-01", "STUDENT", "2027-03-01T05:00:00Z", "2027-03-01T05:05:00Z", 5, 10, admin)
    assert update_pickup_slot(tidb_conn, new_slot["slot_id"], admin, capacity=12)["capacity"] == 12
    assert set_pickup_slot_status(tidb_conn, new_slot["slot_id"], "CLOSED", admin)["status"] == "CLOSED"
