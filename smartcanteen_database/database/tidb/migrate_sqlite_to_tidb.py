"""
Migrate SmartCanteen SQLite V8 database (read-only) to TiDB Cloud Serverless.

Usage:
    python -m database.tidb.migrate_sqlite_to_tidb
    python -m database.tidb.migrate_sqlite_to_tidb --sqlite-path database/smartcanteen.db --batch-size 500
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from database.tidb_connection import (  # noqa: E402
    check_tidb_health,
    load_tidb_config,
    managed_tidb_connection,
    run_with_tidb_retry,
    tidb_transaction,
)

TIDB_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
DEFAULT_SQLITE_PATH = PROJECT_ROOT / "database" / "smartcanteen.db"

# Strict topological order (parents before children) across all 50 SmartCanteen tables.
MIGRATION_TABLE_ORDER: tuple[str, ...] = (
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
    "pickup_slots",
    "orders",
    "order_items",
    "order_status_history",
    "inventory_reservations",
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
)

# Tables with natural non-integer PKs instead of `id`.
TABLE_PK_COLUMN: dict[str, str] = {
    "schema_migrations": "version",
    "inventory": "menu_item_id",
    "system_config": "key",
    "offline_operations": "op_id",
}


def split_sql_statements(sql_text: str) -> list[str]:
    """Split a SQL script into individual statements outside string/identifier quotes."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buffer.append(line)
        chunk = "\n".join(buffer)
        in_s = in_d = in_b = False
        esc = False
        for ch in chunk:
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == "'" and not in_d and not in_b:
                in_s = not in_s
            elif ch == '"' and not in_s and not in_b:
                in_d = not in_d
            elif ch == "`" and not in_s and not in_d:
                in_b = not in_b
        if not in_s and not in_d and not in_b and chunk.rstrip().endswith(";"):
            stmt = chunk.rstrip()[:-1].strip()
            if stmt:
                statements.append(stmt)
            buffer.clear()
    if buffer:
        rem = "\n".join(buffer).strip().rstrip(";").strip()
        if rem:
            statements.append(rem)
    return statements


def open_sqlite_readonly(sqlite_path: Path) -> sqlite3.Connection:
    """Open the source SQLite database strictly in read-only URI mode."""
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"Source SQLite database not found: {sqlite_path}")
    uri = f"file:{sqlite_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def apply_tidb_schema(tidb_conn: Any, schema_path: Path = TIDB_SCHEMA_PATH) -> int:
    """Execute idempotent TiDB DDL statements from schema.sql."""
    stmts = split_sql_statements(schema_path.read_text(encoding="utf-8"))
    with tidb_conn.cursor() as cur:
        for stmt in stmts:
            cur.execute(stmt)
    tidb_conn.commit()
    return len(stmts)


def inspect_tidb_target(tidb_conn: Any, database: str) -> dict[str, Any]:
    """Inspect existing tables and row counts in the target TiDB database."""
    with tidb_conn.cursor() as cur:
        cur.execute(
            "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME",
            (database,),
        )
        objs = cur.fetchall()
        base_tables = [r["TABLE_NAME"] for r in objs if r["TABLE_TYPE"] == "BASE TABLE"]
        views = [r["TABLE_NAME"] for r in objs if r["TABLE_TYPE"] == "VIEW"]
        non_empty: dict[str, int] = {}
        for tbl in base_tables:
            cur.execute(f"SELECT COUNT(*) AS cnt FROM `{tbl}`")
            cnt = int(cur.fetchone()["cnt"])
            if cnt > 0:
                non_empty[tbl] = cnt
    return {"tables": base_tables, "views": views, "non_empty_tables": non_empty}


def _sqlite_table_columns(sqlite_conn: sqlite3.Connection, table: str) -> list[str]:
    rows = sqlite_conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return [str(r["name"]) for r in rows]


def _migrate_single_table(
    sqlite_conn: sqlite3.Connection,
    tidb_conn: Any,
    table: str,
    batch_size: int,
) -> int:
    cols = _sqlite_table_columns(sqlite_conn, table)
    if not cols:
        raise RuntimeError(f"Table {table!r} has no columns in source SQLite DB.")

    select_sql = f'SELECT {", ".join(f"`{c}`" for c in cols)} FROM `{table}`'
    rows = sqlite_conn.execute(select_sql).fetchall()
    if not rows:
        return 0

    col_list = ", ".join(f"`{c}`" for c in cols)
    placeholders = ", ".join(["%s"] * len(cols))
    insert_sql = f"INSERT INTO `{table}` ({col_list}) VALUES ({placeholders})"

    payloads = [tuple(row[c] for c in cols) for row in rows]
    total_inserted = 0

    for start in range(0, len(payloads), batch_size):
        batch = payloads[start : start + batch_size]

        def _write_batch() -> None:
            with tidb_transaction(tidb_conn):
                with tidb_conn.cursor() as cur:
                    cur.executemany(insert_sql, batch)

        run_with_tidb_retry(_write_batch)
        total_inserted += len(batch)

    return total_inserted


def compare_source_and_target(
    sqlite_conn: sqlite3.Connection,
    tidb_conn: Any,
    database: str,
) -> dict[str, Any]:
    """Compare row counts, PK coverage, FK integrity, financials, inventory, slots, users, and audits."""
    table_diffs: list[dict[str, Any]] = []
    pk_mismatches: list[dict[str, Any]] = []

    with tidb_conn.cursor() as cur:
        for table in MIGRATION_TABLE_ORDER:
            src_cnt = int(sqlite_conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            cur.execute(f"SELECT COUNT(*) AS cnt FROM `{table}`")
            dst_cnt = int(cur.fetchone()["cnt"])
            row_entry = {
                "table": table,
                "sqlite_count": src_cnt,
                "tidb_count": dst_cnt,
                "match": src_cnt == dst_cnt,
            }
            table_diffs.append(row_entry)

            pk_col = TABLE_PK_COLUMN.get(table, "id")
            src_pks = [
                r[0]
                for r in sqlite_conn.execute(
                    f'SELECT "{pk_col}" FROM "{table}" ORDER BY "{pk_col}"'
                ).fetchall()
            ]
            cur.execute(f"SELECT `{pk_col}` AS pk FROM `{table}` ORDER BY `{pk_col}`")
            dst_pks = [r["pk"] for r in cur.fetchall()]
            if src_pks != dst_pks:
                pk_mismatches.append(
                    {
                        "table": table,
                        "pk_col": pk_col,
                        "sqlite_pks": len(src_pks),
                        "tidb_pks": len(dst_pks),
                    }
                )

        # Foreign-key orphan scan across all FK definitions in information_schema
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
            FROM information_schema.KEY_COLUMN_USAGE
            WHERE TABLE_SCHEMA = %s
              AND REFERENCED_TABLE_NAME IS NOT NULL
            ORDER BY TABLE_NAME, COLUMN_NAME
            """,
            (database,),
        )
        fk_edges = cur.fetchall()
        fk_orphans: list[dict[str, Any]] = []
        for fk in fk_edges:
            t = fk["TABLE_NAME"]
            c = fk["COLUMN_NAME"]
            rt = fk["REFERENCED_TABLE_NAME"]
            rc = fk["REFERENCED_COLUMN_NAME"]
            cur.execute(
                f"SELECT COUNT(*) AS cnt FROM `{t}` child "
                f"LEFT JOIN `{rt}` parent ON child.`{c}` = parent.`{rc}` "
                f"WHERE child.`{c}` IS NOT NULL AND parent.`{rc}` IS NULL"
            )
            orphan_cnt = int(cur.fetchone()["cnt"])
            if orphan_cnt > 0:
                fk_orphans.append({"fk": fk, "orphan_count": orphan_cnt})

        # Domain metric parity checks
        def _src_one(sql: str) -> Any:
            return sqlite_conn.execute(sql).fetchone()[0]

        def _dst_one(sql: str) -> Any:
            cur.execute(sql)
            row = cur.fetchone()
            return next(iter(row.values())) if row else None

        def _src_group(sql: str) -> dict[str, int]:
            return {str(r[0]): int(r[1]) for r in sqlite_conn.execute(sql).fetchall()}

        def _dst_group(sql: str) -> dict[str, int]:
            cur.execute(sql)
            rows = cur.fetchall()
            out: dict[str, int] = {}
            for r in rows:
                vals = list(r.values())
                out[str(vals[0])] = int(vals[1])
            return out

        metric_checks = {
            "orders_total_paise": (
                int(_src_one("SELECT COALESCE(SUM(total_paise), 0) FROM orders")),
                int(_dst_one("SELECT COALESCE(SUM(total_paise), 0) FROM orders")),
            ),
            "order_items_total_paise": (
                int(_src_one("SELECT COALESCE(SUM(qty * unit_price_paise), 0) FROM order_items")),
                int(_dst_one("SELECT COALESCE(SUM(qty * unit_price_paise), 0) FROM order_items")),
            ),
            "payments_total_paise": (
                int(_src_one("SELECT COALESCE(SUM(amount_paise), 0) FROM payments")),
                int(_dst_one("SELECT COALESCE(SUM(amount_paise), 0) FROM payments")),
            ),
            "refunds_total_paise": (
                int(_src_one("SELECT COALESCE(SUM(amount_paise), 0) FROM refunds")),
                int(_dst_one("SELECT COALESCE(SUM(amount_paise), 0) FROM refunds")),
            ),
            "inventory_on_hand_total": (
                int(_src_one("SELECT COALESCE(SUM(on_hand), 0) FROM inventory")),
                int(_dst_one("SELECT COALESCE(SUM(on_hand), 0) FROM inventory")),
            ),
            "inventory_reserved_total": (
                int(_src_one("SELECT COALESCE(SUM(reserved), 0) FROM inventory")),
                int(_dst_one("SELECT COALESCE(SUM(reserved), 0) FROM inventory")),
            ),
            "pickup_slots_capacity_total": (
                int(_src_one("SELECT COALESCE(SUM(capacity), 0) FROM pickup_slots")),
                int(_dst_one("SELECT COALESCE(SUM(capacity), 0) FROM pickup_slots")),
            ),
            "pickup_slots_booked_total": (
                int(_src_one("SELECT COALESCE(SUM(booked), 0) FROM pickup_slots")),
                int(_dst_one("SELECT COALESCE(SUM(booked), 0) FROM pickup_slots")),
            ),
            "orders_by_status": (
                _src_group("SELECT status, COUNT(*) FROM orders GROUP BY status ORDER BY status"),
                _dst_group("SELECT status, COUNT(*) FROM orders GROUP BY status ORDER BY status"),
            ),
            "slot_reservations_by_status": (
                _src_group("SELECT status, COUNT(*) FROM slot_reservations GROUP BY status ORDER BY status"),
                _dst_group("SELECT status, COUNT(*) FROM slot_reservations GROUP BY status ORDER BY status"),
            ),
            "users_by_role": (
                _src_group("SELECT role, COUNT(*) FROM users GROUP BY role ORDER BY role"),
                _dst_group("SELECT role, COUNT(*) FROM users GROUP BY role ORDER BY role"),
            ),
            "user_reliability_sum": (
                int(_src_one("SELECT COALESCE(SUM(score), 0) FROM user_reliability")),
                int(_dst_one("SELECT COALESCE(SUM(score), 0) FROM user_reliability")),
            ),
            "audit_logs_count": (
                int(_src_one("SELECT COUNT(*) FROM audit_logs")),
                int(_dst_one("SELECT COUNT(*) FROM audit_logs")),
            ),
            "role_audit_history_count": (
                int(_src_one("SELECT COUNT(*) FROM role_audit_history")),
                int(_dst_one("SELECT COUNT(*) FROM role_audit_history")),
            ),
            "reliability_events_count": (
                int(_src_one("SELECT COUNT(*) FROM reliability_events")),
                int(_dst_one("SELECT COUNT(*) FROM reliability_events")),
            ),
            "ai_conversations_count": (
                int(_src_one("SELECT COUNT(*) FROM ai_conversations")),
                int(_dst_one("SELECT COUNT(*) FROM ai_conversations")),
            ),
            "ai_messages_count": (
                int(_src_one("SELECT COUNT(*) FROM ai_messages")),
                int(_dst_one("SELECT COUNT(*) FROM ai_messages")),
            ),
            "ai_pending_actions_count": (
                int(_src_one("SELECT COUNT(*) FROM ai_pending_actions")),
                int(_dst_one("SELECT COUNT(*) FROM ai_pending_actions")),
            ),
            "offline_operations_count": (
                int(_src_one("SELECT COUNT(*) FROM offline_operations")),
                int(_dst_one("SELECT COUNT(*) FROM offline_operations")),
            ),
        }

    row_mismatches = [d for d in table_diffs if not d["match"]]
    metric_mismatches = {
        k: {"sqlite": v[0], "tidb": v[1]} for k, v in metric_checks.items() if v[0] != v[1]
    }

    return {
        "ok": (
            len(row_mismatches) == 0
            and len(pk_mismatches) == 0
            and len(fk_orphans) == 0
            and len(metric_mismatches) == 0
        ),
        "table_counts": table_diffs,
        "row_mismatches": row_mismatches,
        "pk_mismatches": pk_mismatches,
        "fk_edges_checked": len(fk_edges),
        "fk_orphans": fk_orphans,
        "metric_checks": {k: {"sqlite": v[0], "tidb": v[1], "match": v[0] == v[1]} for k, v in metric_checks.items()},
        "metric_mismatches": metric_mismatches,
    }


def migrate_sqlite_to_tidb(
    sqlite_path: Path = DEFAULT_SQLITE_PATH,
    batch_size: int = 500,
    allow_nonempty: bool = False,
) -> dict[str, Any]:
    """Execute full schema creation, read-only SQLite data migration, and parity verification."""
    cfg = load_tidb_config()
    sqlite_conn = open_sqlite_readonly(sqlite_path)
    try:
        src_ver = int(
            sqlite_conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        )
        src_tables = {
            r[0]
            for r in sqlite_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        missing_in_order = src_tables - set(MIGRATION_TABLE_ORDER)
        if missing_in_order:
            raise RuntimeError(f"Unmapped SQLite tables found: {sorted(missing_in_order)}")

        with managed_tidb_connection(database=cfg.database, config=cfg) as tidb_conn:
            health = check_tidb_health(tidb_conn)
            target_info = inspect_tidb_target(tidb_conn, cfg.database)
            if target_info["non_empty_tables"] and not allow_nonempty:
                raise RuntimeError(
                    "Target TiDB database already contains data; aborting without overwriting: "
                    f"{target_info['non_empty_tables']}"
                )

            ddl_count = apply_tidb_schema(tidb_conn, TIDB_SCHEMA_PATH)

            migrated_rows: dict[str, int] = {}
            for table in MIGRATION_TABLE_ORDER:
                migrated_rows[table] = _migrate_single_table(sqlite_conn, tidb_conn, table, batch_size)

            parity = compare_source_and_target(sqlite_conn, tidb_conn, cfg.database)

        return {
            "sqlite_path": str(sqlite_path),
            "sqlite_schema_version": src_ver,
            "tidb_health": health,
            "ddl_statements_executed": ddl_count,
            "migrated_rows": migrated_rows,
            "parity": parity,
        }
    finally:
        sqlite_conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate SmartCanteen SQLite V8 data to TiDB Cloud.")
    parser.add_argument("--sqlite-path", type=Path, default=DEFAULT_SQLITE_PATH)
    parser.add_argument("--batch-size", type=int, default=500)
    args = parser.parse_args()

    result = migrate_sqlite_to_tidb(sqlite_path=args.sqlite_path, batch_size=args.batch_size)
    health = result["tidb_health"]
    parity = result["parity"]

    print("=== SmartCanteen SQLite -> TiDB Cloud Migration Report ===")
    print(f"Source SQLite: {result['sqlite_path']} (schema_version={result['sqlite_schema_version']})")
    print(
        f"Target TiDB:   database={health['database']}, version={health['version']}, "
        f"ssl={health['ssl_version']} ({health['ssl_cipher']}), fk={health['foreign_keys_enabled']}"
    )
    print(f"DDL executed:  {result['ddl_statements_executed']} statements")
    print("\n--- Row Count Comparison (50 Tables) ---")
    total_src = 0
    total_dst = 0
    for item in parity["table_counts"]:
        total_src += item["sqlite_count"]
        total_dst += item["tidb_count"]
        mark = "OK" if item["match"] else "MISMATCH"
        print(f"  {item['table']:35s} sqlite={item['sqlite_count']:5d}  tidb={item['tidb_count']:5d}  [{mark}]")
    print(f"Total rows: sqlite={total_src}, tidb={total_dst}")
    print(f"FK edges verified: {parity['fk_edges_checked']} (orphans={len(parity['fk_orphans'])})")
    print(f"PK mismatches:     {len(parity['pk_mismatches'])}")
    print("\n--- Domain & Financial Parity ---")
    for name, chk in parity["metric_checks"].items():
        mark = "OK" if chk["match"] else "MISMATCH"
        print(f"  {name:32s} sqlite={chk['sqlite']}  tidb={chk['tidb']}  [{mark}]")

    print(f"\nMIGRATION VERIFICATION: {'PASS' if parity['ok'] else 'FAIL'}")
    return 0 if parity["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
