"""TiDB Cloud connection, TLS, schema parity, and migration verification tests."""

from __future__ import annotations

import pytest

from database.tidb.db_helpers_tidb import (
    EXPECTED_SCHEMA_VERSION,
    SmartCanteenDBError,
    check_database_integrity,
    get_schema_version,
    validate_schema_version,
)
from database.tidb.migrate_sqlite_to_tidb import (
    MIGRATION_TABLE_ORDER,
    compare_source_and_target,
    open_sqlite_readonly,
)
from database.tidb.tests.conftest import SOURCE_SQLITE_PATH
from database.tidb_connection import check_tidb_health, load_tidb_config, managed_tidb_connection


def test_tidb_tls_connection_and_integrity(tidb_conn) -> None:
    health = check_tidb_health(tidb_conn)
    assert health["ok"] is True
    assert health["database"] == "smartcanteen_test"
    assert "TiDB" in (health["version"] or "")
    assert health["ssl_version"] in ("TLSv1.2", "TLSv1.3")
    assert health["ssl_cipher"]
    assert health["foreign_keys_enabled"] is True

    integrity = check_database_integrity(tidb_conn)
    assert integrity["ok"] is True
    assert integrity["foreign_key_violations"] == []
    assert get_schema_version(tidb_conn) == EXPECTED_SCHEMA_VERSION
    assert validate_schema_version(tidb_conn, 8) == 8


def test_tidb_all_50_tables_and_12_views_exist(tidb_conn) -> None:
    with tidb_conn.cursor() as cur:
        cur.execute("SHOW FULL TABLES")
        rows = cur.fetchall()
    tables = {r["Tables_in_smartcanteen_test"] for r in rows if r["Table_type"] == "BASE TABLE"}
    views = {r["Tables_in_smartcanteen_test"] for r in rows if r["Table_type"] == "VIEW"}

    assert set(MIGRATION_TABLE_ORDER) == tables
    assert len(tables) == 50
    expected_views = {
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
    assert expected_views == views
    with tidb_conn.cursor() as cur:
        for view_name in sorted(views):
            cur.execute(f"SELECT * FROM `{view_name}` LIMIT 5")
            cur.fetchall()


def test_tidb_production_target_parity_against_sqlite() -> None:
    """Verify the migrated `smartcanteen` database matches the read-only SQLite V8 source 100%."""
    cfg = load_tidb_config()
    assert cfg.database == "smartcanteen"
    sqlite_conn = open_sqlite_readonly(SOURCE_SQLITE_PATH)
    try:
        with managed_tidb_connection(database=cfg.database, config=cfg) as prod_conn:
            parity = compare_source_and_target(sqlite_conn, prod_conn, cfg.database)
            assert parity["ok"] is True, f"Parity mismatches: {parity}"
            assert parity["row_mismatches"] == []
            assert parity["pk_mismatches"] == []
            assert parity["fk_orphans"] == []
            assert parity["metric_mismatches"] == {}
    finally:
        sqlite_conn.close()


def test_tidb_password_never_exposed_in_config_repr() -> None:
    cfg = load_tidb_config()
    assert cfg.password not in repr(cfg)
    assert "password" not in cfg.sanitized_dict()


def test_tidb_validate_schema_version_mismatch_raises(tidb_conn) -> None:
    with pytest.raises(SmartCanteenDBError) as exc_info:
        validate_schema_version(tidb_conn, expected_version=99)
    assert exc_info.value.code == "SCHEMA_VERSION_MISMATCH"
