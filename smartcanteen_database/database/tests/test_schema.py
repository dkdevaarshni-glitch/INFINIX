"""Schema structure, migrations, WAL, FK, views, indexes, and triggers verification."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    EXPECTED_SCHEMA_VERSION,
    check_database_integrity,
    get_schema_version,
    init_db,
    managed_conn,
    validate_schema_version,
)

EXPECTED_TABLES = {
    "schema_migrations",
    "users",
    "user_reliability",
    "user_sessions",
    "password_reset_tokens",
    "role_audit_history",
    "kitchen_stations",
    "menu_categories",
    "menu_items",
    "menu_item_resource_requirements",
    "inventory",
    "inventory_movements",
    "inventory_reservations",
    "pickup_slots",
    "orders",
    "order_items",
    "order_status_history",
    "slot_reservations",
    "slot_workload",
    "slot_station_workload",
    "window_station_workload",
    "station_assignments",
    "preparation_batches",
    "workload_reservations",
    "payments",
    "refunds",
    "tokens",
    "no_show_records",
    "rescue_offers",
    "rescue_claims",
    "bita_decision_logs",
    "break_periods",
    "timetable_entries",
    "scheduling_rules",
    "ai_conversations",
    "ai_messages",
    "ai_pending_actions",
    "ai_action_logs",
    "notifications",
    "feedback",
    "complaints",
    "system_config",
    "audit_logs",
    "simulation_runs",
    "simulation_records",
    "carts",
    "cart_items",
    "calendar_exceptions",
    "reliability_events",
    "offline_operations",
}

EXPECTED_VIEWS = {
    "v_daily_orders",
    "v_revenue_summaries",
    "v_order_status_summaries",
    "v_lane_utilization",
    "v_slot_occupancy",
    "v_kitchen_workload",
    "v_shared_kitchen_workload",
    "v_inventory_availability",
    "v_food_rescue_performance",
    "v_no_show_statistics",
    "v_student_reliability",
    "v_simulation_comparisons",
}


def test_schema_tables_views_indexes_and_pragmas() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "schema_test.db"
        init_db(db_path=db_path, reset=True)
        with managed_conn(db_path) as conn:
            assert get_schema_version(conn) == EXPECTED_SCHEMA_VERSION
            assert validate_schema_version(conn) == EXPECTED_SCHEMA_VERSION

            integrity = check_database_integrity(conn)
            assert integrity["ok"] is True
            assert integrity["journal_mode"].lower() == "wal"
            assert integrity["foreign_keys_enabled"] is True

            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            assert EXPECTED_TABLES.issubset(tables), f"Missing tables: {EXPECTED_TABLES - tables}"

            views = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
            }
            assert EXPECTED_VIEWS.issubset(views), f"Missing views: {EXPECTED_VIEWS - views}"

            triggers = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
            }
            assert "trg_orders_status_transition" in triggers
            assert "trg_refunds_amount_cap" in triggers
            assert "trg_audit_logs_no_update" in triggers
            assert "trg_audit_logs_no_delete" in triggers
            assert "trg_reliability_events_no_update" in triggers
            assert "trg_reliability_events_no_delete" in triggers
            assert len(tables) == 50
            assert len(views) == 12
            assert len(triggers) == 12


def test_schema_sql_matches_migrations_tables() -> None:
    schema_file = DB_DIR / "schema.sql"
    assert schema_file.exists()
    with tempfile.TemporaryDirectory() as tmp:
        db_from_schema = Path(tmp) / "from_schema.db"
        db_from_migs = Path(tmp) / "from_migs.db"

        init_db(db_path=db_from_migs, reset=True)
        with managed_conn(db_from_schema) as conn:
            conn.executescript(schema_file.read_text(encoding="utf-8"))
            schema_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            schema_views = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
            }

        with managed_conn(db_from_migs) as conn:
            mig_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            mig_views = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
            }

        assert schema_tables == mig_tables
        assert schema_views == mig_views


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
