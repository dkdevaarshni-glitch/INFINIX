"""Database integrity, append-only audit logs, no-show constraints, config validation, and simulation separation tests."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    backup_database,
    begin_immediate,
    check_database_integrity,
    create_user,
    managed_conn,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reconcile_workload,
    restore_database,
    utc_now_iso,
)
from seed import seed_database  # noqa: E402
from simulator import run_simulation  # noqa: E402


def test_audit_immutability_noshow_config_and_simulation_separation() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "integrity.db", reset=True)
        run1 = run_simulation(students=500, seed=42, db_path=db_path)
        run2 = run_simulation(students=500, seed=42, db_path=db_path)

        # Deterministic seed produces identical metrics & fair rush-hour comparison
        assert run1["BASELINE"] == run2["BASELINE"]
        assert run1["SMART"] == run2["SMART"]
        assert run1["BASELINE"]["waste_definition"] == run1["SMART"]["waste_definition"]
        assert run1["SMART"]["avg_wait_min"] < run1["BASELINE"]["avg_wait_min"]
        assert run1["SMART"]["food_waste_pct"] <= run1["BASELINE"]["food_waste_pct"]

        with managed_conn(db_path) as conn:
            integrity = check_database_integrity(conn)
            assert integrity["ok"] is True
            assert reconcile_slot_occupancy(conn) == []
            assert reconcile_inventory(conn) == []

            # Audit logs are strictly append-only
            admin_id = conn.execute("SELECT id FROM users WHERE email = 'admin01@demo.local'").fetchone()["id"]
            with begin_immediate(conn):
                audit_id = int(
                    conn.execute(
                        "INSERT INTO audit_logs (actor_id, action, entity, entity_id) VALUES (?, 'TEST', 'orders', '1')",
                        (admin_id,),
                    ).lastrowid
                )
            with pytest.raises(sqlite3.DatabaseError, match="AUDIT_LOGS_ARE_APPEND_ONLY"):
                conn.execute("UPDATE audit_logs SET action = 'TAMPERED' WHERE id = ?", (audit_id,))
            with pytest.raises(sqlite3.DatabaseError, match="AUDIT_LOGS_ARE_APPEND_ONLY"):
                conn.execute("DELETE FROM audit_logs WHERE id = ?", (audit_id,))

            # No-show record cannot be detected before grace_deadline_at
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            oid = int(
                conn.execute(
                    "INSERT INTO orders (user_id, lane, status, total_paise, idempotency_key) VALUES (?, 'STUDENT', 'READY', 4500, 'noshow-chk')",
                    (s01,),
                ).lastrowid
            )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO no_show_records (order_id, user_id, scheduled_pickup_at, grace_deadline_at, detected_at, status)
                    VALUES (?, ?, ?, ?, ?, 'FLAGGED')
                    """,
                    (oid, s01, utc_now_iso(0), utc_now_iso(600), utc_now_iso(300)),
                )

            # system_config validation rejects invalid values
            with pytest.raises(sqlite3.DatabaseError, match="INVALID_SYSTEM_CONFIG"):
                conn.execute("UPDATE system_config SET value = '0' WHERE key = 'slot_minutes'")
            with pytest.raises(sqlite3.DatabaseError, match="INVALID_SYSTEM_CONFIG"):
                conn.execute("UPDATE system_config SET value = '1.5' WHERE key = 'offline_pct'")

            # Simulation records must all carry label='SIMULATED' and views expose no password hashes
            sim_rows = conn.execute("SELECT system, label FROM simulation_records").fetchall()
            assert len(sim_rows) == 4
            assert all(r["label"] == "SIMULATED" for r in sim_rows)

            comp_rows = conn.execute("SELECT * FROM v_simulation_comparisons").fetchall()
            assert len(comp_rows) == 4

            rel_cols = [d[0] for d in conn.execute("SELECT * FROM v_student_reliability LIMIT 1").description]
            assert "password_hash" not in rel_cols

            # Self-assigning ADMIN/KITCHEN via create_user is forbidden by default
            with pytest.raises(SmartCanteenDBError) as exc_priv:
                create_user(conn, "rogue@demo.local", "pass1234", "Rogue", role="ADMIN")
            assert exc_priv.value.code == "FORBIDDEN"

            new_student = create_user(conn, "fresh@demo.local", "pass1234", "Fresh Student", role="STUDENT")
            assert new_student["role"] == "STUDENT"

        # Backup & restore verification (including committed WAL data)
        backup_file = Path(tmp) / "backup_copy.db"
        b_info = backup_database(db_path=db_path, backup_path=backup_file)
        assert b_info["integrity_ok"] is True

        restored_file = Path(tmp) / "restored.db"
        r_info = restore_database(backup_path=backup_file, target_db_path=restored_file)
        assert r_info["integrity_ok"] is True
        with managed_conn(restored_file) as rconn:
            assert rconn.execute("SELECT COUNT(*) FROM users WHERE email = 'fresh@demo.local'").fetchone()[0] == 1
            assert reconcile_workload(rconn) == []
