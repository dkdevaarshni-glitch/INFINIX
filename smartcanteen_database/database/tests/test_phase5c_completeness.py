"""Phase 5C regression tests: buffer slots, secondary helpers, AI conversation FK, analytics date alignment, and migration v6->v7."""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    EXPECTED_SCHEMA_VERSION,
    SmartCanteenDBError,
    begin_immediate,
    cancel_ai_pending_action,
    change_user_role,
    check_database_integrity,
    cleanup_expired_password_reset_tokens,
    cleanup_expired_sessions,
    confirm_and_execute_ai_action,
    confirm_payment,
    consume_password_reset_token,
    create_ai_conversation,
    create_ai_pending_action,
    create_menu_item,
    create_order,
    create_password_reset_token,
    create_pickup_slot,
    create_user_session,
    get_admin_analytics,
    get_available_slots,
    get_complaints,
    get_conversation_pending_actions,
    get_menu_item_details,
    get_role_audit_history,
    get_schema_version,
    get_system_config,
    get_user_by_id,
    get_user_session,
    hash_password,
    init_db,
    managed_conn,
    reserve_pickup_slot,
    revoke_all_user_sessions,
    revoke_user_session,
    set_menu_item_availability,
    set_pickup_slot_status,
    update_complaint_status,
    update_menu_item,
    update_pickup_slot,
    upsert_system_config,
    utc_now_iso,
    validate_password_reset_token,
    verify_password,
)
from seed import seed_database  # noqa: E402


def _create_isolated_db(tmp_dir: str) -> Path:
    return seed_database(Path(tmp_dir) / "phase5c.db", reset=True)


def test_migration_v6_to_v7_preserves_data_and_fresh_init() -> None:
    """Verify both fresh v7 init and in-place v6->v7 migration on the real pre-5C backup."""
    pre_5c_backup = DB_DIR / "backup" / "smartcanteen_pre_phase5c.db"
    if pre_5c_backup.exists():

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Upgrade a copy of the v6 backup to v7
            migrated_db = Path(tmp) / "upgraded_v7.db"
            shutil.copy2(pre_5c_backup, migrated_db)

            with managed_conn(migrated_db) as conn_before:
                assert get_schema_version(conn_before) == 6
                users_before = conn_before.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                orders_before = conn_before.execute("SELECT COUNT(*) FROM orders").fetchone()[0]

            init_db(db_path=migrated_db, reset=False)

            with managed_conn(migrated_db) as conn_after:
                assert get_schema_version(conn_after) == EXPECTED_SCHEMA_VERSION
                assert EXPECTED_SCHEMA_VERSION == 8
                assert conn_after.execute("SELECT COUNT(*) FROM users").fetchone()[0] == users_before
                assert conn_after.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == orders_before
                cols = {r[1] for r in conn_after.execute("PRAGMA table_info(ai_pending_actions)").fetchall()}
                assert "conversation_id" in cols
                rev_cols = {r[1] for r in conn_after.execute("PRAGMA table_info(v_revenue_summaries)").fetchall()}
                assert "service_date" in rev_cols
                cfg = get_system_config(conn_after, "campus_utc_offset_min")
                assert cfg["value"] == "330"
                integrity = check_database_integrity(conn_after)
                assert integrity["ok"] is True

        # 2. Fresh v7 initialization from migrations
        fresh_db = Path(tmp) / "fresh_v7.db"
        init_db(db_path=fresh_db, reset=True)
        with managed_conn(fresh_db) as conn_fresh:
            assert get_schema_version(conn_fresh) == 8
            versions = [r[0] for r in conn_fresh.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
            assert versions == [1, 2, 3, 4, 5, 6, 7, 8]
            assert check_database_integrity(conn_fresh)["ok"] is True


def test_buffer_slot_filtering_and_capacity_enforcement() -> None:
    """Fix A: default excludes exceptional slots, explicit flag includes only open/non-full/unexpired ones."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _create_isolated_db(tmp)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            admin_id = conn.execute("SELECT id FROM users WHERE role = 'ADMIN'").fetchone()["id"]
            today_row = conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date LIMIT 1").fetchone()
            svc_date = today_row["service_date"]
            # Anchor at 03:00Z (08:30 IST) so tests pass at any hour of the day
            now = f"{svc_date}T03:00:00Z"

            default_slots = get_available_slots(conn, svc_date, "STUDENT", now_utc=now)
            assert len(default_slots) >= 1
            assert all(int(s["is_exceptional_final"]) == 0 for s in default_slots)

            exc_slots = get_available_slots(conn, svc_date, "STUDENT", include_exceptional=True, now_utc=now)
            exceptional_only = [s for s in exc_slots if int(s["is_exceptional_final"]) == 1]
            assert len(exceptional_only) == 1
            exc_slot = exceptional_only[0]
            assert exc_slot["remaining"] == exc_slot["capacity"]

            # Create an expired exceptional slot on the same date -> must never be returned
            expired_slot = create_pickup_slot(
                conn,
                service_date=svc_date,
                lane="STUDENT",
                starts_at=f"{svc_date}T01:00:00Z",
                ends_at=f"{svc_date}T02:00:00Z",
                duration_min=15,
                capacity=5,
                actor_id=admin_id,
                is_exceptional_final=True,
            )
            exc_after = get_available_slots(conn, svc_date, "STUDENT", include_exceptional=True, now_utc=now)
            assert all(s["id"] != expired_slot["slot_id"] for s in exc_after)

            # Book the exceptional slot until full (capacity = 2 in seed)
            item_id = conn.execute("SELECT id FROM menu_items WHERE is_available = 1 LIMIT 1").fetchone()["id"]
            for idx in range(int(exc_slot["capacity"])):
                ord_res = create_order(
                    conn,
                    user_id=s01,
                    lane="STUDENT",
                    items=[{"menu_item_id": item_id, "qty": 1}],
                    idempotency_key=f"exc-book-{idx}",
                )
                reserve_pickup_slot(
                    conn,
                    order_id=ord_res["order_id"],
                    user_id=s01,
                    slot_id=exc_slot["id"],
                    idempotency_key=f"exc-res-{idx}",
                )

            # Now full exceptional slot must be excluded even with include_exceptional=True
            exc_after_full = get_available_slots(conn, svc_date, "STUDENT", include_exceptional=True, now_utc=now)
            assert all(s["id"] != exc_slot["id"] for s in exc_after_full)

            # Overflow booking rejected with SLOT_FULL
            overflow_ord = create_order(
                conn,
                user_id=s01,
                lane="STUDENT",
                items=[{"menu_item_id": item_id, "qty": 1}],
                idempotency_key="exc-book-overflow",
            )
            with pytest.raises(SmartCanteenDBError) as exc_info:
                reserve_pickup_slot(
                    conn,
                    order_id=overflow_ord["order_id"],
                    user_id=s01,
                    slot_id=exc_slot["id"],
                    idempotency_key="exc-res-overflow",
                )
            assert exc_info.value.code == "SLOT_FULL"


def test_secondary_helpers_sessions_resets_role_audit_and_config() -> None:
    """Fix B (A-D): user_sessions, password_reset_tokens, role_audit_history, system_config."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _create_isolated_db(tmp)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            admin_id = conn.execute("SELECT id FROM users WHERE role = 'ADMIN'").fetchone()["id"]
            now = utc_now_iso(0)
            future = utc_now_iso(3600)

            # A. Sessions
            sess1 = create_user_session(conn, s01, "hash-jti-1", future, user_agent="pytest", ip_address="127.0.0.1", now_utc=now)
            sess2 = create_user_session(conn, s01, "hash-jti-2", future, now_utc=now)
            assert sess1["session_id"] > 0
            fetched = get_user_session(conn, "hash-jti-1", now_utc=now)
            assert fetched is not None and fetched["is_valid"] is True

            with pytest.raises(SmartCanteenDBError) as exc_cross:
                revoke_user_session(conn, "hash-jti-1", user_id=s07, now_utc=now)
            assert exc_cross.value.code == "FORBIDDEN"

            revoke_user_session(conn, "hash-jti-1", user_id=s01, now_utc=now)
            assert get_user_session(conn, "hash-jti-1", now_utc=now)["is_valid"] is False
            assert get_user_session(conn, "hash-jti-2", now_utc=now)["is_valid"] is True

            assert revoke_all_user_sessions(conn, s01, now_utc=now) == 1
            assert get_user_session(conn, "hash-jti-2", now_utc=now)["is_valid"] is False
            assert cleanup_expired_sessions(conn, now_utc=utc_now_iso(10)) == 2

            # B. Password reset tokens (consume revokes active sessions and prevents reuse)
            create_user_session(conn, s01, "hash-jti-active", future, now_utc=now)
            prt = create_password_reset_token(conn, s01, "reset-hash-1", future, now_utc=now)
            assert prt["reset_id"] > 0
            assert validate_password_reset_token(conn, "reset-hash-1", now_utc=now)["valid"] is True

            new_hash = hash_password("NewStrongPass!99")
            consumed = consume_password_reset_token(conn, "reset-hash-1", new_password_hash=new_hash, now_utc=now)
            assert consumed["user_id"] == s01
            assert verify_password("NewStrongPass!99", conn.execute("SELECT password_hash FROM users WHERE id = ?", (s01,)).fetchone()["password_hash"])
            assert get_user_session(conn, "hash-jti-active", now_utc=now)["is_valid"] is False

            with pytest.raises(SmartCanteenDBError) as exc_reuse:
                consume_password_reset_token(conn, "reset-hash-1", now_utc=now)
            assert exc_reuse.value.code == "INVALID_ORDER_STATUS"

            create_password_reset_token(conn, s01, "reset-hash-exp", utc_now_iso(60), now_utc=now)
            with pytest.raises(SmartCanteenDBError) as exc_exp:
                validate_password_reset_token(conn, "reset-hash-exp", now_utc=utc_now_iso(120))
            assert exc_exp.value.code == "RESERVATION_EXPIRED"
            assert cleanup_expired_password_reset_tokens(conn, now_utc=utc_now_iso(120)) == 2

            # C. Role audit history + immutability triggers
            with pytest.raises(SmartCanteenDBError) as exc_role_perm:
                change_user_role(conn, s07, "STAFF", changed_by=s01, reason="Not allowed")
            assert exc_role_perm.value.code == "FORBIDDEN"

            rc = change_user_role(conn, s07, "STAFF", changed_by=admin_id, reason="Campus staff transfer", now_utc=now)
            assert rc["old_role"] == "STUDENT" and rc["new_role"] == "STAFF"
            assert get_user_by_id(conn, s07)["role"] == "STAFF"
            history = get_role_audit_history(conn, user_id=s07)
            assert len(history) == 1 and history[0]["new_role"] == "STAFF"

            with pytest.raises(sqlite3.DatabaseError):
                with begin_immediate(conn):
                    conn.execute("UPDATE role_audit_history SET new_role = 'ADMIN' WHERE id = ?", (rc["audit_id"],))
            with pytest.raises(sqlite3.DatabaseError):
                with begin_immediate(conn):
                    conn.execute("DELETE FROM role_audit_history WHERE id = ?", (rc["audit_id"],))

            # D. System config (reject secrets, validate values, non-admin blocked)
            all_cfg = get_system_config(conn)
            assert all_cfg["campus_utc_offset_min"] == "330"
            with pytest.raises(SmartCanteenDBError) as exc_sec:
                upsert_system_config(conn, "gemini_api_key", "AIza-nope", updated_by=admin_id)
            assert exc_sec.value.code == "FORBIDDEN"

            with pytest.raises(SmartCanteenDBError) as exc_nonadmin:
                upsert_system_config(conn, "grace_min", "20", updated_by=s01)
            assert exc_nonadmin.value.code == "FORBIDDEN"

            updated_cfg = upsert_system_config(conn, "grace_min", "20", updated_by=admin_id, now_utc=now)
            assert updated_cfg["value"] == "20"
            assert get_system_config(conn, "grace_min")["value"] == "20"


def test_secondary_helpers_complaints_menu_and_slots() -> None:
    """Fix B (E-G): complaints admin, menu admin (preserving price snapshots), and slot admin."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _create_isolated_db(tmp)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            admin_id = conn.execute("SELECT id FROM users WHERE role = 'ADMIN'").fetchone()["id"]
            kitchen_id = conn.execute("SELECT id FROM users WHERE role = 'KITCHEN'").fetchone()["id"]
            cat_id = conn.execute("SELECT id FROM menu_categories LIMIT 1").fetchone()["id"]
            now = utc_now_iso(0)

            # E. Complaints administration
            with begin_immediate(conn):
                cid = int(
                    conn.execute(
                        """
                        INSERT INTO complaints (user_id, order_id, category, description, status, created_at, updated_at)
                        VALUES (?, NULL, 'FOOD_QUALITY', 'Cold tea served', 'OPEN', ?, ?)
                        """,
                        (s01, now, now),
                    ).lastrowid
                )
            open_list = get_complaints(conn, user_id=s01, status="OPEN")
            assert any(c["id"] == cid for c in open_list)

            res1 = update_complaint_status(conn, cid, "IN_REVIEW", admin_actor_id=admin_id, assigned_admin_id=admin_id, now_utc=now)
            assert res1["status"] == "IN_REVIEW" and res1["assigned_admin_id"] == admin_id

            res2 = update_complaint_status(conn, cid, "RESOLVED", admin_actor_id=admin_id, resolution="Replaced free of charge", now_utc=now)
            assert res2["status"] == "RESOLVED"

            with pytest.raises(SmartCanteenDBError) as exc_bad_tr:
                update_complaint_status(conn, cid, "OPEN", admin_actor_id=admin_id, now_utc=now)
            assert exc_bad_tr.value.code == "INVALID_ORDER_STATUS"

            # F. Menu admin + order_items historical price snapshot preservation
            new_item = create_menu_item(
                conn,
                category_id=cat_id,
                name="Paneer Frankie",
                price_paise=9500,
                prep_elapsed_sec=180,
                max_hold_minutes=20,
                actor_id=kitchen_id,
                initial_on_hand=25,
                station_requirements=[{"station_name": "TAWA", "workload_sec_per_unit": 90, "counter_workload_sec_per_order": 20}],
                now_utc=now,
            )
            mid = new_item["id"]
            assert new_item["on_hand"] == 25

            ord_res = create_order(conn, s01, "STUDENT", [{"menu_item_id": mid, "qty": 2}], idempotency_key="menu-snap-1")
            assert ord_res["total_paise"] == 19000

            updated_item = update_menu_item(conn, mid, actor_id=admin_id, price_paise=12000, now_utc=now)
            assert updated_item["price_paise"] == 12000
            snap = conn.execute("SELECT unit_price_paise FROM order_items WHERE order_id = ?", (ord_res["order_id"],)).fetchone()
            assert int(snap["unit_price_paise"]) == 9500  # unchanged snapshot

            set_menu_item_availability(conn, mid, is_available=False, actor_id=kitchen_id, now_utc=now)
            assert int(get_menu_item_details(conn, mid)["is_available"]) == 0

            # G. Pickup-slot admin
            today_row = conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date LIMIT 1").fetchone()
            svc_date = today_row["service_date"]
            slot = create_pickup_slot(
                conn,
                service_date=svc_date,
                lane="STUDENT",
                starts_at=utc_now_iso(18000),
                ends_at=utc_now_iso(18900),
                duration_min=15,
                capacity=3,
                actor_id=admin_id,
                now_utc=now,
            )
            sid = slot["slot_id"]
            item_avail = conn.execute("SELECT id FROM menu_items WHERE is_available = 1 LIMIT 1").fetchone()["id"]
            for k in range(2):
                o = create_order(conn, s01, "STUDENT", [{"menu_item_id": item_avail, "qty": 1}], idempotency_key=f"slot-adm-{k}")
                reserve_pickup_slot(conn, o["order_id"], s01, sid, idempotency_key=f"slot-adm-res-{k}")

            with pytest.raises(SmartCanteenDBError) as exc_cap:
                update_pickup_slot(conn, sid, actor_id=admin_id, capacity=1)
            assert exc_cap.value.code == "VALIDATION_ERROR"

            set_pickup_slot_status(conn, sid, "CLOSED", actor_id=admin_id)
            avail_after_close = get_available_slots(conn, svc_date, "STUDENT", now_utc=now)
            assert all(s["id"] != sid for s in avail_after_close)


def test_ai_pending_actions_linked_to_conversations() -> None:
    """Fix C: valid conversation link, cross-user/missing rejection, ON DELETE RESTRICT, legacy null compat."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _create_isolated_db(tmp)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            now = utc_now_iso(0)

            conv = create_ai_conversation(conn, s01, session_reference="phase5c-chat-1", now_utc=now)
            conv_id = conv["conversation_id"]

            # Missing conversation rejected
            with pytest.raises(SmartCanteenDBError) as exc_missing:
                create_ai_pending_action(conn, s01, "create_note", {"note": "hi"}, conversation_id=999999, now_utc=now)
            assert exc_missing.value.code == "VALIDATION_ERROR"

            # Another user's conversation rejected
            with pytest.raises(SmartCanteenDBError) as exc_owner:
                create_ai_pending_action(conn, s07, "create_note", {"note": "hi"}, conversation_id=conv_id, now_utc=now)
            assert exc_owner.value.code == "FORBIDDEN"

            # Valid conversation-linked pending action
            pa1 = create_ai_pending_action(conn, s01, "noop_tool", {"msg": "ok"}, ttl_sec=300, now_utc=now, conversation_id=conv_id)
            assert pa1["conversation_id"] == conv_id

            pa_list = get_conversation_pending_actions(conn, conv_id, s01)
            assert len(pa_list) == 1 and pa_list[0]["id"] == pa1["pending_action_id"]

            with pytest.raises(SmartCanteenDBError) as exc_read_other:
                get_conversation_pending_actions(conn, conv_id, s07)
            assert exc_read_other.value.code == "FORBIDDEN"

            # Deleting conversation with linked action blocked by ON DELETE RESTRICT
            with pytest.raises(sqlite3.IntegrityError):
                with begin_immediate(conn):
                    conn.execute("DELETE FROM ai_conversations WHERE id = ?", (conv_id,))

            # Confirm, cancel, expire, and legacy conversation_id=None all work properly
            res_exec = confirm_and_execute_ai_action(
                conn,
                pending_action_id=pa1["pending_action_id"],
                user_id=s01,
                executor_fn=lambda c, uid, tool, args: {"ok": True},
                now_utc=now,
            )
            assert res_exec["status"] == "CONFIRMED"

            pa_legacy = create_ai_pending_action(conn, s01, "noop_tool", {"legacy": True}, ttl_sec=300, now_utc=now)
            assert pa_legacy["conversation_id"] is None
            cancel_ai_pending_action(conn, pa_legacy["pending_action_id"], s01, now_utc=now)


def test_analytics_utc_local_date_boundary_alignment() -> None:
    """Fix D: 19:30:00Z UTC (= 01:00:00+05:30 IST next local day) aligns v_daily_orders & v_revenue_summaries."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _create_isolated_db(tmp)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            admin_id = conn.execute("SELECT id FROM users WHERE role = 'ADMIN'").fetchone()["id"]
            item = conn.execute("SELECT id, price_paise FROM menu_items WHERE is_available = 1 LIMIT 1").fetchone()
            item_id = int(item["id"])
            item_price = int(item["price_paise"])

            # Construct a future UTC boundary timestamp: D T19:30:00Z -> D+1 01:00:00 IST (campus offset +330 min)
            base_day = (datetime.now(timezone.utc) + timedelta(days=5)).date()
            utc_day_str = base_day.isoformat()
            local_day_str = (base_day + timedelta(days=1)).isoformat()
            boundary_utc = f"{utc_day_str}T19:30:00Z"
            slot_end_utc = f"{utc_day_str}T21:00:00Z"

            slot = create_pickup_slot(
                conn,
                service_date=local_day_str,
                lane="STUDENT",
                starts_at=boundary_utc,
                ends_at=slot_end_utc,
                duration_min=15,
                capacity=10,
                actor_id=admin_id,
                now_utc=boundary_utc,
            )

            # 1. Slotted order paid at UTC boundary (19:30Z on D -> local day D+1)
            ord_slotted = create_order(
                conn, s01, "STUDENT", [{"menu_item_id": item_id, "qty": 1}], idempotency_key="bnd-slotted", now_utc=boundary_utc
            )
            reserve_pickup_slot(conn, ord_slotted["order_id"], s01, slot["slot_id"], idempotency_key="bnd-res-1", now_utc=boundary_utc)
            confirm_payment(conn, ord_slotted["order_id"], s01, "bnd-pay-1", now_utc=boundary_utc)

            # 2. Unslotted order created & paid at same UTC boundary (19:30Z on D -> local day D+1)
            ord_unslotted = create_order(
                conn, s01, "STUDENT", [{"menu_item_id": item_id, "qty": 1}], idempotency_key="bnd-unslotted", now_utc=boundary_utc
            )
            with begin_immediate(conn):
                cur_pay2 = conn.execute(
                    """
                    INSERT INTO payments (order_id, amount_paise, provider, status, idempotency_key, callback_ref, created_at, updated_at)
                    VALUES (?, ?, 'MOCK', 'SUCCEEDED', 'bnd-pay-2', 'MOCK-UNSLOT-2', ?, ?)
                    """,
                    (ord_unslotted["order_id"], item_price, boundary_utc, boundary_utc),
                )
                pay2_id = int(cur_pay2.lastrowid)

            # 3. Failed payment on unslotted order must NOT inflate confirmed revenue
            with begin_immediate(conn):
                conn.execute(
                    """
                    INSERT INTO payments (order_id, amount_paise, provider, status, idempotency_key, callback_ref, created_at, updated_at)
                    VALUES (?, ?, 'MOCK', 'FAILED', 'bnd-pay-fail', 'FAIL-REF', ?, ?)
                    """,
                    (ord_unslotted["order_id"], item_price, boundary_utc, boundary_utc),
                )

            # 4. Partial refund of 500 paise on pay2 (subtracted cleanly on local_day_str)
            with begin_immediate(conn):
                conn.execute(
                    """
                    INSERT INTO refunds (payment_id, order_id, amount_paise, reason, status, idempotency_key, created_at, processed_at)
                    VALUES (?, ?, 500, 'Boundary partial refund test', 'PROCESSED', 'bnd-ref-1', ?, ?)
                    """,
                    (pay2_id, ord_unslotted["order_id"], boundary_utc, boundary_utc),
                )

            daily_local = conn.execute(
                "SELECT * FROM v_daily_orders WHERE service_date = ?", (local_day_str,)
            ).fetchall()
            assert sum(r["total_orders"] for r in daily_local) == 2

            rev_local = conn.execute(
                "SELECT * FROM v_revenue_summaries WHERE service_date = ?", (local_day_str,)
            ).fetchone()
            assert rev_local is not None
            assert int(rev_local["successful_payments"]) == 2
            assert int(rev_local["gross_paise"]) == item_price * 2
            assert int(rev_local["refunded_paise"]) == 500
            assert int(rev_local["net_paise"]) == (item_price * 2) - 500

            # UTC date D must have 0 orders and 0 revenue for these boundary records
            assert conn.execute("SELECT COUNT(*) FROM v_daily_orders WHERE service_date = ?", (utc_day_str,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM v_revenue_summaries WHERE service_date = ?", (utc_day_str,)).fetchone()[0] == 0

            # Admin analytics helper filters cleanly by service_date
            analytics = get_admin_analytics(conn, start_date=local_day_str, end_date=local_day_str)
            assert analytics["revenue_summaries"][0]["net_paise"] == (item_price * 2) - 500
            assert sum(r["total_orders"] for r in analytics["daily_orders"]) == 2
