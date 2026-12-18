"""Phase 4 comprehensive module tests: BITA, Campus Planner, Kitchen Scheduling, Rescue Recovery, AI Chat, Analytics, and Migration v4->v5."""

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

from architecture_integration_test import run_architecture_integration  # noqa: E402
from db_helpers import (  # noqa: E402
    EXPECTED_SCHEMA_VERSION,
    SmartCanteenDBError,
    append_ai_message,
    begin_immediate,
    claim_rescue_offer,
    confirm_payment,
    create_ai_conversation,
    create_order,
    create_preparation_batch,
    create_rescue_offer,
    create_station_assignments_for_order,
    create_timetable_entry,
    deactivate_timetable_entry,
    get_admin_analytics,
    get_bita_admin_report,
    get_break_periods,
    get_orders_approaching_deadline,
    get_preparation_batches,
    get_scheduling_rules,
    get_schema_version,
    get_slot_bita_decisions,
    get_user_bita_decisions,
    get_user_timetable_for_date,
    init_db,
    list_user_ai_conversations,
    managed_conn,
    process_no_show,
    record_rescue_recovery_refund,
    reserve_pickup_slot,
    save_bita_decision,
    update_order_status,
    update_preparation_batch_status,
    update_timetable_entry,
    utc_now_iso,
    withdraw_rescue_offer,
)
from seed import seed_database  # noqa: E402


def test_bita_decisions_and_campus_planner_overlap_rules() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "p4_bita_planner.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            dosa_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"]
            slot_id = conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 LIMIT 1").fetchone()["id"]

            # BITA decision persistence & queries
            ord_res = create_order(conn, s07, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "bita-ord-1")
            dec = save_bita_decision(
                conn,
                user_id=s07,
                order_id=ord_res["order_id"],
                slack_min=8.5,
                base_priority=50.0,
                urgency_boost=22.0,
                reliability_adjustment=-10.0,
                aging_adjustment=2.5,
                final_priority=64.5,
                feasible=True,
                selected_slot_id=slot_id,
                reasoning="Low reliability (-10) offset by 8.5m slack urgency.",
                candidate_slots=[{"slot_id": slot_id, "score": 64.5}],
            )
            assert dec["reliability_score_snapshot"] == 45
            assert len(get_user_bita_decisions(conn, s07)) == 1
            assert len(get_slot_bita_decisions(conn, slot_id)) >= 1
            assert len(get_bita_admin_report(conn)) >= 1

            # Campus planner: non-overlapping creation, overlap rejection, update, soft deactivation
            e1 = create_timetable_entry(conn, s01, 2, "MA201", "08:00", "09:00", "Block A")
            with pytest.raises(SmartCanteenDBError) as exc_ov:
                create_timetable_entry(conn, s01, 2, "MA202", "08:30", "09:30", "Block B")
            assert exc_ov.value.code == "VALIDATION_ERROR"

            # Different user can use the same time slot
            e2 = create_timetable_entry(conn, s07, 2, "MA202", "08:30", "09:30", "Block B")
            assert e2["is_active"] == 1

            # Cannot update another user's timetable
            with pytest.raises(SmartCanteenDBError) as exc_forb:
                update_timetable_entry(conn, e2["entry_id"], s01, building="Hack")
            assert exc_forb.value.code == "FORBIDDEN"

            # Soft deactivate e1 frees the 08:00-09:00 slot so a new non-clashing entry can use it
            deact = deactivate_timetable_entry(conn, e1["entry_id"], s01, hard_delete=False)
            assert deact["is_active"] == 0
            e1_new = create_timetable_entry(conn, s01, 2, "CS499", "08:00", "09:00", "Block C")
            assert e1_new["course_code"] == "CS499"

            # Date-based retrieval for a Wednesday (2026-12-23 is Wednesday -> weekday 2)
            classes = get_user_timetable_for_date(conn, s01, "2026-12-23")
            assert [c["course_code"] for c in classes] == ["CS499"]
            assert len(get_break_periods(conn, conn.execute("SELECT MIN(service_date) FROM break_periods").fetchone()[0], "STUDENT")) >= 2
            assert len(get_scheduling_rules(conn)) >= 4


def test_kitchen_scheduling_rescue_recovery_ai_and_analytics_accuracy() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "p4_full.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            admin = conn.execute("SELECT id FROM users WHERE email = 'admin01@demo.local'").fetchone()["id"]
            dosa = conn.execute("SELECT id, price_paise FROM menu_items WHERE name = 'Dosa'").fetchone()
            slot = conn.execute("SELECT id, service_date, starts_at, ends_at FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at DESC LIMIT 1").fetchone()

            # Kitchen assignments & preparation batches
            o = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa["id"], "qty": 2}], "p4-kit-1")
            reserve_pickup_slot(conn, o["order_id"], s01, slot["id"], "p4-kit-sr1")
            confirm_payment(conn, o["order_id"], s01, "p4-kit-pay1")

            a1 = create_station_assignments_for_order(conn, o["order_id"], kitchen)
            a2 = create_station_assignments_for_order(conn, o["order_id"], kitchen)  # idempotent!
            assert len(a1) == 1 and a2 == []

            b = create_preparation_batch(conn, "TAWA", slot["id"], slot["starts_at"], slot["ends_at"], kitchen)
            update_preparation_batch_status(conn, b["batch_id"], "READY", kitchen)
            assert any(x["status"] == "READY" for x in get_preparation_batches(conn, slot["service_date"], "TAWA"))
            assert any(x["order_id"] == o["order_id"] for x in get_orders_approaching_deadline(conn, 10, slot["starts_at"]))

            # AI conversation & ownership
            conv = create_ai_conversation(conn, s01)
            append_ai_message(conn, conv["conversation_id"], s01, "USER", "Hi Gemini")
            assert len(list_user_ai_conversations(conn, s01)) >= 1
            with pytest.raises(SmartCanteenDBError) as exc_ai_forb:
                append_ai_message(conn, conv["conversation_id"], s07, "USER", "Hijack")
            assert exc_ai_forb.value.code == "FORBIDDEN"

            # Rescue withdrawal + recovery refund cap
            update_order_status(conn, o["order_id"], "PREPARING", kitchen)
            update_order_status(conn, o["order_id"], "READY", kitchen)
            from datetime import datetime, timedelta, timezone
            after_grace = (
                datetime.strptime(slot["ends_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                + timedelta(minutes=15)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("UPDATE orders SET updated_at = ? WHERE id = ?", (slot["ends_at"], o["order_id"]))
            conn.execute("COMMIT;")
            process_no_show(conn, o["order_id"], kitchen, now_utc=after_grace)

            oi_id = int(conn.execute("SELECT id FROM order_items WHERE order_id = ?", (o["order_id"],)).fetchone()["id"])
            off_wd = create_rescue_offer(conn, oi_id, 4000, kitchen, expires_in_min=8, now_utc=after_grace)
            assert withdraw_rescue_offer(conn, off_wd["offer_id"], kitchen)["status"] == "WITHDRAWN"

            off_rec = create_rescue_offer(conn, oi_id, 4000, kitchen, expires_in_min=8, now_utc=after_grace)
            claim_rescue_offer(conn, off_rec["offer_id"], s07, now_utc=after_grace)
            ref = record_rescue_recovery_refund(conn, off_rec["offer_id"], admin, 3000, now_utc=after_grace)
            assert ref["amount_paise"] == 3000

            # Analytics checks: integer paise net revenue matches gross - refunded, and empty future date range returns empty lists
            analytics = get_admin_analytics(conn)
            for row in analytics["revenue_summaries"]:
                assert row["net_paise"] == row["gross_paise"] - row["refunded_paise"]
            empty = get_admin_analytics(conn, start_date="2099-01-01", end_date="2099-01-02")
            assert empty["daily_orders"] == []


def test_architecture_end_to_end_simulation_and_migration_parity() -> None:
    assert run_architecture_integration() == 0

    # Verify fresh DB from schema.sql vs incremental migrations (001..005) have identical columns on modified tables
    with tempfile.TemporaryDirectory() as tmp:
        db_mig = init_db(Path(tmp) / "migs.db", reset=True)
        db_schema = Path(tmp) / "schema.db"
        with managed_conn(db_schema) as sc:
            sc.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
            schema_bita_cols = [r["name"] for r in sc.execute("PRAGMA table_info(bita_decision_logs)").fetchall()]
            schema_tt_cols = [r["name"] for r in sc.execute("PRAGMA table_info(timetable_entries)").fetchall()]

        with managed_conn(db_mig) as mc:
            assert get_schema_version(mc) == EXPECTED_SCHEMA_VERSION
            mig_bita_cols = [r["name"] for r in mc.execute("PRAGMA table_info(bita_decision_logs)").fetchall()]
            mig_tt_cols = [r["name"] for r in mc.execute("PRAGMA table_info(timetable_entries)").fetchall()]
            mig_idx = {r[0] for r in mc.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            assert "uq_rescue_offer_active_item" in mig_idx

        assert set(schema_bita_cols) == set(mig_bita_cols)
        assert set(schema_tt_cols) == set(mig_tt_cols)
