"""
Pytest fixtures for real TiDB Cloud Serverless integration and concurrency tests.

Uses a dedicated `smartcanteen_test` database (never mutates production `smartcanteen`).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from database.tidb.migrate_sqlite_to_tidb import (  # noqa: E402
    MIGRATION_TABLE_ORDER,
    TIDB_SCHEMA_PATH,
    apply_tidb_schema,
    open_sqlite_readonly,
)
from database.tidb.db_helpers_tidb import (  # noqa: E402
    hash_password,
    utc_now_iso,
)
from database.tidb_connection import (  # noqa: E402
    load_tidb_config,
    managed_tidb_connection,
    tidb_transaction,
)

TEST_DB_NAME = "smartcanteen_test"
SOURCE_SQLITE_PATH = PROJECT_ROOT / "database" / "smartcanteen.db"


def _reset_test_database() -> None:
    """Create or reset `smartcanteen_test` cleanly and populate baseline V8 rows from SQLite (read-only)."""
    base_cfg = load_tidb_config(database_override=TEST_DB_NAME)
    with managed_tidb_connection(database=None, config=base_cfg) as cluster_conn:
        with cluster_conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{TEST_DB_NAME}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            cluster_conn.commit()

    with managed_tidb_connection(database=TEST_DB_NAME, config=base_cfg) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s",
                (TEST_DB_NAME,),
            )
            existing = cur.fetchall()
        existing_tables = {r["TABLE_NAME"] for r in existing if r["TABLE_TYPE"] == "BASE TABLE"}
        existing_views = {r["TABLE_NAME"] for r in existing if r["TABLE_TYPE"] == "VIEW"}
        if existing_tables != set(MIGRATION_TABLE_ORDER) or len(existing_views) != 12:
            apply_tidb_schema(conn, TIDB_SCHEMA_PATH)
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            for table in reversed(MIGRATION_TABLE_ORDER):
                cur.execute(f"DELETE FROM `{table}`")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            conn.commit()

        # Seed deterministic baseline from read-only SQLite reference DB
        sqlite_conn = open_sqlite_readonly(SOURCE_SQLITE_PATH)
        try:
            for table in MIGRATION_TABLE_ORDER:
                cols = [str(r["name"]) for r in sqlite_conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
                rows = sqlite_conn.execute(f'SELECT {", ".join(f"`{c}`" for c in cols)} FROM `{table}`').fetchall()
                if not rows:
                    continue
                col_list = ", ".join(f"`{c}`" for c in cols)
                placeholders = ", ".join(["%s"] * len(cols))
                insert_sql = f"INSERT INTO `{table}` ({col_list}) VALUES ({placeholders})"
                payloads = [tuple(r[c] for c in cols) for r in rows]
                with tidb_transaction(conn):
                    with conn.cursor() as cur:
                        cur.executemany(insert_sql, payloads)
        finally:
            sqlite_conn.close()


@pytest.fixture(scope="session")
def tidb_test_db() -> str:
    """Session-scoped isolated TiDB test database `smartcanteen_test`."""
    _reset_test_database()
    return TEST_DB_NAME


@pytest.fixture()
def tidb_conn(tidb_test_db: str):
    """Per-test real TLS TiDB connection to `smartcanteen_test`."""
    cfg = load_tidb_config(database_override=tidb_test_db)
    with managed_tidb_connection(database=tidb_test_db, config=cfg) as conn:
        yield conn


@pytest.fixture()
def fresh_tidb_db(tidb_test_db: str) -> str:
    """Fast per-test database handle (schema already initialized once per session)."""
    return tidb_test_db


def open_worker_conn(db_name: str = TEST_DB_NAME):
    """Open an independent TLS TiDB connection for concurrent multi-thread tests."""
    cfg = load_tidb_config(database_override=db_name)
    return managed_tidb_connection(database=db_name, config=cfg)


def get_seed_ids(conn: Any) -> dict[str, Any]:
    """Fetch seeded demo user/item/slot IDs from `smartcanteen_test`."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, email, role FROM users")
        users = {r["email"]: int(r["id"]) for r in cur.fetchall()}
        cur.execute("SELECT id, name, price_paise FROM menu_items")
        items = {r["name"]: {"id": int(r["id"]), "price_paise": int(r["price_paise"])} for r in cur.fetchall()}
        cur.execute("SELECT id, name FROM menu_categories ORDER BY id LIMIT 1")
        cat_id = int(cur.fetchone()["id"])
        cur.execute(
            "SELECT id, service_date, lane, starts_at, ends_at, capacity, booked "
            "FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 AND capacity > booked "
            "ORDER BY starts_at DESC LIMIT 1"
        )
        student_slot = cur.fetchone()
        cur.execute(
            "SELECT id, service_date, lane, starts_at, ends_at, capacity, booked "
            "FROM pickup_slots WHERE lane = 'STAFF' AND is_exceptional_final = 0 AND capacity > booked "
            "ORDER BY starts_at DESC LIMIT 1"
        )
        staff_slot = cur.fetchone()
        cur.execute(
            "SELECT id, service_date, lane, starts_at, ends_at, capacity, booked "
            "FROM pickup_slots WHERE lane = 'OFFLINE' AND is_exceptional_final = 0 AND capacity > booked "
            "ORDER BY starts_at DESC LIMIT 1"
        )
        offline_slot = cur.fetchone()
        cur.execute("SELECT id, order_item_id, price_paise FROM rescue_offers WHERE status = 'OPEN' ORDER BY id LIMIT 1")
        rescue_offer = cur.fetchone()
    return {
        "users": users,
        "items": items,
        "category_id": cat_id,
        "student_slot": student_slot,
        "staff_slot": staff_slot,
        "offline_slot": offline_slot,
        "rescue_offer": rescue_offer,
    }
