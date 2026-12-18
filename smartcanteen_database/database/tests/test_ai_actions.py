"""Gemini AI conversation ownership, action cancellation, expiry, and replay prevention tests."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    begin_immediate,
    cancel_ai_pending_action,
    cancel_order,
    cleanup_expired_reservations,
    confirm_and_execute_ai_action,
    confirm_payment,
    create_ai_pending_action,
    create_order,
    get_ai_conversation,
    managed_conn,
    reserve_pickup_slot,
    utc_now_iso,
)
from seed import seed_database  # noqa: E402


def test_ai_pending_actions_ownership_cancellation_expiry_and_replay() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "ai.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            now = utc_now_iso(0)

            with begin_immediate(conn):
                conv_id = int(
                    conn.execute(
                        "INSERT INTO ai_conversations (user_id, session_reference, created_at, updated_at) VALUES (?, 'sess-01', ?, ?)",
                        (s01, now, now),
                    ).lastrowid
                )
                conn.execute(
                    "INSERT INTO ai_messages (conversation_id, sender_type, message, created_at) VALUES (?, 'USER', 'Cancel my order', ?)",
                    (conv_id, now),
                )

            # Ownership check on conversations
            assert len(get_ai_conversation(conn, conv_id, s01)["messages"]) == 1
            with pytest.raises(SmartCanteenDBError) as exc_conv:
                get_ai_conversation(conn, conv_id, s07)
            assert exc_conv.value.code == "FORBIDDEN"

            pa_valid = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": 99}, ttl_sec=300, now_utc=now)["pending_action_id"]
            pa_cancel = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": 100}, ttl_sec=300, now_utc=now)["pending_action_id"]
            pa_expired = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": 101}, ttl_sec=-60, now_utc=now)["pending_action_id"]

            # Unauthorized user cannot execute another user's pending action
            def dummy_exec(_c, _uid, _tool, args):
                return {"executed": args}

            with pytest.raises(SmartCanteenDBError) as exc_forb:
                confirm_and_execute_ai_action(conn, pa_valid, s07, dummy_exec, now_utc=now)
            assert exc_forb.value.code == "FORBIDDEN"

            # Cancelled action cannot be executed
            cancel_ai_pending_action(conn, pa_cancel, s01, now_utc=now)
            with pytest.raises(SmartCanteenDBError) as exc_can:
                confirm_and_execute_ai_action(conn, pa_cancel, s01, dummy_exec, now_utc=now)
            assert exc_can.value.code == "INVALID_ORDER_STATUS"

            # Expired action cannot be executed
            with pytest.raises(SmartCanteenDBError) as exc_exp:
                confirm_and_execute_ai_action(conn, pa_expired, s01, dummy_exec, now_utc=now)
            assert exc_exp.value.code == "RESERVATION_EXPIRED"

            # Valid action executes once
            res = confirm_and_execute_ai_action(conn, pa_valid, s01, dummy_exec, now_utc=now)
            assert res["status"] == "CONFIRMED"

            # Replay rejected at helper level and DB unique index level
            with pytest.raises(SmartCanteenDBError) as exc_rep:
                confirm_and_execute_ai_action(conn, pa_valid, s01, dummy_exec, now_utc=now)
            assert exc_rep.value.code == "IDEMPOTENCY_CONFLICT"

            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at)
                    VALUES (?, 'cancel_order', 'SUCCESS', '{"ok":true}', ?)
                    """,
                    (pa_valid, now),
                )

            cleanup_expired_reservations(conn, now_utc=now)


def test_ai_action_nested_write_no_deadlock_and_rollback() -> None:
    """P0 regression test: nested db_helpers write inside confirm_and_execute_ai_action must not deadlock and must roll back cleanly on failure."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "ai_nested.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = int(conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"])
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            slot_id = int(
                conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at DESC LIMIT 1").fetchone()["id"]
            )

            ord_res = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "ai-nest-ord-1")
            reserve_pickup_slot(conn, ord_res["order_id"], s01, slot_id, "ai-nest-sr-1")
            confirm_payment(conn, ord_res["order_id"], s01, "ai-nest-pay-1")
            pa_ok = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": ord_res["order_id"]})["pending_action_id"]
            pa_fail = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": 999999})["pending_action_id"]
            pa_indep = create_ai_pending_action(conn, s01, "cancel_order", {"order_id": ord_res["order_id"]})["pending_action_id"]

        result_holder: dict[str, object] = {}

        def run_with_timeout() -> None:
            try:
                with managed_conn(db_path) as tconn:
                    # 1. Successful nested cancel_order inside confirm_and_execute_ai_action
                    res = confirm_and_execute_ai_action(
                        tconn,
                        pa_ok,
                        s01,
                        lambda c, uid, _t, a: cancel_order(c, int(a["order_id"]), uid, "AI nested cancel"),
                    )
                    result_holder["ok_res"] = res

                    # 2. Failed nested write (partial SQL write before raising) must roll back everything
                    def failing_partial_exec(c, uid, _t, a):
                        c.execute("INSERT INTO notifications (user_id, notification_type, title, message) VALUES (?, 'SYSTEM', 'ShouldRollback', 'Partial')", (uid,))
                        return cancel_order(c, int(a["order_id"]), uid, "Should fail")

                    try:
                        confirm_and_execute_ai_action(tconn, pa_fail, s01, failing_partial_exec)
                        result_holder["fail_err"] = None
                    except SmartCanteenDBError as exc:
                        result_holder["fail_err"] = exc.code

                    # 3. Attempting to open a second independent write connection inside executor_fn fails fast without blocking
                    def bad_second_conn_exec(_c, uid, _t, _a):
                        with managed_conn(db_path, timeout_ms=500) as second_conn:
                            return create_order(second_conn, uid, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "ai-bad-conn")

                    try:
                        confirm_and_execute_ai_action(tconn, pa_indep, s01, bad_second_conn_exec)
                        result_holder["indep_err"] = None
                    except SmartCanteenDBError as exc:
                        result_holder["indep_err"] = exc.code
            except Exception as exc:
                result_holder["unexpected"] = repr(exc)

        worker = threading.Thread(target=run_with_timeout, daemon=True)
        worker.start()
        worker.join(timeout=5.0)
        assert not worker.is_alive(), "Deadlock detected in confirm_and_execute_ai_action!"
        assert "unexpected" not in result_holder, f"Unexpected error: {result_holder.get('unexpected')}"
        assert result_holder["ok_res"]["status"] == "CONFIRMED"
        assert result_holder["ok_res"]["result"]["status"] == "CANCELLED"
        assert result_holder["fail_err"] == "ORDER_NOT_FOUND"
        assert result_holder["indep_err"] == "VALIDATION_ERROR"

        with managed_conn(db_path) as vconn:
            assert vconn.execute("SELECT status FROM orders WHERE id = ?", (ord_res["order_id"],)).fetchone()["status"] == "CANCELLED"
            assert vconn.execute("SELECT COUNT(*) FROM refunds WHERE order_id = ?", (ord_res["order_id"],)).fetchone()[0] == 1
            assert vconn.execute("SELECT COUNT(*) FROM ai_action_logs WHERE pending_action_id = ? AND result_status = 'SUCCESS'", (pa_ok,)).fetchone()[0] == 1
            assert vconn.execute("SELECT status FROM ai_pending_actions WHERE id = ?", (pa_fail,)).fetchone()["status"] == "PENDING"
            assert vconn.execute("SELECT COUNT(*) FROM notifications WHERE title = 'ShouldRollback'").fetchone()[0] == 0
