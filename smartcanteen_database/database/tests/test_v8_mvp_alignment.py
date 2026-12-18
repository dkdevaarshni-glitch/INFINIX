"""Schema v8 MVP alignment tests: v7->v8 upgrade, carts, calendar_exceptions, reliability_events, offline_operations, unique guards & fair simulator."""
from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (
    EXPECTED_SCHEMA_VERSION,
    SmartCanteenDBError,
    adjust_user_reliability,
    check_database_integrity,
    check_reliability_policy,
    clear_cart,
    collect_order,
    confirm_payment,
    create_calendar_exception,
    create_order,
    create_timetable_entry,
    get_effective_calendar,
    get_or_create_cart,
    get_reliability_events,
    get_schema_version,
    init_db,
    managed_conn,
    record_offline_operation,
    record_payment_failure,
    remove_cart_item,
    reserve_pickup_slot,
    update_order_status,
    upsert_cart_item,
)
from seed import seed_database
from simulator import run_simulation


def test_v7_to_v8_inplace_migration_preserves_data() -> None:
    """Build a genuine v7 DB from migrations 001..007, then upgrade in-place to v8."""
    with tempfile.TemporaryDirectory() as tmp:
        mig_v7 = Path(tmp) / "migs_v7"
        mig_v7.mkdir()
        for src in sorted((DB_DIR / "migrations").glob("00[1-7]_*.sql")):
            shutil.copy2(src, mig_v7 / src.name)

        db_path = Path(tmp) / "upgrade_v7_to_v8.db"
        init_db(db_path=db_path, migrations_dir=mig_v7, reset=True)
        with managed_conn(db_path) as conn:
            assert get_schema_version(conn) == 7
            conn.execute(
                "INSERT INTO users (email, password_hash, name, role, is_active) "
                "VALUES ('mig@test.local', '$2b$12$abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH', 'Mig User', 'STUDENT', 1)"
            )
            users_before = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

        init_db(db_path=db_path, reset=False)
        with managed_conn(db_path) as conn:
            assert get_schema_version(conn) == EXPECTED_SCHEMA_VERSION == 8
            assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == users_before
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            for t in ("carts", "cart_items", "calendar_exceptions", "reliability_events", "offline_operations"):
                assert t in tables
            tt_cols = {r[1] for r in conn.execute("PRAGMA table_info(timetable_entries)").fetchall()}
            assert {"block_type", "walk_minutes"}.issubset(tt_cols)
            osh_cols = {r[1] for r in conn.execute("PRAGMA table_info(order_status_history)").fetchall()}
            assert "source" in osh_cols
            assert check_database_integrity(conn)["ok"] is True


def test_v8_mvp_tables_helpers_and_guards() -> None:
    assert EXPECTED_SCHEMA_VERSION == 8
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "v8.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = int(conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"])
            s07 = int(conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"])
            kitchen = int(conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"])
            admin = int(conn.execute("SELECT id FROM users WHERE email = 'admin01@demo.local'").fetchone()["id"])
            dosa = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])
            slot = int(conn.execute("SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at DESC LIMIT 1").fetchone()["id"])

            # Cart lifecycle
            c0 = get_or_create_cart(conn, s01)
            c1 = upsert_cart_item(conn, s01, dosa, 2)
            assert c1["cart_id"] == c0["cart_id"] and c1["total_paise"] == 9000
            c2 = remove_cart_item(conn, s01, dosa)
            assert c2["items"] == []
            assert clear_cart(conn, s01, mark_status="CHECKED_OUT")["status"] == "CHECKED_OUT"

            # Calendar exception precedence
            create_calendar_exception(conn, "EVENT", "Low Event", "2027-01-10", "2027-01-10", admin, priority=10)
            create_calendar_exception(conn, "HOLIDAY", "Closed Holiday", "2027-01-10", "2027-01-10", admin, priority=50, closed=True)
            eff = get_effective_calendar(conn, "2027-01-10")
            assert eff["closed"] is True and eff["source"] == "EXCEPTION:HOLIDAY"
            assert get_effective_calendar(conn, "2027-01-11")["source"] == "DEFAULT_SCHEDULE"

            # Reliability restriction, append-only ledger & +5 collection reward
            pol = check_reliability_policy(conn, s07, requested_qty=3, action="ORDER", enforce=False)
            assert pol["restricted"] is True
            with pytest.raises(SmartCanteenDBError) as exc_rr:
                check_reliability_policy(conn, s07, requested_qty=3, action="ORDER", enforce=True)
            assert exc_rr.value.code == "RELIABILITY_RESTRICTION"
            adjust_user_reliability(conn, s07, +5, "Appeal approved", admin)
            assert len(get_reliability_events(conn, s07)) >= 2
            with pytest.raises(sqlite3.DatabaseError, match="RELIABILITY_EVENTS_ARE_APPEND_ONLY"):
                conn.execute("DELETE FROM reliability_events")

            # Offline operations idempotency
            op1 = record_offline_operation(conn, "op-uuid-1", "kitchen-1", 1, "ORDER_STATUS", {"order_id": 1}, "2026-12-18T05:30:00Z")
            op2 = record_offline_operation(conn, "op-uuid-1", "kitchen-1", 1, "ORDER_STATUS", {"order_id": 1}, "2026-12-18T05:30:00Z")
            assert op1["idempotent_replay"] is False and op2["status"] == "DUPLICATE"
            with pytest.raises(SmartCanteenDBError) as exc_seq:
                record_offline_operation(conn, "op-uuid-2", "kitchen-1", 1, "ORDER_STATUS", {"order_id": 2}, "2026-12-18T05:31:00Z")
            assert exc_seq.value.code == "IDEMPOTENCY_CONFLICT"

            # Timetable D8 fields
            tt = create_timetable_entry(conn, s01, 4, "CS401", "14:00", "15:00", block_type="CLASS", walk_minutes=6)
            assert tt["block_type"] == "CLASS" and tt["walk_minutes"] == 6

            # Duplicate callback_ref replay & failure guard + OFFLINE_SYNC source + COLLECTED reliability event
            o = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa, "qty": 1}], "v8-cb-ord")
            reserve_pickup_slot(conn, o["order_id"], s01, slot, "v8-cb-sr")
            record_payment_failure(conn, o["order_id"], s01, "v8-cb-fail-1", callback_ref="cb-fail-unique")
            with pytest.raises(SmartCanteenDBError) as exc_cbf:
                record_payment_failure(conn, o["order_id"], s01, "v8-cb-fail-2", callback_ref="cb-fail-unique")
            assert exc_cbf.value.code == "IDEMPOTENCY_CONFLICT"
            p1 = confirm_payment(conn, o["order_id"], s01, "v8-cb-pay-1", callback_ref="cb-unique-1")
            p2 = confirm_payment(conn, o["order_id"], s01, "v8-cb-pay-2", callback_ref="cb-unique-1")
            assert p1["payment_id"] == p2["payment_id"] and p2["idempotent_replay"] is True
            update_order_status(conn, o["order_id"], "PREPARING", kitchen, source="OFFLINE_SYNC")
            update_order_status(conn, o["order_id"], "READY", kitchen, source="OFFLINE_SYNC")
            collect_order(conn, o["order_id"], p1["qr_secret"], kitchen, source="OFFLINE_SYNC")
            src_rows = {
                r["to_status"]: r["source"]
                for r in conn.execute("SELECT to_status, source FROM order_status_history WHERE order_id = ?", (o["order_id"],)).fetchall()
            }
            assert src_rows["PREPARING"] == "OFFLINE_SYNC"
            assert src_rows["READY"] == "OFFLINE_SYNC"
            assert src_rows["COLLECTED"] == "OFFLINE_SYNC"
            assert any(e["event_type"] == "COLLECTED" for e in get_reliability_events(conn, s01))

            # Duplicate (order_id, reason) refund blocked by uq_refunds_order_reason
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO refunds (payment_id, order_id, amount_paise, reason, status, idempotency_key) "
                    "VALUES (?, ?, 100, 'dup-reason', 'PROCESSED', 'ref-dup-1')",
                    (p1["payment_id"], o["order_id"]),
                )
                conn.execute(
                    "INSERT INTO refunds (payment_id, order_id, amount_paise, reason, status, idempotency_key) "
                    "VALUES (?, ?, 100, 'dup-reason', 'PROCESSED', 'ref-dup-2')",
                    (p1["payment_id"], o["order_id"]),
                )

        # Fair rush-hour simulator determinism & identical waste formula
        sim1 = run_simulation(students=500, seed=42, db_path=db_path)
        sim2 = run_simulation(students=500, seed=42, db_path=db_path)
        assert sim1["BASELINE"] == sim2["BASELINE"] and sim1["SMART"] == sim2["SMART"]
        assert sim1["BASELINE"]["waste_definition"] == sim1["SMART"]["waste_definition"]
        assert sim1["BASELINE"]["overproduction_pct"] == 0.0
        assert sim1["SMART"]["overproduction_pct"] == 0.0
        assert sim1["label"] == "SIMULATED"
