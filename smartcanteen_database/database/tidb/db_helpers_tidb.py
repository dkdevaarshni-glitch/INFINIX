"""
TiDB Cloud Serverless database access layer for SmartCanteen (Schema Version 8).

Adapts `database/db_helpers.py` for TiDB Cloud Serverless (MySQL 8.0 compatible,
InnoDB, TLS-verified PyMySQL) while preserving Database Contract V3 signatures,
return shapes, status transitions, `SmartCanteenDBError` codes, and invariants.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import bcrypt
import pymysql

from database.tidb_connection import (
    TiDBConfig,
    check_tidb_health,
    get_tidb_connection,
    is_retryable_tidb_error,
    load_tidb_config,
    managed_tidb_connection,
    tidb_transaction,
)

EXPECTED_SCHEMA_VERSION = 8
TIDB_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

COMPLAINT_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "OPEN": {"IN_REVIEW", "RESOLVED", "DISMISSED"},
    "IN_REVIEW": {"RESOLVED", "DISMISSED"},
    "RESOLVED": set(),
    "DISMISSED": set(),
}

ROLE_ALLOWED_LANES: dict[str, set[str]] = {
    "STUDENT": {"STUDENT"},
    "STAFF": {"STAFF"},
    "KITCHEN": {"OFFLINE"},
    "ADMIN": {"OFFLINE"},
}
POS_OPERATOR_ROLES: set[str] = {"KITCHEN", "ADMIN"}

ORDER_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"SLOT_HELD", "CANCELLED"},
    "SLOT_HELD": {"CONFIRMED", "CANCELLED"},
    "CONFIRMED": {"PREPARING", "CANCELLED"},
    "PREPARING": {"READY", "CANCELLED"},
    "READY": {"COLLECTED", "NO_SHOW_FLAGGED", "WASTED"},
    "NO_SHOW_FLAGGED": {"COLLECTED", "WASTED"},
    "COLLECTED": set(),
    "CANCELLED": set(),
    "WASTED": set(),
}

_POSITIVE_INT_CONFIG_KEYS = frozenset(
    {
        "slot_minutes",
        "counters_student",
        "counters_staff",
        "counters_offline",
        "grace_min",
        "prep_capacity_min",
        "counter_capacity_sec",
    }
)
_POSITIVE_REAL_CONFIG_KEYS = frozenset(
    {"handover_min_student", "handover_min_staff", "handover_min_offline"}
)


class SmartCanteenDBError(Exception):
    """Structured database/domain error compatible with the /api/v1 error contract."""

    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_api_error(self, request_id: str = "r_1") -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
                "request_id": request_id,
            }
        }


# ============================================================================
# VALUE & QUERY HELPERS
# ============================================================================


def _normalize_val(val: Any) -> Any:
    """Convert PyMySQL Decimal aggregates to native int/float for JSON & contract parity."""
    if isinstance(val, Decimal):
        exp = val.as_tuple().exponent
        if isinstance(exp, int) and exp < 0:
            return float(val)
        return int(val)
    return val


def _normalize_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: _normalize_val(v) for k, v in row.items()}


def _q_one(
    conn: pymysql.connections.Connection,
    sql: str,
    params: Sequence[Any] | tuple[Any, ...] = (),
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return _normalize_row(cur.fetchone())


def _q_all(
    conn: pymysql.connections.Connection,
    sql: str,
    params: Sequence[Any] | tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
        return [{k: _normalize_val(v) for k, v in r.items()} for r in rows]


def _exec(
    conn: pymysql.connections.Connection,
    sql: str,
    params: Sequence[Any] | tuple[Any, ...] = (),
) -> tuple[int, int]:
    """Execute DML and return (rowcount, lastrowid)."""
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return int(cur.rowcount), int(cur.lastrowid or 0)


def _is_duplicate_entry(exc: pymysql.MySQLError) -> bool:
    return bool(exc.args and exc.args[0] == 1062)


# ============================================================================
# TIME, CRYPTO & CONNECTION HELPERS
# ============================================================================


def utc_now_iso(offset_seconds: int = 0) -> str:
    """Return UTC timestamp in strict YYYY-MM-DDTHH:MM:SSZ format."""
    dt = datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _add_seconds_iso(ts_iso: str, seconds: int) -> str:
    dt = datetime.strptime(ts_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (dt + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_password(password: str) -> str:
    """Hash a plaintext password with bcrypt (cost factor 12)."""
    if not password or len(password) < 4:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Password must be at least 4 characters.")
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    if not password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def hash_qr_secret(raw_secret: str) -> str:
    """Hash a raw QR secret or token with SHA-256 hex digest."""
    return hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()


def generate_qr_secret() -> tuple[str, str]:
    """Generate a cryptographic QR secret and its SHA-256 hash."""
    raw = secrets.token_urlsafe(24)
    return raw, hash_qr_secret(raw)


def verify_qr_secret(raw_secret: str, stored_hash: str) -> bool:
    """Constant-time verification of a QR secret against stored hash."""
    return hmac.compare_digest(hash_qr_secret(raw_secret), stored_hash)


def get_conn(
    database: str | None = None,
    config: TiDBConfig | None = None,
) -> pymysql.connections.Connection:
    """Open a TLS-verified TiDB Cloud connection configured for UTC & foreign keys."""
    if database is None:
        return get_tidb_connection(config=config)
    return get_tidb_connection(database=database, config=config)


@contextmanager
def managed_conn(
    database: str | None = None,
    config: TiDBConfig | None = None,
) -> Iterator[pymysql.connections.Connection]:
    """Context manager that opens and safely closes a TiDB Cloud connection."""
    with managed_tidb_connection(
        database=database if database is not None else load_tidb_config().database,
        config=config,
    ) as conn:
        yield conn


@contextmanager
def begin_immediate(
    conn: pymysql.connections.Connection,
    stats: dict[str, Any] | None = None,
) -> Iterator[pymysql.connections.Connection]:
    """
    Start an ACID TiDB transaction (or nested SAVEPOINT when already in a transaction).

    Unlike SQLite, TiDB uses distributed row-level pessimistic locking (`SELECT ... FOR UPDATE`
    and conditional `UPDATE ... WHERE`) rather than a process-local mutex.
    """
    t0 = time.perf_counter()
    with tidb_transaction(conn):
        t1 = time.perf_counter()
        if stats is not None:
            stats["lock_wait_ms"] = stats.get("lock_wait_ms", 0.0) + (t1 - t0) * 1000.0
        yield conn
        t2 = time.perf_counter()
        if stats is not None:
            stats["exec_ms"] = stats.get("exec_ms", 0.0) + (t2 - t1) * 1000.0


def _run_txn_with_retry(
    conn: pymysql.connections.Connection,
    fn: Callable[[], Any],
    max_retries: int = 8,
    base_backoff_sec: float = 0.015,
    stats: dict[str, int] | None = None,
    retry_on_dup_key: tuple[str, ...] = (),
) -> Any:
    """
    Run `fn()` inside an outer `begin_immediate(conn)` with bounded retry on transient
    TiDB lock/write-conflict errors (and optional duplicate-key races such as token_no).
    If already inside an outer transaction, executes directly without swallowing outer rollback.
    """
    if int(getattr(conn, "_smartcanteen_txn_depth", 0)) > 0:
        with begin_immediate(conn, stats=stats):
            return fn()

    attempt = 0
    while True:
        try:
            with begin_immediate(conn, stats=stats):
                return fn()
        except pymysql.MySQLError as exc:
            should_retry = is_retryable_tidb_error(exc)
            if not should_retry and retry_on_dup_key and _is_duplicate_entry(exc):
                msg = str(exc)
                should_retry = any(key in msg for key in retry_on_dup_key)
            if should_retry and attempt < max_retries:
                if stats is not None:
                    stats["busy_retries"] = stats.get("busy_retries", 0) + 1
                delay = base_backoff_sec * (2 ** attempt) + secrets.randbelow(15) * 0.001
                time.sleep(delay)
                attempt += 1
                continue
            if should_retry and stats is not None:
                stats["busy_failures"] = stats.get("busy_failures", 0) + 1
            raise


# ============================================================================
# SCHEMA VERSION, INTEGRITY & RECONCILIATION
# ============================================================================


def get_schema_version(conn: pymysql.connections.Connection) -> int:
    """Return the highest applied migration version (0 if schema_migrations is absent)."""
    row = _q_one(
        conn,
        "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'schema_migrations'",
    )
    if row is None:
        return 0
    ver = _q_one(conn, "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations")
    return int(ver["v"]) if ver else 0


def init_db(
    database: str | None = None,
    config: TiDBConfig | None = None,
    reset: bool = False,
) -> str:
    """
    Initialize TiDB schema idempotently using `database/tidb/schema.sql`.
    Refuses destructive `reset=True` unless explicitly handled in a test-only context.
    """
    if reset:
        raise SmartCanteenDBError(
            "VALIDATION_ERROR",
            "Destructive reset=True is disabled on TiDB; use a dedicated test database.",
        )
    from database.tidb.migrate_sqlite_to_tidb import apply_tidb_schema

    cfg = config or load_tidb_config(database_override=database)
    with managed_conn(database=cfg.database, config=cfg) as conn:
        apply_tidb_schema(conn, TIDB_SCHEMA_PATH)
    return cfg.database


def validate_schema_version(
    conn: pymysql.connections.Connection,
    expected_version: int = EXPECTED_SCHEMA_VERSION,
) -> int:
    """Verify the TiDB schema version matches `expected_version`."""
    current = get_schema_version(conn)
    if current != expected_version:
        raise SmartCanteenDBError(
            "SCHEMA_VERSION_MISMATCH",
            f"Expected schema version {expected_version}, found {current}.",
            {"expected": expected_version, "actual": current},
        )
    return current


def check_database_integrity(conn: pymysql.connections.Connection) -> dict[str, Any]:
    """Run TiDB foreign-key, schema-object, and health checks."""
    health = check_tidb_health(conn)
    db_name = health["database"]
    fk_violations: list[dict[str, Any]] = []
    fk_edges = _q_all(
        conn,
        """
        SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
        FROM information_schema.KEY_COLUMN_USAGE
        WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL
        """,
        (db_name,),
    )
    for fk in fk_edges:
        t = fk["TABLE_NAME"]
        c = fk["COLUMN_NAME"]
        rt = fk["REFERENCED_TABLE_NAME"]
        rc = fk["REFERENCED_COLUMN_NAME"]
        cnt_row = _q_one(
            conn,
            f"SELECT COUNT(*) AS cnt FROM `{t}` ch LEFT JOIN `{rt}` p ON ch.`{c}` = p.`{rc}` "
            f"WHERE ch.`{c}` IS NOT NULL AND p.`{rc}` IS NULL",
        )
        if cnt_row and int(cnt_row["cnt"]) > 0:
            fk_violations.append({**fk, "orphan_count": int(cnt_row["cnt"])})

    ver = get_schema_version(conn)
    ok = bool(health["ok"]) and bool(health["foreign_keys_enabled"]) and len(fk_violations) == 0 and ver >= 1
    return {
        "ok": ok,
        "integrity_check": ["ok"] if ok else ["integrity_or_fk_error"],
        "foreign_key_violations": fk_violations,
        "journal_mode": "tidb-innodb",
        "foreign_keys_enabled": bool(health["foreign_keys_enabled"]),
        "schema_version": ver,
        "ssl_version": health["ssl_version"],
    }


def reconcile_slot_occupancy(conn: pymysql.connections.Connection) -> list[dict[str, Any]]:
    """Compare pickup_slots.booked against HELD/CONFIRMED/COLLECTED slot_reservations."""
    return _q_all(
        conn,
        """
        SELECT
            ps.id AS slot_id,
            ps.service_date,
            ps.lane,
            ps.capacity,
            ps.booked AS cached_booked,
            COALESCE(SUM(CASE WHEN sr.status IN ('HELD', 'CONFIRMED') THEN 1 ELSE 0 END), 0) AS held_confirmed_count,
            COALESCE(SUM(CASE WHEN sr.status = 'COLLECTED' THEN 1 ELSE 0 END), 0) AS collected_count,
            COALESCE(SUM(CASE WHEN sr.status IN ('HELD', 'CONFIRMED', 'COLLECTED') THEN 1 ELSE 0 END), 0) AS actual_booked
        FROM pickup_slots ps
        LEFT JOIN slot_reservations sr ON sr.slot_id = ps.id
        GROUP BY ps.id, ps.service_date, ps.lane, ps.capacity, ps.booked
        HAVING cached_booked <> actual_booked OR cached_booked < 0 OR cached_booked > ps.capacity
        """,
    )


def reconcile_inventory(conn: pymysql.connections.Connection) -> list[dict[str, Any]]:
    """Compare inventory.reserved against active RESERVED inventory_reservations."""
    return _q_all(
        conn,
        """
        SELECT
            inv.menu_item_id,
            inv.on_hand,
            inv.reserved AS cached_reserved,
            COALESCE(SUM(CASE WHEN ir.status = 'RESERVED' THEN ir.quantity ELSE 0 END), 0) AS actual_reserved
        FROM inventory inv
        LEFT JOIN inventory_reservations ir ON ir.menu_item_id = inv.menu_item_id
        GROUP BY inv.menu_item_id, inv.on_hand, inv.reserved
        HAVING cached_reserved <> actual_reserved OR inv.on_hand < 0 OR inv.reserved < 0 OR inv.reserved > inv.on_hand
        """,
    )


def reconcile_workload(conn: pymysql.connections.Connection) -> list[dict[str, Any]]:
    """Compare cached workload tables against active workload_reservations."""
    mismatches: list[dict[str, Any]] = []

    slot_st_rows = _q_all(
        conn,
        """
        SELECT
            ssw.slot_id,
            ssw.station_id,
            ssw.workload_sec AS cached_sec,
            ssw.capacity_sec,
            COALESCE(SUM(CASE WHEN wr.status IN ('RESERVED', 'CONFIRMED', 'CONSUMED') THEN wr.workload_sec ELSE 0 END), 0) AS actual_sec
        FROM slot_station_workload ssw
        LEFT JOIN workload_reservations wr ON wr.slot_id = ssw.slot_id AND wr.station_id = ssw.station_id
        GROUP BY ssw.slot_id, ssw.station_id, ssw.workload_sec, ssw.capacity_sec
        HAVING cached_sec <> actual_sec OR ssw.workload_sec < 0 OR ssw.workload_sec > ssw.capacity_sec
        """,
    )
    for r in slot_st_rows:
        mismatches.append({"scope": "slot_station_workload", **r})

    win_st_rows = _q_all(
        conn,
        """
        SELECT
            wsw.service_date,
            wsw.starts_at,
            wsw.station_id,
            wsw.workload_sec AS cached_sec,
            wsw.capacity_sec,
            (
                SELECT COALESCE(SUM(wr.workload_sec), 0)
                FROM workload_reservations wr
                JOIN pickup_slots ps ON ps.id = wr.slot_id
                WHERE ps.service_date = wsw.service_date
                  AND ps.starts_at = wsw.starts_at
                  AND wr.station_id = wsw.station_id
                  AND wr.status IN ('RESERVED', 'CONFIRMED', 'CONSUMED')
            ) AS actual_sec
        FROM window_station_workload wsw
        HAVING cached_sec <> actual_sec OR wsw.workload_sec < 0 OR wsw.workload_sec > wsw.capacity_sec
        """,
    )
    for r in win_st_rows:
        mismatches.append({"scope": "window_station_workload", **r})

    sw_rows = _q_all(
        conn,
        """
        SELECT
            sw.slot_id,
            sw.prep_workload_sec AS cached_prep,
            sw.counter_workload_sec AS cached_counter,
            COALESCE(SUM(CASE WHEN wr.status IN ('RESERVED', 'CONFIRMED', 'CONSUMED') THEN wr.workload_sec ELSE 0 END), 0) AS actual_prep,
            COALESCE(SUM(CASE WHEN wr.status IN ('RESERVED', 'CONFIRMED', 'CONSUMED') THEN wr.counter_workload_sec ELSE 0 END), 0) AS actual_counter
        FROM slot_workload sw
        LEFT JOIN workload_reservations wr ON wr.slot_id = sw.slot_id
        GROUP BY sw.slot_id, sw.prep_workload_sec, sw.counter_workload_sec
        HAVING cached_prep <> actual_prep OR cached_counter <> actual_counter
        """,
    )
    for r in sw_rows:
        mismatches.append({"scope": "slot_workload", **r})

    return mismatches


# ============================================================================
# INTERNAL AUDIT & RELEASE HELPERS
# ============================================================================


def _record_audit(
    conn: pymysql.connections.Connection,
    actor_id: int | None,
    action: str,
    entity: str,
    entity_id: str | int | None,
    before_obj: Any = None,
    after_obj: Any = None,
    now_utc: str | None = None,
) -> None:
    now = now_utc or utc_now_iso()
    _exec(
        conn,
        """
        INSERT INTO audit_logs (actor_id, action, entity, entity_id, before_json, after_json, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            actor_id,
            action,
            entity,
            str(entity_id) if entity_id is not None else None,
            json.dumps(before_obj, sort_keys=True) if before_obj is not None else None,
            json.dumps(after_obj, sort_keys=True) if after_obj is not None else None,
            now,
        ),
    )


def _release_order_inventory_in_txn(
    conn: pymysql.connections.Connection,
    order_id: int,
    movement_type: str,
    target_res_status: str,
    now: str,
    actor_id: int | None,
) -> None:
    rows = _q_all(
        conn,
        """
        SELECT id, menu_item_id, quantity
        FROM inventory_reservations
        WHERE order_id = %s AND status = 'RESERVED'
        ORDER BY menu_item_id
        FOR UPDATE
        """,
        (order_id,),
    )
    for row in rows:
        qty = int(row["quantity"])
        mid = int(row["menu_item_id"])
        _exec(
            conn,
            """
            UPDATE inventory
            SET reserved = reserved - %s, updated_at = %s
            WHERE menu_item_id = %s AND reserved >= %s
            """,
            (qty, now, mid, qty),
        )
        _exec(
            conn,
            "UPDATE inventory_reservations SET status = %s, updated_at = %s WHERE id = %s",
            (target_res_status, now, row["id"]),
        )
        _exec(
            conn,
            """
            INSERT INTO inventory_movements (
                menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
            )
            VALUES (%s, %s, %s, 'ORDER', %s, %s, %s, %s)
            """,
            (mid, movement_type, qty, order_id, f"Inventory {target_res_status.lower()}", actor_id, now),
        )


def _release_order_workload_in_txn(
    conn: pymysql.connections.Connection,
    order_id: int,
    target_status: str,
    now: str,
) -> None:
    rows = _q_all(
        conn,
        """
        SELECT wr.id, wr.slot_id, wr.station_id, wr.workload_sec, wr.counter_workload_sec,
               ps.service_date, ps.starts_at
        FROM workload_reservations wr
        JOIN pickup_slots ps ON ps.id = wr.slot_id
        WHERE wr.order_id = %s AND wr.status IN ('RESERVED', 'CONFIRMED')
        ORDER BY wr.station_id, wr.slot_id
        FOR UPDATE
        """,
        (order_id,),
    )
    for row in rows:
        sid = int(row["slot_id"])
        stid = int(row["station_id"])
        wsec = int(row["workload_sec"])
        csec = int(row["counter_workload_sec"])
        _exec(
            conn,
            """
            UPDATE slot_station_workload
            SET workload_sec = workload_sec - %s, updated_at = %s
            WHERE slot_id = %s AND station_id = %s AND workload_sec >= %s
            """,
            (wsec, now, sid, stid, wsec),
        )
        _exec(
            conn,
            """
            UPDATE window_station_workload
            SET workload_sec = workload_sec - %s, updated_at = %s
            WHERE service_date = %s AND starts_at = %s AND station_id = %s AND workload_sec >= %s
            """,
            (wsec, now, row["service_date"], row["starts_at"], stid, wsec),
        )
        _exec(
            conn,
            """
            UPDATE slot_workload
            SET prep_workload_sec = prep_workload_sec - %s,
                counter_workload_sec = counter_workload_sec - %s,
                updated_at = %s
            WHERE slot_id = %s AND prep_workload_sec >= %s AND counter_workload_sec >= %s
            """,
            (wsec, csec, now, sid, wsec, csec),
        )
        _exec(
            conn,
            "UPDATE workload_reservations SET status = %s, released_at = %s WHERE id = %s",
            (target_status, now, row["id"]),
        )


def _release_expired_holds_in_txn(conn: pymysql.connections.Connection, now: str) -> int:
    expired_slots = _q_all(
        conn,
        """
        SELECT sr.id, sr.order_id, sr.slot_id
        FROM slot_reservations sr
        WHERE sr.status = 'HELD' AND sr.expires_at <= %s
        ORDER BY sr.id
        FOR UPDATE
        """,
        (now,),
    )
    released_count = 0
    for sr in expired_slots:
        oid = int(sr["order_id"])
        sid = int(sr["slot_id"])
        rc, _ = _exec(
            conn,
            "UPDATE slot_reservations SET status = 'EXPIRED', updated_at = %s WHERE id = %s AND status = 'HELD'",
            (now, sr["id"]),
        )
        if rc == 0:
            continue
        _exec(
            conn,
            "UPDATE pickup_slots SET booked = booked - 1 WHERE id = %s AND booked > 0",
            (sid,),
        )
        _release_order_inventory_in_txn(conn, oid, "EXPIRE_RELEASE", "EXPIRED", now, None)
        _release_order_workload_in_txn(conn, oid, "EXPIRED", now)
        order_row = _q_one(conn, "SELECT status FROM orders WHERE id = %s FOR UPDATE", (oid,))
        if order_row and order_row["status"] == "SLOT_HELD":
            _exec(
                conn,
                "UPDATE orders SET status = 'CANCELLED', updated_at = %s WHERE id = %s",
                (now, oid),
            )
            _exec(
                conn,
                """
                INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
                VALUES (%s, 'SLOT_HELD', 'CANCELLED', NULL, 'Slot reservation expired', %s)
                """,
                (oid, now),
            )
        released_count += 1

    orphaned_inv = _q_all(
        conn,
        """
        SELECT ir.id, ir.order_id, ir.menu_item_id, ir.quantity
        FROM inventory_reservations ir
        JOIN orders o ON o.id = ir.order_id
        WHERE ir.status = 'RESERVED'
          AND ir.expires_at <= %s
          AND o.status = 'PLACED'
        ORDER BY ir.id
        FOR UPDATE
        """,
        (now,),
    )
    for ir in orphaned_inv:
        rc, _ = _exec(
            conn,
            "UPDATE inventory_reservations SET status = 'EXPIRED', updated_at = %s WHERE id = %s AND status = 'RESERVED'",
            (now, ir["id"]),
        )
        if rc == 0:
            continue
        _exec(
            conn,
            "UPDATE inventory SET reserved = reserved - %s, updated_at = %s WHERE menu_item_id = %s AND reserved >= %s",
            (ir["quantity"], now, ir["menu_item_id"], ir["quantity"]),
        )
        _exec(
            conn,
            """
            INSERT INTO inventory_movements (
                menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
            )
            VALUES (%s, 'EXPIRE_RELEASE', %s, 'ORDER', %s, 'Order hold expired', NULL, %s)
            """,
            (ir["menu_item_id"], ir["quantity"], ir["order_id"], now),
        )

    _exec(
        conn,
        "UPDATE rescue_offers SET status = 'EXPIRED' WHERE status = 'OPEN' AND (expires_at <= %s OR safe_until <= %s)",
        (now, now),
    )
    _exec(
        conn,
        "UPDATE ai_pending_actions SET status = 'EXPIRED' WHERE status = 'PENDING' AND expires_at <= %s",
        (now,),
    )
    return released_count


def cleanup_expired_reservations(
    conn: pymysql.connections.Connection,
    now_utc: str | None = None,
) -> int:
    """Expire and release all elapsed HELD slot holds, inventory holds, rescue offers, and AI actions."""
    now = now_utc or utc_now_iso()
    return _run_txn_with_retry(conn, lambda: _release_expired_holds_in_txn(conn, now))


# ============================================================================
# AUTHENTICATION, USERS, SESSIONS, PASSWORD RESETS & ROLE AUDITS
# ============================================================================


def get_user_by_id(conn: pymysql.connections.Connection, user_id: int) -> dict[str, Any] | None:
    return _q_one(
        conn,
        """
        SELECT u.id, u.email, u.name, u.role, u.is_active, u.email_verified,
               u.created_at, u.updated_at, u.last_login_at,
               COALESCE(ur.score, 100) AS reliability_score
        FROM users u
        LEFT JOIN user_reliability ur ON ur.user_id = u.id
        WHERE u.id = %s
        """,
        (user_id,),
    )


def get_user_by_email(
    conn: pymysql.connections.Connection,
    email: str,
    include_password_hash: bool = False,
) -> dict[str, Any] | None:
    cols = (
        "u.id, u.email, u.password_hash, u.name, u.role, u.is_active, u.email_verified, u.created_at, u.last_login_at"
        if include_password_hash
        else "u.id, u.email, u.name, u.role, u.is_active, u.email_verified, u.created_at, u.last_login_at"
    )
    return _q_one(
        conn,
        f"""
        SELECT {cols}, COALESCE(ur.score, 100) AS reliability_score
        FROM users u
        LEFT JOIN user_reliability ur ON ur.user_id = u.id
        WHERE u.email = %s
        """,
        (email.strip(),),
    )


def create_user(
    conn: pymysql.connections.Connection,
    email: str,
    password: str,
    name: str,
    role: str = "STUDENT",
    allow_privileged: bool = False,
    actor_id: int | None = None,
) -> dict[str, Any]:
    """Create a new user with bcrypt password hashing and reliability row."""
    if role not in ("STUDENT", "STAFF", "KITCHEN", "ADMIN"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid role: {role}")
    if role in ("ADMIN", "KITCHEN") and not allow_privileged:
        raise SmartCanteenDBError("FORBIDDEN", f"Cannot self-assign privileged role {role}.")
    clean_email = email.strip().lower()
    if len(clean_email) < 5 or "@" not in clean_email:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid email format.")
    if not name or not name.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "Name is required.")

    pw_hash = hash_password(password)
    now = utc_now_iso()

    def _op() -> int:
        try:
            _, uid = _exec(
                conn,
                """
                INSERT INTO users (email, password_hash, name, role, is_active, email_verified, created_at, updated_at)
                VALUES (%s, %s, %s, %s, 1, 0, %s, %s)
                """,
                (clean_email, pw_hash, name.strip(), role, now, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("VALIDATION_ERROR", "Email already registered.") from exc
            raise
        _exec(
            conn,
            "INSERT INTO user_reliability (user_id, score, updated_at) VALUES (%s, 100, %s)",
            (uid, now),
        )
        _record_audit(conn, actor_id, "CREATE_USER", "users", uid, None, {"email": clean_email, "role": role}, now)
        return uid

    uid = _run_txn_with_retry(conn, _op)
    return get_user_by_id(conn, uid)  # type: ignore[return-value]


def update_last_login(conn: pymysql.connections.Connection, user_id: int, now_utc: str | None = None) -> None:
    now = now_utc or utc_now_iso()
    _run_txn_with_retry(
        conn,
        lambda: _exec(conn, "UPDATE users SET last_login_at = %s, updated_at = %s WHERE id = %s", (now, now, user_id)),
    )


def create_user_session(
    conn: pymysql.connections.Connection,
    user_id: int,
    token_jti_hash: str,
    expires_at: str,
    user_agent: str | None = None,
    ip_address: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if not token_jti_hash or not token_jti_hash.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "token_jti_hash is required.")
    now = now_utc or utc_now_iso()
    if expires_at <= now:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Session expires_at must be in the future.")

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id, is_active FROM users WHERE id = %s", (user_id,))
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", "User not found.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Inactive user cannot create session.")
        try:
            _, sid = _exec(
                conn,
                """
                INSERT INTO user_sessions (user_id, token_jti_hash, expires_at, user_agent, ip_address, created_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (user_id, token_jti_hash.strip(), expires_at, user_agent, ip_address, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Session token JTI already exists.") from exc
            raise
        return {"session_id": sid, "user_id": user_id, "expires_at": expires_at, "created_at": now}

    return _run_txn_with_retry(conn, _op)


def get_user_session(
    conn: pymysql.connections.Connection,
    token_jti_hash: str,
    now_utc: str | None = None,
) -> dict[str, Any] | None:
    now = now_utc or utc_now_iso()
    d = _q_one(
        conn,
        """
        SELECT s.id, s.user_id, s.expires_at, s.revoked_at, s.user_agent, s.ip_address, s.created_at,
               u.role, u.is_active
        FROM user_sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_jti_hash = %s
        """,
        (token_jti_hash,),
    )
    if d is None:
        return None
    d["is_valid"] = d["revoked_at"] is None and d["expires_at"] > now and int(d["is_active"]) == 1
    return d


def revoke_user_session(
    conn: pymysql.connections.Connection,
    token_jti_hash: str,
    user_id: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        row = _q_one(
            conn,
            "SELECT id, user_id, revoked_at FROM user_sessions WHERE token_jti_hash = %s FOR UPDATE",
            (token_jti_hash,),
        )
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Session not found.")
        if user_id is not None and int(row["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot revoke another user's session.")
        if row["revoked_at"] is None:
            _exec(conn, "UPDATE user_sessions SET revoked_at = %s WHERE id = %s", (now, row["id"]))
        return {"session_id": int(row["id"]), "revoked_at": row["revoked_at"] or now}

    return _run_txn_with_retry(conn, _op)


def revoke_all_user_sessions(
    conn: pymysql.connections.Connection,
    user_id: int,
    now_utc: str | None = None,
) -> int:
    now = now_utc or utc_now_iso()
    return _run_txn_with_retry(
        conn,
        lambda: _exec(
            conn,
            "UPDATE user_sessions SET revoked_at = %s WHERE user_id = %s AND revoked_at IS NULL",
            (now, user_id),
        )[0],
    )


def cleanup_expired_sessions(conn: pymysql.connections.Connection, now_utc: str | None = None) -> int:
    now = now_utc or utc_now_iso()
    return _run_txn_with_retry(
        conn,
        lambda: _exec(
            conn,
            "DELETE FROM user_sessions WHERE expires_at <= %s OR (revoked_at IS NOT NULL AND revoked_at <= %s)",
            (now, now),
        )[0],
    )


def create_password_reset_token(
    conn: pymysql.connections.Connection,
    user_id: int,
    token_hash: str,
    expires_at: str,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if not token_hash or not token_hash.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "token_hash is required.")
    now = now_utc or utc_now_iso()
    if expires_at <= now:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Reset token expires_at must be in the future.")

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id, is_active FROM users WHERE id = %s", (user_id,))
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", "User not found.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Inactive user cannot reset password.")
        try:
            _, rid = _exec(
                conn,
                "INSERT INTO password_reset_tokens (user_id, token_hash, expires_at, created_at) VALUES (%s, %s, %s, %s)",
                (user_id, token_hash.strip(), expires_at, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Reset token hash already exists.") from exc
            raise
        return {"reset_id": rid, "user_id": user_id, "expires_at": expires_at, "created_at": now}

    return _run_txn_with_retry(conn, _op)


def validate_password_reset_token(
    conn: pymysql.connections.Connection,
    token_hash: str,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    row = _q_one(
        conn,
        """
        SELECT prt.id, prt.user_id, prt.expires_at, prt.used_at, u.is_active
        FROM password_reset_tokens prt
        JOIN users u ON u.id = prt.user_id
        WHERE prt.token_hash = %s
        """,
        (token_hash,),
    )
    if row is None:
        raise SmartCanteenDBError("UNAUTHORIZED", "Invalid password reset token.")
    if int(row["is_active"]) != 1:
        raise SmartCanteenDBError("FORBIDDEN", "Account is inactive.")
    if row["used_at"] is not None:
        raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Password reset token has already been used.")
    if row["expires_at"] <= now:
        raise SmartCanteenDBError("RESERVATION_EXPIRED", "Password reset token has expired.")
    return {"reset_id": int(row["id"]), "user_id": int(row["user_id"]), "expires_at": row["expires_at"], "valid": True}


def consume_password_reset_token(
    conn: pymysql.connections.Connection,
    token_hash: str,
    new_password_hash: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    if new_password_hash is not None and len(new_password_hash) < 20:
        raise SmartCanteenDBError("VALIDATION_ERROR", "new_password_hash must be a valid secure hash.")

    def _op() -> dict[str, Any]:
        row = _q_one(
            conn,
            """
            SELECT prt.id, prt.user_id, prt.expires_at, prt.used_at, u.is_active
            FROM password_reset_tokens prt
            JOIN users u ON u.id = prt.user_id
            WHERE prt.token_hash = %s
            FOR UPDATE
            """,
            (token_hash,),
        )
        if row is None:
            raise SmartCanteenDBError("UNAUTHORIZED", "Invalid password reset token.")
        if int(row["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Account is inactive.")
        if row["used_at"] is not None:
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Password reset token has already been used.")
        if row["expires_at"] <= now:
            raise SmartCanteenDBError("RESERVATION_EXPIRED", "Password reset token has expired.")

        rc, _ = _exec(
            conn,
            "UPDATE password_reset_tokens SET used_at = %s WHERE id = %s AND used_at IS NULL AND expires_at > %s",
            (now, row["id"], now),
        )
        if rc == 0:
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Password reset token could not be consumed.")
        uid = int(row["user_id"])
        if new_password_hash is not None:
            _exec(conn, "UPDATE users SET password_hash = %s, updated_at = %s WHERE id = %s", (new_password_hash, now, uid))
            _exec(conn, "UPDATE user_sessions SET revoked_at = %s WHERE user_id = %s AND revoked_at IS NULL", (now, uid))
        _record_audit(conn, uid, "PASSWORD_RESET_CONSUMED", "users", uid, None, {"reset_id": int(row["id"])}, now)
        return {"reset_id": int(row["id"]), "user_id": uid, "used_at": now}

    return _run_txn_with_retry(conn, _op)


def cleanup_expired_password_reset_tokens(conn: pymysql.connections.Connection, now_utc: str | None = None) -> int:
    now = now_utc or utc_now_iso()
    return _run_txn_with_retry(
        conn,
        lambda: _exec(
            conn,
            "DELETE FROM password_reset_tokens WHERE expires_at <= %s OR (used_at IS NOT NULL AND used_at <= %s)",
            (now, now),
        )[0],
    )


def change_user_role(
    conn: pymysql.connections.Connection,
    user_id: int,
    new_role: str,
    changed_by: int,
    reason: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if new_role not in ("STUDENT", "STAFF", "KITCHEN", "ADMIN"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid role: {new_role}")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (changed_by,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to change user roles.")
        target = _q_one(conn, "SELECT id, role FROM users WHERE id = %s FOR UPDATE", (user_id,))
        if target is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"User {user_id} not found.")
        old_role = target["role"]
        if old_role == new_role:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"User already has role {new_role}.")
        _exec(conn, "UPDATE users SET role = %s, updated_at = %s WHERE id = %s", (new_role, now, user_id))
        _, aid = _exec(
            conn,
            """
            INSERT INTO role_audit_history (user_id, old_role, new_role, changed_by, reason, created_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (user_id, old_role, new_role, changed_by, reason, now),
        )
        _record_audit(conn, changed_by, "CHANGE_USER_ROLE", "users", user_id, {"role": old_role}, {"role": new_role, "reason": reason}, now)
        return {"audit_id": aid, "user_id": user_id, "old_role": old_role, "new_role": new_role, "changed_by": changed_by}

    return _run_txn_with_retry(conn, _op)


def get_role_audit_history(
    conn: pymysql.connections.Connection,
    user_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if user_id is not None:
        return _q_all(
            conn,
            "SELECT * FROM role_audit_history WHERE user_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
            (user_id, int(limit)),
        )
    return _q_all(
        conn,
        "SELECT * FROM role_audit_history ORDER BY created_at DESC, id DESC LIMIT %s",
        (int(limit),),
    )


# ============================================================================
# MENU & INVENTORY MANAGEMENT
# ============================================================================


def get_menu_categories(conn: pymysql.connections.Connection, only_active: bool = True) -> list[dict[str, Any]]:
    where = "WHERE is_active = 1" if only_active else ""
    return _q_all(
        conn,
        f"SELECT id, name, description, is_active, display_order, created_at FROM menu_categories {where} ORDER BY display_order, name",
    )


def get_menu_item_details(conn: pymysql.connections.Connection, menu_item_id: int) -> dict[str, Any]:
    row = _q_one(
        conn,
        """
        SELECT mi.id, mi.category_id, mc.name AS category_name, mi.name, mi.description,
               mi.price_paise, mi.image_url, mi.prep_elapsed_sec, mi.cook_to_order,
               mi.max_hold_minutes, mi.is_available,
               COALESCE(inv.on_hand, 0) AS on_hand,
               COALESCE(inv.reserved, 0) AS reserved,
               COALESCE(inv.on_hand - inv.reserved, 0) AS available_qty
        FROM menu_items mi
        JOIN menu_categories mc ON mc.id = mi.category_id
        LEFT JOIN inventory inv ON inv.menu_item_id = mi.id
        WHERE mi.id = %s
        """,
        (menu_item_id,),
    )
    if row is None:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
    reqs = _q_all(
        conn,
        "SELECT station_name, workload_sec_per_unit, counter_workload_sec_per_order FROM menu_item_resource_requirements WHERE menu_item_id = %s",
        (menu_item_id,),
    )
    return {**row, "resources": reqs}


def get_menu_items(conn: pymysql.connections.Connection, only_available: bool = True) -> list[dict[str, Any]]:
    where = "WHERE mi.is_available = 1 AND mc.is_active = 1" if only_available else ""
    return _q_all(
        conn,
        f"""
        SELECT mi.id, mi.category_id, mc.name AS category_name, mi.name, mi.description,
               mi.price_paise, mi.image_url, mi.prep_elapsed_sec, mi.cook_to_order,
               mi.max_hold_minutes, mi.is_available,
               COALESCE(inv.on_hand, 0) AS on_hand,
               COALESCE(inv.reserved, 0) AS reserved,
               COALESCE(inv.on_hand - inv.reserved, 0) AS available_qty
        FROM menu_items mi
        JOIN menu_categories mc ON mc.id = mi.category_id
        LEFT JOIN inventory inv ON inv.menu_item_id = mi.id
        {where}
        ORDER BY mi.category_id, mi.name
        """,
    )


def get_inventory(conn: pymysql.connections.Connection, menu_item_id: int | None = None) -> list[dict[str, Any]]:
    if menu_item_id is not None:
        return _q_all(conn, "SELECT * FROM v_inventory_availability WHERE menu_item_id = %s", (menu_item_id,))
    return _q_all(conn, "SELECT * FROM v_inventory_availability ORDER BY category_name, item_name")


def adjust_inventory(
    conn: pymysql.connections.Connection,
    menu_item_id: int,
    delta_qty: int,
    actor_id: int,
    reason: str,
    movement_type: str = "ADJUSTMENT",
    now_utc: str | None = None,
) -> dict[str, Any]:
    if delta_qty == 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "delta_qty cannot be zero.")
    if movement_type not in ("RESTOCK", "ADJUSTMENT", "WASTE", "RESCUE_RETURN"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid adjustment movement_type: {movement_type}")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")

        before = _q_one(conn, "SELECT on_hand, reserved FROM inventory WHERE menu_item_id = %s FOR UPDATE", (menu_item_id,))
        if before is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Inventory missing for menu_item_id={menu_item_id}.")

        rc, _ = _exec(
            conn,
            """
            UPDATE inventory
            SET on_hand = on_hand + %s, updated_at = %s
            WHERE menu_item_id = %s AND (on_hand + %s) >= reserved AND (on_hand + %s) >= 0
            """,
            (delta_qty, now, menu_item_id, delta_qty, delta_qty),
        )
        if rc == 0:
            raise SmartCanteenDBError(
                "OUT_OF_STOCK",
                "Inventory adjustment would drop on_hand below reserved or zero.",
                {"on_hand": before["on_hand"], "reserved": before["reserved"], "delta_qty": delta_qty},
            )
        after = _q_one(conn, "SELECT on_hand, reserved FROM inventory WHERE menu_item_id = %s", (menu_item_id,))
        _exec(
            conn,
            """
            INSERT INTO inventory_movements (
                menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
            )
            VALUES (%s, %s, %s, 'ADMIN_ADJUSTMENT', %s, %s, %s, %s)
            """,
            (menu_item_id, movement_type, abs(delta_qty), actor_id, reason, actor_id, now),
        )
        _record_audit(conn, actor_id, "ADJUST_INVENTORY", "inventory", menu_item_id, before, after, now)
        return {"menu_item_id": menu_item_id, "on_hand": int(after["on_hand"]), "reserved": int(after["reserved"])}

    return _run_txn_with_retry(conn, _op)


def create_menu_item(
    conn: pymysql.connections.Connection,
    category_id: int,
    name: str,
    price_paise: int,
    prep_elapsed_sec: int,
    max_hold_minutes: int,
    actor_id: int,
    initial_on_hand: int = 0,
    cook_to_order: bool = False,
    description: str | None = None,
    image_url: str | None = None,
    station_requirements: Sequence[dict[str, Any]] | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if not name or not name.strip() or price_paise <= 0 or prep_elapsed_sec < 0 or max_hold_minutes <= 0 or initial_on_hand < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid menu item parameters.")
    now = now_utc or utc_now_iso()

    def _op() -> int:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")
        cat = _q_one(conn, "SELECT id FROM menu_categories WHERE id = %s", (category_id,))
        if cat is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Category {category_id} not found.")
        try:
            _, mid = _exec(
                conn,
                """
                INSERT INTO menu_items (
                    category_id, name, description, price_paise, image_url,
                    prep_elapsed_sec, cook_to_order, max_hold_minutes, is_available, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                """,
                (category_id, name.strip(), description, price_paise, image_url, prep_elapsed_sec, 1 if cook_to_order else 0, max_hold_minutes, now, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item '{name.strip()}' already exists.") from exc
            raise
        _exec(
            conn,
            "INSERT INTO inventory (menu_item_id, on_hand, reserved, updated_at) VALUES (%s, %s, 0, %s)",
            (mid, initial_on_hand, now),
        )
        if initial_on_hand > 0:
            _exec(
                conn,
                """
                INSERT INTO inventory_movements (
                    menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                )
                VALUES (%s, 'RESTOCK', %s, 'MENU_CREATE', %s, 'Initial item stock', %s, %s)
                """,
                (mid, initial_on_hand, mid, actor_id, now),
            )
        for req in station_requirements or []:
            w_unit = int(req["workload_sec_per_unit"])
            c_ord = int(req.get("counter_workload_sec_per_order", 0))
            if w_unit < 0 or c_ord < 0:
                raise SmartCanteenDBError("VALIDATION_ERROR", "Station workload parameters cannot be negative.")
            try:
                _exec(
                    conn,
                    """
                    INSERT INTO menu_item_resource_requirements (
                        menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order
                    )
                    VALUES (%s, %s, %s, %s)
                    """,
                    (mid, req["station_name"], w_unit, c_ord),
                )
            except pymysql.MySQLError as exc:
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid station requirement: {exc}") from exc
        _record_audit(conn, actor_id, "CREATE_MENU_ITEM", "menu_items", mid, None, {"name": name.strip(), "price_paise": price_paise}, now)
        return mid

    mid = _run_txn_with_retry(conn, _op)
    return get_menu_item_details(conn, mid)


def update_menu_item(
    conn: pymysql.connections.Connection,
    menu_item_id: int,
    actor_id: int,
    category_id: int | None = None,
    name: str | None = None,
    description: str | None = None,
    price_paise: int | None = None,
    image_url: str | None = None,
    prep_elapsed_sec: int | None = None,
    cook_to_order: bool | None = None,
    max_hold_minutes: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> None:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")
        before = _q_one(conn, "SELECT * FROM menu_items WHERE id = %s FOR UPDATE", (menu_item_id,))
        if before is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
        new_cat = category_id if category_id is not None else int(before["category_id"])
        new_name = name.strip() if name is not None else before["name"]
        new_desc = description if description is not None else before["description"]
        new_price = int(price_paise) if price_paise is not None else int(before["price_paise"])
        new_img = image_url if image_url is not None else before["image_url"]
        new_prep = int(prep_elapsed_sec) if prep_elapsed_sec is not None else int(before["prep_elapsed_sec"])
        new_cto = (1 if cook_to_order else 0) if cook_to_order is not None else int(before["cook_to_order"])
        new_hold = int(max_hold_minutes) if max_hold_minutes is not None else int(before["max_hold_minutes"])
        if not new_name or new_price <= 0 or new_prep < 0 or new_hold <= 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid menu item update values.")
        try:
            _exec(
                conn,
                """
                UPDATE menu_items
                SET category_id = %s, name = %s, description = %s, price_paise = %s, image_url = %s,
                    prep_elapsed_sec = %s, cook_to_order = %s, max_hold_minutes = %s, updated_at = %s
                WHERE id = %s
                """,
                (new_cat, new_name, new_desc, new_price, new_img, new_prep, new_cto, new_hold, now, menu_item_id),
            )
        except pymysql.MySQLError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu update failed: {exc}") from exc
        _record_audit(
            conn,
            actor_id,
            "UPDATE_MENU_ITEM",
            "menu_items",
            menu_item_id,
            {"price_paise": before["price_paise"], "name": before["name"]},
            {"price_paise": new_price, "name": new_name},
            now,
        )

    _run_txn_with_retry(conn, _op)
    return get_menu_item_details(conn, menu_item_id)


def set_menu_item_availability(
    conn: pymysql.connections.Connection,
    menu_item_id: int,
    is_available: bool,
    actor_id: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    flag = 1 if is_available else 0

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")
        before = _q_one(conn, "SELECT is_available FROM menu_items WHERE id = %s FOR UPDATE", (menu_item_id,))
        if before is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
        _exec(conn, "UPDATE menu_items SET is_available = %s, updated_at = %s WHERE id = %s", (flag, now, menu_item_id))
        _record_audit(conn, actor_id, "SET_MENU_AVAILABILITY", "menu_items", menu_item_id, {"is_available": before["is_available"]}, {"is_available": flag}, now)
        return {"menu_item_id": menu_item_id, "is_available": flag}

    return _run_txn_with_retry(conn, _op)


# ============================================================================
# ORDERS, PICKUP SLOTS, PAYMENTS & TOKENS
# ============================================================================


def create_order(
    conn: pymysql.connections.Connection,
    user_id: int,
    lane: str,
    items: Sequence[dict[str, int]],
    idempotency_key: str,
    hold_ttl_sec: int = 300,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
    pos_actor_id: int | None = None,
) -> dict[str, Any]:
    if lane not in ("STUDENT", "STAFF", "OFFLINE"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid lane: {lane}")
    if not items:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Order must contain at least one item.")
    if not idempotency_key or not idempotency_key.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "idempotency_key is required.")

    now = now_utc or utc_now_iso()
    expires_at = _add_seconds_iso(now, hold_ttl_sec)

    merged_qty: dict[int, int] = {}
    for entry in items:
        mid = int(entry["menu_item_id"])
        qty = int(entry["qty"])
        if qty <= 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Item quantity must be positive.")
        merged_qty[mid] = merged_qty.get(mid, 0) + qty

    def _replay_response(row: dict[str, Any]) -> dict[str, Any]:
        if int(row["user_id"]) != int(user_id):
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Idempotency key belongs to another user.")
        return {
            "order_id": int(row["id"]),
            "status": row["status"],
            "total_paise": int(row["total_paise"]),
            "lane": row["lane"],
            "idempotent_replay": True,
        }

    pre_existing = _q_one(
        conn,
        "SELECT id, user_id, lane, status, total_paise FROM orders WHERE idempotency_key = %s",
        (idempotency_key,),
    )
    if pre_existing is not None:
        return _replay_response(pre_existing)

    def _op() -> dict[str, Any]:
        existing = _q_one(
            conn,
            "SELECT id, user_id, lane, status, total_paise FROM orders WHERE idempotency_key = %s FOR UPDATE",
            (idempotency_key,),
        )
        if existing is not None:
            return _replay_response(existing)

        user = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (user_id,))
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", "User does not exist.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Inactive account cannot place orders.")

        effective_actor_id = user_id
        if pos_actor_id is not None:
            if lane != "OFFLINE":
                raise SmartCanteenDBError(
                    "FORBIDDEN",
                    "POS operator attribution is permitted only for OFFLINE lane orders.",
                    {"lane": lane},
                )
            pos_actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (pos_actor_id,))
            if pos_actor is None or int(pos_actor["is_active"]) != 1 or pos_actor["role"] not in POS_OPERATOR_ROLES:
                raise SmartCanteenDBError(
                    "FORBIDDEN",
                    "Active KITCHEN or ADMIN POS operator required for OFFLINE order attribution.",
                )
            effective_actor_id = int(pos_actor["id"])
        else:
            allowed_lanes = ROLE_ALLOWED_LANES.get(user["role"], set())
            if lane not in allowed_lanes:
                raise SmartCanteenDBError(
                    "FORBIDDEN",
                    f"User role {user['role']} is not permitted to order in {lane} lane.",
                    {"role": user["role"], "lane": lane},
                )

        sorted_mids = sorted(merged_qty)
        placeholders = ",".join("%s" for _ in sorted_mids)
        mi_rows = _q_all(
            conn,
            f"""
            SELECT id, name, price_paise, prep_elapsed_sec, cook_to_order, max_hold_minutes, is_available
            FROM menu_items
            WHERE id IN ({placeholders})
            """,
            sorted_mids,
        )
        mi_map = {int(r["id"]): r for r in mi_rows}

        req_rows = _q_all(
            conn,
            f"""
            SELECT menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order
            FROM menu_item_resource_requirements
            WHERE menu_item_id IN ({placeholders})
            ORDER BY menu_item_id, station_name
            """,
            sorted_mids,
        )
        req_map: dict[int, list[dict[str, Any]]] = {}
        for r in req_rows:
            req_map.setdefault(int(r["menu_item_id"]), []).append(
                {
                    "station_name": r["station_name"],
                    "workload_sec_per_unit": r["workload_sec_per_unit"],
                    "counter_workload_sec_per_order": r["counter_workload_sec_per_order"],
                }
            )

        resolved_items: list[dict[str, Any]] = []
        total_paise = 0

        for menu_item_id in sorted_mids:
            qty = merged_qty[menu_item_id]
            mi = mi_map.get(menu_item_id)
            if mi is None:
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
            if int(mi["is_available"]) != 1:
                raise SmartCanteenDBError("OUT_OF_STOCK", f"Menu item '{mi['name']}' is currently unavailable.")

            # Lock inventory row in deterministic sorted menu_item_id order to avoid deadlocks
            _q_one(conn, "SELECT menu_item_id FROM inventory WHERE menu_item_id = %s FOR UPDATE", (menu_item_id,))
            rc, _ = _exec(
                conn,
                """
                UPDATE inventory
                SET reserved = reserved + %s, updated_at = %s
                WHERE menu_item_id = %s AND (on_hand - reserved) >= %s
                """,
                (qty, now, menu_item_id, qty),
            )
            if rc == 0:
                raise SmartCanteenDBError(
                    "OUT_OF_STOCK",
                    f"Insufficient stock for '{mi['name']}'.",
                    {"menu_item_id": menu_item_id, "requested_qty": qty},
                )

            unit_price = int(mi["price_paise"])
            total_paise += unit_price * qty
            prep_snapshot = {
                "prep_elapsed_sec": int(mi["prep_elapsed_sec"]),
                "cook_to_order": bool(mi["cook_to_order"]),
                "max_hold_minutes": int(mi["max_hold_minutes"]),
                "resources": req_map.get(menu_item_id, []),
            }
            resolved_items.append(
                {
                    "menu_item_id": menu_item_id,
                    "item_name_snapshot": mi["name"],
                    "qty": qty,
                    "unit_price_paise": unit_price,
                    "preparation_snapshot_json": json.dumps(prep_snapshot, sort_keys=True),
                }
            )

        _, order_id = _exec(
            conn,
            """
            INSERT INTO orders (user_id, lane, status, total_paise, idempotency_key, created_at, updated_at)
            VALUES (%s, %s, 'PLACED', %s, %s, %s, %s)
            """,
            (user_id, lane, total_paise, idempotency_key, now, now),
        )

        for item in resolved_items:
            _exec(
                conn,
                """
                INSERT INTO order_items (
                    order_id, menu_item_id, item_name_snapshot, qty, unit_price_paise, preparation_snapshot_json, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    order_id,
                    item["menu_item_id"],
                    item["item_name_snapshot"],
                    item["qty"],
                    item["unit_price_paise"],
                    item["preparation_snapshot_json"],
                    now,
                ),
            )
            _exec(
                conn,
                """
                INSERT INTO inventory_reservations (
                    order_id, menu_item_id, quantity, status, expires_at, created_at, updated_at
                )
                VALUES (%s, %s, %s, 'RESERVED', %s, %s, %s)
                """,
                (order_id, item["menu_item_id"], item["qty"], expires_at, now, now),
            )
            _exec(
                conn,
                """
                INSERT INTO inventory_movements (
                    menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                )
                VALUES (%s, 'RESERVE', %s, 'ORDER', %s, 'Order stock reservation', %s, %s)
                """,
                (item["menu_item_id"], item["qty"], order_id, effective_actor_id, now),
            )

        _exec(
            conn,
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (%s, NULL, 'PLACED', %s, %s, %s)
            """,
            (
                order_id,
                effective_actor_id,
                "POS offline order created" if pos_actor_id is not None else "Order created",
                now,
            ),
        )
        if pos_actor_id is not None:
            _record_audit(
                conn,
                effective_actor_id,
                "POS_OFFLINE_ORDER",
                "orders",
                order_id,
                None,
                {"attributed_user_id": user_id, "lane": lane},
                now,
            )

        return {
            "order_id": order_id,
            "status": "PLACED",
            "total_paise": total_paise,
            "lane": lane,
            "idempotent_replay": False,
        }

    try:
        return _run_txn_with_retry(conn, _op, stats=retry_stats)
    except pymysql.MySQLError as exc:
        if _is_duplicate_entry(exc):
            committed = _q_one(
                conn,
                "SELECT id, user_id, lane, status, total_paise FROM orders WHERE idempotency_key = %s",
                (idempotency_key,),
            )
            if committed is not None:
                return _replay_response(committed)
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Idempotency key conflict.") from exc
        raise


def get_order(conn: pymysql.connections.Connection, order_id: int, user_id: int | None = None) -> dict[str, Any]:
    row = _q_one(conn, "SELECT * FROM orders WHERE id = %s", (order_id,))
    if row is None:
        raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
    if user_id is not None and int(row["user_id"]) != int(user_id):
        raise SmartCanteenDBError("FORBIDDEN", "Order belongs to another user.")
    items = _q_all(conn, "SELECT * FROM order_items WHERE order_id = %s ORDER BY id", (order_id,))
    history = _q_all(conn, "SELECT * FROM order_status_history WHERE order_id = %s ORDER BY created_at, id", (order_id,))
    return {**row, "items": items, "history": history}


def get_user_orders(conn: pymysql.connections.Connection, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    return _q_all(
        conn,
        """
        SELECT id, user_id, lane, status, total_paise, pickup_slot_id, booked_at, created_at, updated_at
        FROM orders
        WHERE user_id = %s
        ORDER BY created_at DESC
        LIMIT %s
        """,
        (user_id, int(limit)),
    )


def get_available_slots(
    conn: pymysql.connections.Connection,
    service_date: str,
    lane: str,
    include_exceptional: bool = False,
    now_utc: str | None = None,
) -> list[dict[str, Any]]:
    if lane not in ("STUDENT", "STAFF", "OFFLINE"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid lane: {lane}")
    now = now_utc or utc_now_iso()
    exc_clause = "" if include_exceptional else "AND is_exceptional_final = 0"
    return _q_all(
        conn,
        f"""
        SELECT id, service_date, lane, starts_at, ends_at, duration_min,
               capacity, booked, (capacity - booked) AS remaining, is_exceptional_final, status
        FROM pickup_slots
        WHERE service_date = %s
          AND lane = %s
          AND status = 'OPEN'
          AND booked < capacity
          AND ends_at > %s
          {exc_clause}
        ORDER BY starts_at
        """,
        (service_date, lane, now),
    )


def create_pickup_slot(
    conn: pymysql.connections.Connection,
    service_date: str,
    lane: str,
    starts_at: str,
    ends_at: str,
    duration_min: int,
    capacity: int,
    actor_id: int,
    is_exceptional_final: bool = False,
    status: str = "OPEN",
    now_utc: str | None = None,
) -> dict[str, Any]:
    if len(service_date) != 10 or lane not in ("STUDENT", "STAFF", "OFFLINE") or ends_at <= starts_at or duration_min <= 0 or capacity < 0 or status not in ("OPEN", "CLOSED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid pickup_slot parameters.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to create pickup slots.")
        try:
            _, sid = _exec(
                conn,
                """
                INSERT INTO pickup_slots (
                    service_date, lane, starts_at, ends_at, duration_min, capacity, booked, is_exceptional_final, status, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, %s)
                """,
                (service_date, lane, starts_at, ends_at, duration_min, capacity, 1 if is_exceptional_final else 0, status, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Pickup slot already exists for (service_date, lane, starts_at).") from exc
            raise
        _record_audit(conn, actor_id, "CREATE_PICKUP_SLOT", "pickup_slots", sid, None, {"service_date": service_date, "lane": lane, "capacity": capacity}, now)
        return {
            "slot_id": sid,
            "service_date": service_date,
            "lane": lane,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "capacity": capacity,
            "booked": 0,
            "is_exceptional_final": 1 if is_exceptional_final else 0,
            "status": status,
        }

    return _run_txn_with_retry(conn, _op)


def update_pickup_slot(
    conn: pymysql.connections.Connection,
    slot_id: int,
    actor_id: int,
    capacity: int | None = None,
    status: str | None = None,
    is_exceptional_final: bool | None = None,
) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to update pickup slots.")
        before = _q_one(conn, "SELECT * FROM pickup_slots WHERE id = %s FOR UPDATE", (slot_id,))
        if before is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Slot {slot_id} not found.")
        new_cap = int(capacity) if capacity is not None else int(before["capacity"])
        new_status = status if status is not None else before["status"]
        new_exc = (1 if is_exceptional_final else 0) if is_exceptional_final is not None else int(before["is_exceptional_final"])
        if new_status not in ("OPEN", "CLOSED") or new_cap < 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid slot capacity or status.")
        if new_cap < int(before["booked"]):
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Cannot reduce capacity ({new_cap}) below current booked count ({before['booked']}).")
        _exec(
            conn,
            "UPDATE pickup_slots SET capacity = %s, status = %s, is_exceptional_final = %s WHERE id = %s AND booked <= %s",
            (new_cap, new_status, new_exc, slot_id, new_cap),
        )
        _record_audit(conn, actor_id, "UPDATE_PICKUP_SLOT", "pickup_slots", slot_id, {"capacity": before["capacity"], "status": before["status"]}, {"capacity": new_cap, "status": new_status, "is_exceptional_final": new_exc})
        return {"slot_id": slot_id, "capacity": new_cap, "booked": int(before["booked"]), "status": new_status, "is_exceptional_final": new_exc}

    return _run_txn_with_retry(conn, _op)


def set_pickup_slot_status(
    conn: pymysql.connections.Connection,
    slot_id: int,
    status: str,
    actor_id: int,
) -> dict[str, Any]:
    return update_pickup_slot(conn, slot_id=slot_id, actor_id=actor_id, status=status)


def _get_lane_counter_capacity_sec(conn: pymysql.connections.Connection, lane: str, slot_duration_min: int) -> int:
    rows = _q_all(
        conn,
        "SELECT `key`, `value` FROM system_config WHERE `key` IN ('counters_student', 'counters_staff', 'counters_offline', 'counter_capacity_sec')",
    )
    cfg = {r["key"]: r["value"] for r in rows}
    counters_key = f"counters_{lane.lower()}"
    if counters_key in cfg:
        lane_cap = int(cfg[counters_key]) * int(slot_duration_min) * 60
        if "counter_capacity_sec" in cfg:
            return min(lane_cap, int(cfg["counter_capacity_sec"]))
        return lane_cap
    return int(cfg.get("counter_capacity_sec", "900"))


def reserve_pickup_slot(
    conn: pymysql.connections.Connection,
    order_id: int,
    user_id: int,
    slot_id: int,
    idempotency_key: str,
    hold_ttl_sec: int = 300,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    if not idempotency_key or not idempotency_key.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "idempotency_key is required.")
    now = now_utc or utc_now_iso()
    expires_at = _add_seconds_iso(now, hold_ttl_sec)

    def _replay_res(row: dict[str, Any]) -> dict[str, Any]:
        if int(row["order_id"]) != int(order_id) or int(row["slot_id"]) != int(slot_id):
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Idempotency key already used for a different order or slot.")
        return {
            "reservation_id": int(row["id"]),
            "order_id": int(row["order_id"]),
            "slot_id": int(row["slot_id"]),
            "status": row["status"],
            "expires_at": row["expires_at"],
            "idempotent_replay": True,
        }

    pre_res = _q_one(
        conn,
        "SELECT id, order_id, slot_id, status, expires_at FROM slot_reservations WHERE idempotency_key = %s",
        (idempotency_key,),
    )
    if pre_res is not None:
        return _replay_res(pre_res)

    def _op() -> dict[str, Any]:
        existing_res = _q_one(
            conn,
            "SELECT id, order_id, slot_id, status, expires_at FROM slot_reservations WHERE idempotency_key = %s FOR UPDATE",
            (idempotency_key,),
        )
        if existing_res is not None:
            return _replay_res(existing_res)

        has_expired = _q_one(
            conn,
            """
            SELECT 1 AS hit FROM slot_reservations WHERE status = 'HELD' AND expires_at <= %s
            UNION ALL
            SELECT 1 AS hit FROM inventory_reservations WHERE status = 'RESERVED' AND expires_at <= %s
            LIMIT 1
            """,
            (now, now),
        )
        if has_expired is not None:
            _release_expired_holds_in_txn(conn, now)

        order = _q_one(conn, "SELECT id, user_id, lane, status FROM orders WHERE id = %s FOR UPDATE", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(order["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Order belongs to a different user.")
        if order["status"] != "PLACED":
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Order in status {order['status']} cannot reserve a slot.",
                {"current_status": order["status"]},
            )

        slot = _q_one(
            conn,
            "SELECT id, service_date, lane, starts_at, ends_at, duration_min, capacity, booked, status FROM pickup_slots WHERE id = %s FOR UPDATE",
            (slot_id,),
        )
        if slot is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Pickup slot {slot_id} not found.")
        if slot["lane"] != order["lane"]:
            raise SmartCanteenDBError(
                "VALIDATION_ERROR",
                f"Slot lane {slot['lane']} does not match order lane {order['lane']}.",
            )
        if slot["status"] != "OPEN":
            raise SmartCanteenDBError("SLOT_FULL", "Pickup slot is closed.", {"slot_id": slot_id})
        if slot["ends_at"] <= now:
            raise SmartCanteenDBError("SLOT_FULL", "Pickup slot window has already ended.", {"slot_id": slot_id})

        rc, _ = _exec(
            conn,
            """
            UPDATE pickup_slots
            SET booked = booked + 1
            WHERE id = %s AND status = 'OPEN' AND booked < capacity
            """,
            (slot_id,),
        )
        if rc == 0:
            raise SmartCanteenDBError("SLOT_FULL", "Pickup slot has reached full capacity.", {"slot_id": slot_id})

        order_items = _q_all(
            conn,
            "SELECT id, menu_item_id, qty, preparation_snapshot_json FROM order_items WHERE order_id = %s ORDER BY menu_item_id",
            (order_id,),
        )
        if not order_items:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Order has no items.")

        station_loads: dict[str, int] = {}
        counter_load_total = 0

        for oi in order_items:
            mid = int(oi["menu_item_id"])
            qty = int(oi["qty"])
            inv_res = _q_one(
                conn,
                "SELECT id, status, expires_at FROM inventory_reservations WHERE order_id = %s AND menu_item_id = %s FOR UPDATE",
                (order_id, mid),
            )
            if inv_res is None:
                _q_one(conn, "SELECT menu_item_id FROM inventory WHERE menu_item_id = %s FOR UPDATE", (mid,))
                rc_inv, _ = _exec(
                    conn,
                    "UPDATE inventory SET reserved = reserved + %s, updated_at = %s WHERE menu_item_id = %s AND (on_hand - reserved) >= %s",
                    (qty, now, mid, qty),
                )
                if rc_inv == 0:
                    raise SmartCanteenDBError("OUT_OF_STOCK", "Insufficient inventory.", {"menu_item_id": mid})
                _exec(
                    conn,
                    """
                    INSERT INTO inventory_reservations (order_id, menu_item_id, quantity, status, expires_at, created_at, updated_at)
                    VALUES (%s, %s, %s, 'RESERVED', %s, %s, %s)
                    """,
                    (order_id, mid, qty, expires_at, now, now),
                )
                _exec(
                    conn,
                    """
                    INSERT INTO inventory_movements (menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at)
                    VALUES (%s, 'RESERVE', %s, 'ORDER', %s, 'Slot reservation stock hold', %s, %s)
                    """,
                    (mid, qty, order_id, user_id, now),
                )
            else:
                if inv_res["status"] != "RESERVED":
                    raise SmartCanteenDBError("OUT_OF_STOCK", "Inventory reservation is no longer active.")
                if inv_res["expires_at"] <= now:
                    raise SmartCanteenDBError("RESERVATION_EXPIRED", "Inventory hold expired.")
                _exec(
                    conn,
                    "UPDATE inventory_reservations SET expires_at = %s, updated_at = %s WHERE id = %s",
                    (expires_at, now, inv_res["id"]),
                )

            snap = json.loads(oi["preparation_snapshot_json"])
            for res in snap.get("resources", []):
                st_name = res["station_name"]
                w_per_unit = int(res["workload_sec_per_unit"])
                c_per_order = int(res.get("counter_workload_sec_per_order", 0))
                station_loads[st_name] = station_loads.get(st_name, 0) + w_per_unit * qty
                counter_load_total = max(counter_load_total, c_per_order)

        if counter_load_total == 0:
            cfg_key = f"handover_min_{order['lane'].lower()}"
            cfg_row = _q_one(conn, "SELECT `value` FROM system_config WHERE `key` = %s", (cfg_key,))
            handover_min = float(cfg_row["value"]) if cfg_row else 0.5
            counter_load_total = max(1, int(round(handover_min * 60)))

        counter_cap_sec = _get_lane_counter_capacity_sec(conn, order["lane"], int(slot["duration_min"]))

        _exec(
            conn,
            "INSERT IGNORE INTO slot_workload (slot_id, prep_workload_sec, counter_workload_sec, updated_at) VALUES (%s, 0, 0, %s)",
            (slot_id, now),
        )

        total_prep_load = 0
        station_rows_to_insert: list[tuple[int, int, int]] = []
        for idx, (st_name, load_sec) in enumerate(sorted(station_loads.items())):
            ks = _q_one(
                conn,
                "SELECT id, capacity_sec, is_available FROM kitchen_stations WHERE station_name = %s",
                (st_name,),
            )
            if ks is None or int(ks["is_available"]) != 1:
                raise SmartCanteenDBError(
                    "WORKLOAD_LIMIT_EXCEEDED",
                    f"Kitchen station {st_name} is unavailable.",
                    {"station_name": st_name},
                )
            st_id = int(ks["id"])
            st_cap = int(ks["capacity_sec"])

            _exec(
                conn,
                """
                INSERT IGNORE INTO window_station_workload (
                    service_date, starts_at, ends_at, station_id, workload_sec, capacity_sec, updated_at
                )
                VALUES (%s, %s, %s, %s, 0, %s, %s)
                """,
                (slot["service_date"], slot["starts_at"], slot["ends_at"], st_id, st_cap, now),
            )
            _q_one(
                conn,
                "SELECT id FROM window_station_workload WHERE service_date = %s AND starts_at = %s AND station_id = %s FOR UPDATE",
                (slot["service_date"], slot["starts_at"], st_id),
            )
            rc_win, _ = _exec(
                conn,
                """
                UPDATE window_station_workload
                SET workload_sec = workload_sec + %s, updated_at = %s
                WHERE service_date = %s AND starts_at = %s AND station_id = %s AND (workload_sec + %s) <= capacity_sec
                """,
                (load_sec, now, slot["service_date"], slot["starts_at"], st_id, load_sec),
            )
            if rc_win == 0:
                raise SmartCanteenDBError(
                    "WORKLOAD_LIMIT_EXCEEDED",
                    f"Shared physical station {st_name} workload capacity exceeded across lanes for window {slot['starts_at']}.",
                    {"station_name": st_name, "starts_at": slot["starts_at"], "requested_sec": load_sec},
                )

            _exec(
                conn,
                "INSERT IGNORE INTO slot_station_workload (slot_id, station_id, workload_sec, capacity_sec, updated_at) VALUES (%s, %s, 0, %s, %s)",
                (slot_id, st_id, st_cap, now),
            )
            rc_st, _ = _exec(
                conn,
                """
                UPDATE slot_station_workload
                SET workload_sec = workload_sec + %s, updated_at = %s
                WHERE slot_id = %s AND station_id = %s AND (workload_sec + %s) <= capacity_sec
                """,
                (load_sec, now, slot_id, st_id, load_sec),
            )
            if rc_st == 0:
                raise SmartCanteenDBError(
                    "WORKLOAD_LIMIT_EXCEEDED",
                    f"Station {st_name} workload capacity exceeded for slot {slot_id}.",
                    {"station_name": st_name, "slot_id": slot_id, "requested_sec": load_sec},
                )
            total_prep_load += load_sec
            c_part = counter_load_total if idx == 0 else 0
            station_rows_to_insert.append((st_id, load_sec, c_part))

        rc_sw, _ = _exec(
            conn,
            """
            UPDATE slot_workload
            SET prep_workload_sec = prep_workload_sec + %s,
                counter_workload_sec = counter_workload_sec + %s,
                updated_at = %s
            WHERE slot_id = %s AND (counter_workload_sec + %s) <= %s
            """,
            (total_prep_load, counter_load_total, now, slot_id, counter_load_total, counter_cap_sec),
        )
        if rc_sw == 0:
            raise SmartCanteenDBError(
                "WORKLOAD_LIMIT_EXCEEDED",
                f"Counter handover workload limit exceeded for slot {slot_id}.",
                {"slot_id": slot_id, "lane": order["lane"], "counter_capacity_sec": counter_cap_sec},
            )

        for st_id, wsec, csec in station_rows_to_insert:
            _exec(
                conn,
                """
                INSERT INTO workload_reservations (
                    order_id, slot_id, station_id, workload_sec, counter_workload_sec, status, created_at
                )
                VALUES (%s, %s, %s, %s, %s, 'RESERVED', %s)
                """,
                (order_id, slot_id, st_id, wsec, csec, now),
            )

        _, res_id = _exec(
            conn,
            """
            INSERT INTO slot_reservations (order_id, slot_id, status, expires_at, idempotency_key, created_at, updated_at)
            VALUES (%s, %s, 'HELD', %s, %s, %s, %s)
            """,
            (order_id, slot_id, expires_at, idempotency_key, now, now),
        )
        _exec(
            conn,
            "UPDATE orders SET status = 'SLOT_HELD', pickup_slot_id = %s, booked_at = %s, updated_at = %s WHERE id = %s",
            (slot_id, now, now, order_id),
        )
        _exec(
            conn,
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (%s, 'PLACED', 'SLOT_HELD', %s, 'Pickup slot held', %s)
            """,
            (order_id, user_id, now),
        )

        return {
            "reservation_id": res_id,
            "order_id": order_id,
            "slot_id": slot_id,
            "status": "HELD",
            "expires_at": expires_at,
            "idempotent_replay": False,
        }

    try:
        return _run_txn_with_retry(conn, _op, stats=retry_stats)
    except pymysql.MySQLError as exc:
        if _is_duplicate_entry(exc):
            committed = _q_one(
                conn,
                "SELECT id, order_id, slot_id, status, expires_at FROM slot_reservations WHERE idempotency_key = %s",
                (idempotency_key,),
            )
            if committed is not None:
                return _replay_res(committed)
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Order already has an active slot reservation.") from exc
        raise


def record_payment_failure(
    conn: pymysql.connections.Connection,
    order_id: int,
    user_id: int,
    idempotency_key: str,
    callback_ref: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        existing = _q_one(
            conn,
            "SELECT id, order_id, amount_paise, status FROM payments WHERE idempotency_key = %s FOR UPDATE",
            (idempotency_key,),
        )
        if existing is not None:
            if int(existing["order_id"]) != int(order_id):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Payment key belongs to another order.")
            return {
                "payment_id": int(existing["id"]),
                "order_id": order_id,
                "status": existing["status"],
                "idempotent_replay": True,
            }

        order = _q_one(conn, "SELECT id, user_id, status, total_paise FROM orders WHERE id = %s FOR UPDATE", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(order["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Order belongs to another user.")
        if order["status"] != "SLOT_HELD":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot record failure in status {order['status']}.")

        try:
            _, pid = _exec(
                conn,
                """
                INSERT INTO payments (
                    order_id, amount_paise, provider, status, idempotency_key, callback_ref, created_at, updated_at
                )
                VALUES (%s, %s, 'MOCK', 'FAILED', %s, %s, %s, %s)
                """,
                (order_id, order["total_paise"], idempotency_key, callback_ref, now, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError(
                    "IDEMPOTENCY_CONFLICT",
                    "Duplicate payment callback_ref or idempotency key.",
                    {"order_id": order_id},
                ) from exc
            raise
        return {"payment_id": pid, "order_id": order_id, "status": "FAILED", "idempotent_replay": False}

    return _run_txn_with_retry(conn, _op)


def confirm_payment(
    conn: pymysql.connections.Connection,
    order_id: int,
    user_id: int,
    idempotency_key: str,
    callback_ref: str | None = None,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    if not idempotency_key or not idempotency_key.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "idempotency_key is required.")
    now = now_utc or utc_now_iso()

    def _pay_replay(pay_row: dict[str, Any], conflict_msg: str) -> dict[str, Any]:
        if int(pay_row["order_id"]) != int(order_id):
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", conflict_msg)
        # Use FOR UPDATE when inside an active REPEATABLE-READ txn so token read is a current read
        in_txn = int(getattr(conn, "_smartcanteen_txn_depth", 0)) > 0
        tok_sql = "SELECT id, token_no, service_date, lane, status FROM tokens WHERE order_id = %s"
        if in_txn:
            tok_sql += " FOR UPDATE"
        tok = _q_one(conn, tok_sql, (order_id,))
        return {
            "payment_id": int(pay_row["id"]),
            "order_id": order_id,
            "amount_paise": int(pay_row["amount_paise"]),
            "status": pay_row["status"],
            "token_no": int(tok["token_no"]) if tok else None,
            "service_date": tok["service_date"] if tok else None,
            "lane": tok["lane"] if tok else None,
            "idempotent_replay": True,
        }

    pre_pay = _q_one(
        conn,
        "SELECT id, order_id, amount_paise, status FROM payments WHERE idempotency_key = %s",
        (idempotency_key,),
    )
    if pre_pay is not None:
        return _pay_replay(pre_pay, "Payment idempotency key used for a different order.")

    def _op() -> dict[str, Any]:
        if callback_ref is not None:
            existing_cb = _q_one(
                conn,
                "SELECT id, order_id, amount_paise, status FROM payments WHERE callback_ref = %s FOR UPDATE",
                (callback_ref,),
            )
            if existing_cb is not None:
                return _pay_replay(existing_cb, "callback_ref already used for a different order.")

        existing_pay = _q_one(
            conn,
            "SELECT id, order_id, amount_paise, status FROM payments WHERE idempotency_key = %s FOR UPDATE",
            (idempotency_key,),
        )
        if existing_pay is not None:
            return _pay_replay(existing_pay, "Payment idempotency key used for a different order.")

        row = _q_one(
            conn,
            """
            SELECT o.id, o.user_id, o.lane, o.status, o.total_paise, o.pickup_slot_id,
                   sr.id AS sr_id, sr.slot_id AS sr_slot_id, sr.status AS sr_status, sr.expires_at AS sr_expires_at,
                   ps.service_date AS slot_service_date, ps.lane AS slot_lane
            FROM orders o
            LEFT JOIN slot_reservations sr ON sr.order_id = o.id
            LEFT JOIN pickup_slots ps ON ps.id = sr.slot_id
            WHERE o.id = %s
            FOR UPDATE
            """,
            (order_id,),
        )
        if row is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(row["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Order belongs to another user.")
        if row["status"] != "SLOT_HELD":
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Order in status {row['status']} cannot confirm payment.",
                {"current_status": row["status"]},
            )
        if row["sr_id"] is None or row["sr_status"] != "HELD":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Active HELD slot reservation required.")
        if row["sr_expires_at"] <= now:
            raise SmartCanteenDBError("RESERVATION_EXPIRED", "Slot hold expired before payment.")

        _, payment_id = _exec(
            conn,
            """
            INSERT INTO payments (
                order_id, amount_paise, provider, status, idempotency_key, callback_ref, created_at, updated_at
            )
            VALUES (%s, %s, 'MOCK', 'SUCCEEDED', %s, %s, %s, %s)
            """,
            (order_id, row["total_paise"], idempotency_key, callback_ref, now, now),
        )

        _exec(conn, "UPDATE slot_reservations SET status = 'CONFIRMED', updated_at = %s WHERE id = %s", (now, row["sr_id"]))
        _exec(conn, "UPDATE workload_reservations SET status = 'CONFIRMED' WHERE order_id = %s AND status = 'RESERVED'", (order_id,))
        _exec(conn, "UPDATE orders SET status = 'CONFIRMED', updated_at = %s WHERE id = %s", (now, order_id))
        _exec(
            conn,
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (%s, 'SLOT_HELD', 'CONFIRMED', %s, 'Mock payment succeeded', %s)
            """,
            (order_id, user_id, now),
        )

        # Lock existing lane tokens for this date to serialize concurrent token numbering
        _q_all(
            conn,
            "SELECT token_no FROM tokens WHERE service_date = %s AND lane = %s ORDER BY token_no DESC LIMIT 1 FOR UPDATE",
            (row["slot_service_date"], row["slot_lane"]),
        )
        next_tok_row = _q_one(
            conn,
            "SELECT COALESCE(MAX(token_no), 0) + 1 AS next_no FROM tokens WHERE service_date = %s AND lane = %s",
            (row["slot_service_date"], row["slot_lane"]),
        )
        token_no = int(next_tok_row["next_no"])
        raw_qr, qr_hash = generate_qr_secret()

        _exec(
            conn,
            """
            INSERT INTO tokens (order_id, token_no, service_date, lane, qr_secret_hash, status, created_at)
            VALUES (%s, %s, %s, %s, %s, 'ACTIVE', %s)
            """,
            (order_id, token_no, row["slot_service_date"], row["slot_lane"], qr_hash, now),
        )

        _exec(
            conn,
            """
            INSERT INTO notifications (
                user_id, notification_type, title, message, reference_type, reference_id, created_at
            )
            VALUES (%s, 'ORDER_CONFIRMED', 'Order Confirmed', %s, 'ORDER', %s, %s)
            """,
            (
                user_id,
                f"Your {row['slot_lane']} token #{token_no} is confirmed for {row['slot_service_date']}.",
                order_id,
                now,
            ),
        )

        return {
            "payment_id": payment_id,
            "order_id": order_id,
            "amount_paise": int(row["total_paise"]),
            "status": "SUCCEEDED",
            "token_no": token_no,
            "service_date": row["slot_service_date"],
            "lane": row["slot_lane"],
            "qr_secret": raw_qr,
            "idempotent_replay": False,
        }

    try:
        return _run_txn_with_retry(
            conn,
            _op,
            stats=retry_stats,
            retry_on_dup_key=("uq_tokens_date_lane_no",),
        )
    except pymysql.MySQLError as exc:
        if _is_duplicate_entry(exc):
            committed_pay = _q_one(
                conn,
                "SELECT id, order_id, amount_paise, status FROM payments WHERE idempotency_key = %s",
                (idempotency_key,),
            )
            if committed_pay is not None:
                return _pay_replay(committed_pay, "Payment idempotency key used for a different order.")
            if callback_ref is not None:
                committed_cb = _q_one(
                    conn,
                    "SELECT id, order_id, amount_paise, status FROM payments WHERE callback_ref = %s",
                    (callback_ref,),
                )
                if committed_cb is not None:
                    return _pay_replay(committed_cb, "callback_ref already used for a different order.")
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Duplicate payment prevented for order.", {"order_id": order_id}) from exc
        raise


def cancel_order(
    conn: pymysql.connections.Connection,
    order_id: int,
    actor_id: int,
    reason: str = "Cancelled by user",
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        order = _q_one(
            conn,
            "SELECT id, user_id, status, pickup_slot_id, total_paise FROM orders WHERE id = %s FOR UPDATE",
            (order_id,),
        )
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")

        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active actor required.")
        if int(order["user_id"]) != int(actor_id) and actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Not authorized to cancel this order.")

        old_status = order["status"]
        if old_status not in ("PLACED", "SLOT_HELD", "CONFIRMED", "PREPARING"):
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Cannot cancel order in status {old_status}.",
                {"current_status": old_status},
            )

        _exec(conn, "UPDATE orders SET status = 'CANCELLED', updated_at = %s WHERE id = %s", (now, order_id))
        _exec(
            conn,
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (%s, %s, 'CANCELLED', %s, %s, %s)
            """,
            (order_id, old_status, actor_id, reason, now),
        )

        sr = _q_one(
            conn,
            "SELECT id, slot_id, status FROM slot_reservations WHERE order_id = %s AND status IN ('HELD', 'CONFIRMED') FOR UPDATE",
            (order_id,),
        )
        if sr is not None:
            _exec(conn, "UPDATE slot_reservations SET status = 'RELEASED', updated_at = %s WHERE id = %s", (now, sr["id"]))
            _exec(conn, "UPDATE pickup_slots SET booked = booked - 1 WHERE id = %s AND booked > 0", (sr["slot_id"],))

        _release_order_inventory_in_txn(conn, order_id, "RELEASE", "RELEASED", now, actor_id)
        _release_order_workload_in_txn(conn, order_id, "RELEASED", now)
        _exec(conn, "UPDATE tokens SET status = 'CANCELLED' WHERE order_id = %s AND status = 'ACTIVE'", (order_id,))

        refund_id = None
        pay = _q_one(
            conn,
            "SELECT id, amount_paise, status FROM payments WHERE order_id = %s AND status = 'SUCCEEDED' FOR UPDATE",
            (order_id,),
        )
        if pay is not None:
            # Enforce trg_refunds_amount_cap invariant in application layer
            ref_sum_row = _q_one(
                conn,
                "SELECT COALESCE(SUM(amount_paise), 0) AS total_ref FROM refunds WHERE payment_id = %s AND status <> 'FAILED'",
                (pay["id"],),
            )
            already_ref = int(ref_sum_row["total_ref"]) if ref_sum_row else 0
            if already_ref + int(pay["amount_paise"]) > int(pay["amount_paise"]):
                raise SmartCanteenDBError("VALIDATION_ERROR", "REFUND_EXCEEDS_PAYMENT")

            _, refund_id = _exec(
                conn,
                """
                INSERT INTO refunds (
                    payment_id, order_id, amount_paise, reason, status, idempotency_key, created_at, processed_at
                )
                VALUES (%s, %s, %s, %s, 'PROCESSED', %s, %s, %s)
                """,
                (pay["id"], order_id, pay["amount_paise"], reason[:255], f"cancel-refund-{order_id}", now, now),
            )
            _exec(conn, "UPDATE payments SET status = 'REFUNDED', updated_at = %s WHERE id = %s", (now, pay["id"]))
            _exec(
                conn,
                """
                INSERT INTO notifications (
                    user_id, notification_type, title, message, reference_type, reference_id, created_at
                )
                VALUES (%s, 'REFUND_UPDATE', 'Refund Processed', %s, 'ORDER', %s, %s)
                """,
                (
                    order["user_id"],
                    f"Order #{order_id} cancelled. Refund of {pay['amount_paise']} paise processed.",
                    order_id,
                    now,
                ),
            )

        _record_audit(
            conn,
            actor_id,
            "CANCEL_ORDER",
            "orders",
            order_id,
            {"status": old_status},
            {"status": "CANCELLED", "refund_id": refund_id},
            now,
        )
        return {"order_id": order_id, "from_status": old_status, "status": "CANCELLED", "refund_id": refund_id}

    return _run_txn_with_retry(conn, _op)


def verify_qr_token(conn: pymysql.connections.Connection, order_id: int, qr_secret: str) -> dict[str, Any]:
    tok = _q_one(
        conn,
        """
        SELECT t.id, t.order_id, t.token_no, t.service_date, t.lane, t.qr_secret_hash, t.status, o.status AS order_status
        FROM tokens t
        JOIN orders o ON o.id = t.order_id
        WHERE t.order_id = %s
        """,
        (order_id,),
    )
    if tok is None or tok["status"] != "ACTIVE" or not verify_qr_secret(qr_secret, tok["qr_secret_hash"]):
        raise SmartCanteenDBError("INVALID_QR_TOKEN", "Invalid or inactive QR token.")
    return {
        "order_id": int(tok["order_id"]),
        "token_no": int(tok["token_no"]),
        "service_date": tok["service_date"],
        "lane": tok["lane"],
        "order_status": tok["order_status"],
        "valid": True,
    }


def collect_order(
    conn: pymysql.connections.Connection,
    order_id: int,
    qr_secret: str,
    staff_actor_id: int,
    now_utc: str | None = None,
    source: str = "ONLINE",
) -> dict[str, Any]:
    if source not in ("ONLINE", "OFFLINE_SYNC"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid status history source: {source}")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        staff = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (staff_actor_id,))
        if staff is None or int(staff["is_active"]) != 1 or staff["role"] not in ("KITCHEN", "STAFF", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Authorized active staff/kitchen member required.")

        token = _q_one(conn, "SELECT id, token_no, qr_secret_hash, status FROM tokens WHERE order_id = %s FOR UPDATE", (order_id,))
        if token is None:
            raise SmartCanteenDBError("INVALID_QR_TOKEN", "Token not found for order.")
        if token["status"] != "ACTIVE":
            raise SmartCanteenDBError(
                "INVALID_QR_TOKEN",
                f"Token is already {token['status']} and cannot be collected.",
                {"token_status": token["status"]},
            )
        if not verify_qr_secret(qr_secret, token["qr_secret_hash"]):
            raise SmartCanteenDBError("INVALID_QR_TOKEN", "Invalid QR secret.")

        order = _q_one(conn, "SELECT id, user_id, status FROM orders WHERE id = %s FOR UPDATE", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if order["status"] != "READY":
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Order must be READY for collection, currently {order['status']}.",
                {"current_status": order["status"]},
            )

        _exec(conn, "UPDATE tokens SET status = 'COLLECTED', collected_by = %s, collected_at = %s WHERE id = %s", (staff_actor_id, now, token["id"]))
        _exec(conn, "UPDATE orders SET status = 'COLLECTED', updated_at = %s WHERE id = %s", (now, order_id))
        _exec(
            conn,
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, source, created_at)
            VALUES (%s, 'READY', 'COLLECTED', %s, 'Order collected via QR verification', %s, %s)
            """,
            (order_id, staff_actor_id, source, now),
        )

        inv_rows = _q_all(
            conn,
            "SELECT id, menu_item_id, quantity FROM inventory_reservations WHERE order_id = %s AND status = 'RESERVED' ORDER BY menu_item_id FOR UPDATE",
            (order_id,),
        )
        for ir in inv_rows:
            qty = int(ir["quantity"])
            mid = int(ir["menu_item_id"])
            rc, _ = _exec(
                conn,
                """
                UPDATE inventory
                SET on_hand = on_hand - %s, reserved = reserved - %s, updated_at = %s
                WHERE menu_item_id = %s AND on_hand >= %s AND reserved >= %s
                """,
                (qty, qty, now, mid, qty, qty),
            )
            if rc == 0:
                raise SmartCanteenDBError("OUT_OF_STOCK", "Inventory state inconsistent on collection.")
            _exec(conn, "UPDATE inventory_reservations SET status = 'CONSUMED', updated_at = %s WHERE id = %s", (now, ir["id"]))
            _exec(
                conn,
                """
                INSERT INTO inventory_movements (
                    menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                )
                VALUES (%s, 'CONSUME', %s, 'ORDER', %s, 'Order collected', %s, %s)
                """,
                (mid, qty, order_id, staff_actor_id, now),
            )

        _exec(conn, "UPDATE slot_reservations SET status = 'COLLECTED', updated_at = %s WHERE order_id = %s AND status = 'CONFIRMED'", (now, order_id))
        _exec(conn, "UPDATE workload_reservations SET status = 'CONSUMED' WHERE order_id = %s AND status IN ('RESERVED', 'CONFIRMED')", (order_id,))
        _exec(
            conn,
            """
            UPDATE station_assignments
            SET status = 'COMPLETED'
            WHERE order_item_id IN (SELECT id FROM order_items WHERE order_id = %s)
              AND status IN ('PENDING', 'IN_PROGRESS')
            """,
            (order_id,),
        )

        cfg_col = _q_one(conn, "SELECT `value` FROM system_config WHERE `key` = 'reliability.collected_delta'")
        col_delta = int(cfg_col["value"]) if cfg_col else 5
        rel_row = _q_one(conn, "SELECT score FROM user_reliability WHERE user_id = %s FOR UPDATE", (order["user_id"],))
        if rel_row is not None:
            old_score = int(rel_row["score"])
            new_score = max(0, min(100, old_score + col_delta))
            _exec(conn, "UPDATE user_reliability SET score = %s, updated_at = %s WHERE user_id = %s", (new_score, now, order["user_id"]))
            _exec(
                conn,
                "INSERT INTO reliability_events (user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at) "
                "VALUES (%s, %s, 'COLLECTED', %s, %s, 'Order collected via QR', %s, %s)",
                (order["user_id"], order_id, new_score - old_score, new_score, staff_actor_id, now),
            )

        return {"order_id": order_id, "token_no": int(token["token_no"]), "status": "COLLECTED", "collected_at": now}

    return _run_txn_with_retry(conn, _op)


def mark_order_wasted(
    conn: pymysql.connections.Connection,
    order_id: int,
    actor_id: int,
    reason: str = "Food safety deadline exceeded",
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required to waste an order.")

        order = _q_one(conn, "SELECT id, status FROM orders WHERE id = %s FOR UPDATE", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        old_status = order["status"]
        if old_status not in ("READY", "NO_SHOW_FLAGGED"):
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot waste order in status {old_status}.")

        _exec(conn, "UPDATE orders SET status = 'WASTED', updated_at = %s WHERE id = %s", (now, order_id))
        _exec(
            conn,
            "INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at) VALUES (%s, %s, 'WASTED', %s, %s, %s)",
            (order_id, old_status, actor_id, reason, now),
        )
        _exec(conn, "UPDATE tokens SET status = 'EXPIRED' WHERE order_id = %s AND status = 'ACTIVE'", (order_id,))
        _exec(conn, "UPDATE no_show_records SET status = 'WASTED', resolution = %s WHERE order_id = %s AND status = 'FLAGGED'", (reason, order_id))

        inv_rows = _q_all(
            conn,
            "SELECT id, menu_item_id, quantity FROM inventory_reservations WHERE order_id = %s AND status = 'RESERVED' ORDER BY menu_item_id FOR UPDATE",
            (order_id,),
        )
        for ir in inv_rows:
            qty = int(ir["quantity"])
            mid = int(ir["menu_item_id"])
            _exec(
                conn,
                "UPDATE inventory SET on_hand = on_hand - %s, reserved = reserved - %s, updated_at = %s WHERE menu_item_id = %s AND on_hand >= %s AND reserved >= %s",
                (qty, qty, now, mid, qty, qty),
            )
            _exec(conn, "UPDATE inventory_reservations SET status = 'CONSUMED', updated_at = %s WHERE id = %s", (now, ir["id"]))
            _exec(
                conn,
                "INSERT INTO inventory_movements (menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at) VALUES (%s, 'WASTE', %s, 'ORDER', %s, %s, %s, %s)",
                (mid, qty, order_id, reason, actor_id, now),
            )
        _record_audit(conn, actor_id, "WASTE_ORDER", "orders", order_id, {"status": old_status}, {"status": "WASTED"}, now)
        return {"order_id": order_id, "status": "WASTED"}

    return _run_txn_with_retry(conn, _op)


# ============================================================================
# NO-SHOW, FOOD RESCUE & KITCHEN WORKFLOW
# ============================================================================


def process_no_show(
    conn: pymysql.connections.Connection,
    order_id: int,
    actor_id: int,
    reliability_penalty: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if reliability_penalty is not None and reliability_penalty > 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "reliability_penalty must be <= 0.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "STAFF", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Authorized staff/kitchen/admin required to process no-show.")

        order = _q_one(conn, "SELECT id, user_id, status, pickup_slot_id FROM orders WHERE id = %s FOR UPDATE", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if order["status"] != "READY":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Only READY orders can be flagged as no-show, got {order['status']}.")
        if order["pickup_slot_id"] is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Order has no pickup_slot_id.")

        slot = _q_one(conn, "SELECT ends_at FROM pickup_slots WHERE id = %s", (order["pickup_slot_id"],))
        cfg_grace = _q_one(conn, "SELECT `value` FROM system_config WHERE `key` = 'grace_min'")
        grace_min = int(cfg_grace["value"]) if cfg_grace else 10
        scheduled_pickup_at = slot["ends_at"]
        grace_deadline_at = _add_seconds_iso(scheduled_pickup_at, grace_min * 60)

        if now < grace_deadline_at:
            raise SmartCanteenDBError(
                "VALIDATION_ERROR",
                "Cannot mark order as no-show before grace deadline.",
                {"grace_deadline_at": grace_deadline_at, "now": now},
            )

        _exec(conn, "UPDATE orders SET status = 'NO_SHOW_FLAGGED', updated_at = %s WHERE id = %s", (now, order_id))
        _exec(
            conn,
            "INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at) VALUES (%s, 'READY', 'NO_SHOW_FLAGGED', %s, 'No-show after grace period', %s)",
            (order_id, actor_id, now),
        )
        _exec(conn, "UPDATE tokens SET status = 'EXPIRED' WHERE order_id = %s AND status = 'ACTIVE'", (order_id,))
        if reliability_penalty is None:
            cfg_pen = _q_one(conn, "SELECT `value` FROM system_config WHERE `key` = 'reliability.no_show_delta'")
            eff_penalty = int(cfg_pen["value"]) if cfg_pen else -15
        else:
            eff_penalty = int(reliability_penalty)
        _, no_show_id = _exec(
            conn,
            """
            INSERT INTO no_show_records (
                order_id, user_id, scheduled_pickup_at, grace_deadline_at, detected_at,
                status, reliability_impact, resolution, created_at
            )
            VALUES (%s, %s, %s, %s, %s, 'FLAGGED', %s, 'Pending rescue or waste', %s)
            """,
            (order_id, order["user_id"], scheduled_pickup_at, grace_deadline_at, now, eff_penalty, now),
        )
        rel_ns = _q_one(conn, "SELECT score FROM user_reliability WHERE user_id = %s FOR UPDATE", (order["user_id"],))
        old_ns = int(rel_ns["score"]) if rel_ns else 100
        new_ns = max(0, min(100, old_ns + eff_penalty))
        _exec(conn, "UPDATE user_reliability SET score = %s, updated_at = %s WHERE user_id = %s", (new_ns, now, order["user_id"]))
        _exec(
            conn,
            "INSERT INTO reliability_events (user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at) "
            "VALUES (%s, %s, 'NO_SHOW', %s, %s, 'No-show after grace period', %s, %s)",
            (order["user_id"], order_id, new_ns - old_ns, new_ns, actor_id, now),
        )
        _exec(
            conn,
            "INSERT INTO notifications (user_id, notification_type, title, message, reference_type, reference_id, created_at) VALUES (%s, 'NO_SHOW_ALERT', 'Missed Pickup Window', %s, 'ORDER', %s, %s)",
            (order["user_id"], f"Order #{order_id} was marked as a no-show after the grace period.", order_id, now),
        )
        _record_audit(conn, actor_id, "NO_SHOW_FLAG", "orders", order_id, {"status": "READY"}, {"status": "NO_SHOW_FLAGGED"}, now)
        return {"no_show_id": no_show_id, "order_id": order_id, "grace_deadline_at": grace_deadline_at, "status": "FLAGGED"}

    return _run_txn_with_retry(conn, _op)


def create_rescue_offer(
    conn: pymysql.connections.Connection,
    order_item_id: int,
    price_paise: int,
    actor_id: int,
    expires_in_min: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if price_paise < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Rescue price cannot be negative.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required to create rescue offer.")

        row = _q_one(
            conn,
            """
            SELECT oi.id, oi.order_id, oi.item_name_snapshot, oi.qty,
                   o.status AS order_status, o.updated_at AS ready_ref_ts,
                   mi.max_hold_minutes
            FROM order_items oi
            JOIN orders o ON o.id = oi.order_id
            JOIN menu_items mi ON mi.id = oi.menu_item_id
            WHERE oi.id = %s
            FOR UPDATE
            """,
            (order_item_id,),
        )
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"order_item_id={order_item_id} not found.")
        if row["order_status"] not in ("NO_SHOW_FLAGGED", "READY"):
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Rescue offers require READY or NO_SHOW_FLAGGED order.")
        if int(row["qty"]) <= 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Order item quantity must be positive.")

        existing_active = _q_one(
            conn,
            "SELECT id, status FROM rescue_offers WHERE order_item_id = %s AND status IN ('OPEN', 'CLAIMED') LIMIT 1 FOR UPDATE",
            (order_item_id,),
        )
        if existing_active is not None:
            raise SmartCanteenDBError(
                "IDEMPOTENCY_CONFLICT",
                f"An active ({existing_active['status']}) rescue offer already exists for order_item_id={order_item_id}.",
                {"order_item_id": order_item_id, "existing_offer_id": int(existing_active["id"]), "existing_status": existing_active["status"]},
            )

        safe_until = _add_seconds_iso(row["ready_ref_ts"], int(row["max_hold_minutes"]) * 60)
        if safe_until <= now:
            raise SmartCanteenDBError("OFFER_EXPIRED", "Food-safety hold limit already exceeded.")

        if expires_in_min is not None:
            candidate_exp = _add_seconds_iso(now, int(expires_in_min) * 60)
            expires_at = min(candidate_exp, safe_until)
        else:
            expires_at = safe_until

        try:
            _, offer_id = _exec(
                conn,
                """
                INSERT INTO rescue_offers (
                    order_item_id, item_name, qty, price_paise, safe_until, expires_at, status, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'OPEN', %s)
                """,
                (order_item_id, row["item_name_snapshot"], row["qty"], price_paise, safe_until, expires_at, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError(
                    "IDEMPOTENCY_CONFLICT",
                    f"Duplicate active rescue offer prevented for order_item_id={order_item_id}.",
                    {"order_item_id": order_item_id},
                ) from exc
            raise
        _record_audit(conn, actor_id, "CREATE_RESCUE_OFFER", "rescue_offers", offer_id, None, {"order_item_id": order_item_id, "safe_until": safe_until, "price_paise": price_paise}, now)
        return {
            "offer_id": offer_id,
            "item_name": row["item_name_snapshot"],
            "price_paise": price_paise,
            "safe_until": safe_until,
            "expires_at": expires_at,
            "status": "OPEN",
        }

    return _run_txn_with_retry(conn, _op)


def list_open_rescue_offers(conn: pymysql.connections.Connection, now_utc: str | None = None) -> list[dict[str, Any]]:
    now = now_utc or utc_now_iso()
    return _q_all(
        conn,
        """
        SELECT id, order_item_id, item_name, qty, price_paise, safe_until, expires_at, status, created_at
        FROM rescue_offers
        WHERE status = 'OPEN' AND expires_at > %s AND safe_until > %s
        ORDER BY expires_at
        """,
        (now, now),
    )


def claim_rescue_offer(
    conn: pymysql.connections.Connection,
    offer_id: int,
    user_id: int,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id, is_active FROM users WHERE id = %s", (user_id,))
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required to claim rescue offer.")

        offer = _q_one(
            conn,
            """
            SELECT ro.id, ro.order_item_id, ro.status, ro.expires_at, ro.safe_until, ro.price_paise, ro.item_name,
                   oi.order_id
            FROM rescue_offers ro
            JOIN order_items oi ON oi.id = ro.order_item_id
            WHERE ro.id = %s
            FOR UPDATE
            """,
            (offer_id,),
        )
        if offer is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Rescue offer {offer_id} not found.")
        if offer["status"] == "CLAIMED":
            raise SmartCanteenDBError("OFFER_TAKEN", "Rescue offer has already been claimed.")
        if offer["status"] in ("EXPIRED", "WITHDRAWN"):
            raise SmartCanteenDBError("OFFER_EXPIRED", "Rescue offer is no longer open.")
        if now >= offer["expires_at"] or now >= offer["safe_until"]:
            raise SmartCanteenDBError(
                "OFFER_EXPIRED",
                "Rescue offer expired or passed food-safety deadline.",
                {"expires_at": offer["expires_at"], "safe_until": offer["safe_until"]},
            )

        rc, _ = _exec(
            conn,
            """
            UPDATE rescue_offers
            SET status = 'CLAIMED', claimed_by = %s
            WHERE id = %s AND status = 'OPEN' AND expires_at > %s AND safe_until > %s
            """,
            (user_id, offer_id, now, now),
        )
        if rc == 0:
            raise SmartCanteenDBError("OFFER_TAKEN", "Rescue offer was claimed concurrently.")

        _, claim_id = _exec(
            conn,
            "INSERT INTO rescue_claims (offer_id, user_id, claimed_at) VALUES (%s, %s, %s)",
            (offer_id, user_id, now),
        )
        _exec(
            conn,
            "UPDATE no_show_records SET status = 'RESCUED', resolution = %s WHERE order_id = %s AND status = 'FLAGGED'",
            (f"Rescued via offer #{offer_id}", offer["order_id"]),
        )
        _record_audit(conn, user_id, "CLAIM_RESCUE_OFFER", "rescue_offers", offer_id, {"status": "OPEN"}, {"status": "CLAIMED", "claimed_by": user_id}, now)
        _exec(
            conn,
            "INSERT INTO notifications (user_id, notification_type, title, message, reference_type, reference_id, created_at) VALUES (%s, 'RESCUE_OFFER', 'Rescue Offer Claimed', %s, 'RESCUE_OFFER', %s, %s)",
            (user_id, f"You claimed rescue offer '{offer['item_name']}'.", offer_id, now),
        )
        return {"claim_id": claim_id, "offer_id": offer_id, "user_id": user_id, "status": "CLAIMED", "claimed_at": now}

    return _run_txn_with_retry(conn, _op, stats=retry_stats)


def withdraw_rescue_offer(
    conn: pymysql.connections.Connection,
    offer_id: int,
    actor_id: int,
    reason: str = "Withdrawn by kitchen",
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        offer = _q_one(conn, "SELECT id, status FROM rescue_offers WHERE id = %s FOR UPDATE", (offer_id,))
        if offer is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Rescue offer {offer_id} not found.")
        if offer["status"] != "OPEN":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot withdraw offer in status {offer['status']}.")
        _exec(conn, "UPDATE rescue_offers SET status = 'WITHDRAWN' WHERE id = %s AND status = 'OPEN'", (offer_id,))
        _record_audit(conn, actor_id, "WITHDRAW_RESCUE_OFFER", "rescue_offers", offer_id, {"status": "OPEN"}, {"status": "WITHDRAWN", "reason": reason, "at": now}, now)
        return {"offer_id": offer_id, "status": "WITHDRAWN"}

    return _run_txn_with_retry(conn, _op)


def record_rescue_recovery_refund(
    conn: pymysql.connections.Connection,
    offer_id: int,
    actor_id: int,
    recovery_refund_paise: int,
    reason: str = "Food rescue resale recovery refund",
    now_utc: str | None = None,
) -> dict[str, Any]:
    if recovery_refund_paise <= 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "recovery_refund_paise must be positive.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        row = _q_one(
            conn,
            """
            SELECT ro.id, ro.status, oi.order_id, o.user_id AS original_user_id
            FROM rescue_offers ro
            JOIN order_items oi ON oi.id = ro.order_item_id
            JOIN orders o ON o.id = oi.order_id
            WHERE ro.id = %s
            """,
            (offer_id,),
        )
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Rescue offer {offer_id} not found.")
        if row["status"] != "CLAIMED":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Recovery refund requires a CLAIMED rescue offer.")

        pay = _q_one(
            conn,
            "SELECT id, amount_paise, status FROM payments WHERE order_id = %s AND status IN ('SUCCEEDED', 'PARTIALLY_REFUNDED') FOR UPDATE",
            (row["order_id"],),
        )
        if pay is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "No refundable payment found for source order.")

        idem_key = f"rescue-recovery-{offer_id}"
        existing_ref = _q_one(conn, "SELECT id, amount_paise FROM refunds WHERE idempotency_key = %s FOR UPDATE", (idem_key,))
        if existing_ref is not None:
            return {"refund_id": int(existing_ref["id"]), "offer_id": offer_id, "amount_paise": int(existing_ref["amount_paise"]), "idempotent_replay": True}

        # Enforce trg_refunds_amount_cap invariant in application layer
        ref_sum = _q_one(
            conn,
            "SELECT COALESCE(SUM(amount_paise), 0) AS total_ref FROM refunds WHERE payment_id = %s AND status <> 'FAILED'",
            (pay["id"],),
        )
        already_ref = int(ref_sum["total_ref"]) if ref_sum else 0
        if already_ref + recovery_refund_paise > int(pay["amount_paise"]):
            raise SmartCanteenDBError(
                "VALIDATION_ERROR",
                "REFUND_EXCEEDS_PAYMENT",
                {"payment_amount_paise": int(pay["amount_paise"]), "already_refunded_paise": already_ref, "requested_paise": recovery_refund_paise},
            )

        eff_reason = f"{reason} (offer #{offer_id})" if reason == "Food rescue resale recovery refund" else reason
        try:
            _, ref_id = _exec(
                conn,
                """
                INSERT INTO refunds (payment_id, order_id, amount_paise, reason, status, idempotency_key, created_at, processed_at)
                VALUES (%s, %s, %s, %s, 'PROCESSED', %s, %s, %s)
                """,
                (pay["id"], row["order_id"], recovery_refund_paise, eff_reason[:255], idem_key, now, now),
            )
        except pymysql.MySQLError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", str(exc)) from exc

        total_ref_row = _q_one(
            conn,
            "SELECT COALESCE(SUM(amount_paise), 0) AS total_ref FROM refunds WHERE payment_id = %s AND status = 'PROCESSED'",
            (pay["id"],),
        )
        total_ref = int(total_ref_row["total_ref"]) if total_ref_row else 0
        new_pay_status = "REFUNDED" if total_ref >= int(pay["amount_paise"]) else "PARTIALLY_REFUNDED"
        _exec(conn, "UPDATE payments SET status = %s, updated_at = %s WHERE id = %s", (new_pay_status, now, pay["id"]))
        _exec(
            conn,
            "UPDATE no_show_records SET resolution = %s WHERE order_id = %s",
            (f"Rescued via offer #{offer_id}; recovery refund {recovery_refund_paise} paise", row["order_id"]),
        )
        _exec(
            conn,
            "INSERT INTO notifications (user_id, notification_type, title, message, reference_type, reference_id, created_at) VALUES (%s, 'REFUND_UPDATE', 'Rescue Recovery Credit', %s, 'ORDER', %s, %s)",
            (row["original_user_id"], f"Order #{row['order_id']} rescued; {recovery_refund_paise} paise refunded.", row["order_id"], now),
        )
        _record_audit(conn, actor_id, "RESCUE_RECOVERY_REFUND", "refunds", ref_id, None, {"offer_id": offer_id, "amount_paise": recovery_refund_paise}, now)
        return {"refund_id": ref_id, "offer_id": offer_id, "order_id": int(row["order_id"]), "amount_paise": recovery_refund_paise, "idempotent_replay": False}

    return _run_txn_with_retry(conn, _op)


# ============================================================================
# GEMINI AI CONVERSATIONS & PENDING ACTIONS
# ============================================================================


def create_ai_conversation(
    conn: pymysql.connections.Connection,
    user_id: int,
    session_reference: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    sess_ref = session_reference or f"ai-{user_id}-{secrets.token_hex(8)}"

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id, is_active FROM users WHERE id = %s", (user_id,))
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required.")
        try:
            _, cid = _exec(
                conn,
                "INSERT INTO ai_conversations (user_id, session_reference, created_at, updated_at) VALUES (%s, %s, %s, %s)",
                (user_id, sess_ref, now, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "session_reference already exists.") from exc
            raise
        return {"conversation_id": cid, "user_id": user_id, "session_reference": sess_ref, "created_at": now}

    return _run_txn_with_retry(conn, _op)


def list_user_ai_conversations(conn: pymysql.connections.Connection, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    return _q_all(
        conn,
        "SELECT id, user_id, session_reference, created_at, updated_at FROM ai_conversations WHERE user_id = %s ORDER BY updated_at DESC LIMIT %s",
        (user_id, int(limit)),
    )


def append_ai_message(
    conn: pymysql.connections.Connection,
    conversation_id: int,
    user_id: int,
    sender_type: str,
    message: str,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if sender_type not in ("USER", "ASSISTANT", "SYSTEM"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid sender_type: {sender_type}")
    if not message or not message.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "Message cannot be empty.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        conv = _q_one(conn, "SELECT id, user_id FROM ai_conversations WHERE id = %s FOR UPDATE", (conversation_id,))
        if conv is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
        if int(conv["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot append to another user's AI conversation.")
        _, mid = _exec(
            conn,
            "INSERT INTO ai_messages (conversation_id, sender_type, message, created_at) VALUES (%s, %s, %s, %s)",
            (conversation_id, sender_type, message, now),
        )
        _exec(conn, "UPDATE ai_conversations SET updated_at = %s WHERE id = %s", (now, conversation_id))
        return {"message_id": mid, "conversation_id": conversation_id, "sender_type": sender_type, "created_at": now}

    return _run_txn_with_retry(conn, _op)


def get_ai_conversation(
    conn: pymysql.connections.Connection,
    conversation_id: int,
    user_id: int,
) -> dict[str, Any]:
    conv = _q_one(conn, "SELECT * FROM ai_conversations WHERE id = %s", (conversation_id,))
    if conv is None:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
    if int(conv["user_id"]) != int(user_id):
        raise SmartCanteenDBError("FORBIDDEN", "Cannot access another user's AI conversation.")
    msgs = _q_all(conn, "SELECT * FROM ai_messages WHERE conversation_id = %s ORDER BY created_at, id", (conversation_id,))
    return {**conv, "messages": msgs}


def create_ai_pending_action(
    conn: pymysql.connections.Connection,
    user_id: int,
    tool: str,
    args_dict: dict[str, Any],
    ttl_sec: int = 300,
    now_utc: str | None = None,
    conversation_id: int | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    expires_at = _add_seconds_iso(now, ttl_sec)

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id, is_active FROM users WHERE id = %s", (user_id,))
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required.")
        if conversation_id is not None:
            conv = _q_one(conn, "SELECT id, user_id FROM ai_conversations WHERE id = %s", (conversation_id,))
            if conv is None:
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
            if int(conv["user_id"]) != int(user_id):
                raise SmartCanteenDBError("FORBIDDEN", "Cannot attach pending action to another user's conversation.")
        _, paid = _exec(
            conn,
            """
            INSERT INTO ai_pending_actions (user_id, conversation_id, tool, args_json, status, expires_at, created_at)
            VALUES (%s, %s, %s, %s, 'PENDING', %s, %s)
            """,
            (user_id, conversation_id, tool, json.dumps(args_dict, sort_keys=True), expires_at, now),
        )
        return {
            "pending_action_id": paid,
            "user_id": user_id,
            "conversation_id": conversation_id,
            "tool": tool,
            "status": "PENDING",
            "expires_at": expires_at,
        }

    return _run_txn_with_retry(conn, _op)


def get_conversation_pending_actions(
    conn: pymysql.connections.Connection,
    conversation_id: int,
    user_id: int,
) -> list[dict[str, Any]]:
    conv = _q_one(conn, "SELECT id, user_id FROM ai_conversations WHERE id = %s", (conversation_id,))
    if conv is None:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
    if int(conv["user_id"]) != int(user_id):
        raise SmartCanteenDBError("FORBIDDEN", "Cannot access another user's conversation actions.")
    return _q_all(
        conn,
        """
        SELECT id, user_id, conversation_id, tool, args_json, status, expires_at, created_at, confirmed_at, executed_at
        FROM ai_pending_actions
        WHERE conversation_id = %s
        ORDER BY created_at DESC, id DESC
        """,
        (conversation_id,),
    )


def cancel_ai_pending_action(
    conn: pymysql.connections.Connection,
    pending_action_id: int,
    user_id: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        pa = _q_one(conn, "SELECT id, user_id, status FROM ai_pending_actions WHERE id = %s FOR UPDATE", (pending_action_id,))
        if pa is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Pending action not found.")
        if int(pa["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot cancel another user's AI action.")
        if pa["status"] != "PENDING":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Action already {pa['status']}.")
        _exec(conn, "UPDATE ai_pending_actions SET status = 'CANCELLED' WHERE id = %s", (pending_action_id,))
        _exec(
            conn,
            "INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at) VALUES (%s, 'CANCEL', 'DENIED', '{\"reason\":\"User cancelled\"}', %s)",
            (pending_action_id, now),
        )
        return {"pending_action_id": pending_action_id, "status": "CANCELLED"}

    return _run_txn_with_retry(conn, _op)


def confirm_and_execute_ai_action(
    conn: pymysql.connections.Connection,
    pending_action_id: int,
    user_id: int,
    executor_fn: Callable[[pymysql.connections.Connection, int, str, dict[str, Any]], dict[str, Any]],
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        pa = _q_one(
            conn,
            "SELECT id, user_id, tool, args_json, status, expires_at, executed_at FROM ai_pending_actions WHERE id = %s FOR UPDATE",
            (pending_action_id,),
        )
        if pa is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Pending action not found.")
        if int(pa["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Not authorized to confirm another user's AI action.", {"tool": pa["tool"]})
        if pa["status"] == "CANCELLED":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Cancelled AI action cannot be executed.")
        if pa["status"] == "CONFIRMED" or pa["executed_at"] is not None:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "AI action has already been executed.")
        if pa["status"] == "EXPIRED" or pa["expires_at"] <= now:
            _exec(conn, "UPDATE ai_pending_actions SET status = 'EXPIRED' WHERE id = %s", (pending_action_id,))
            _exec(
                conn,
                "INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at) VALUES (%s, %s, 'EXPIRED', '{\"error\":\"EXPIRED\"}', %s)",
                (pending_action_id, pa["tool"], now),
            )
            raise SmartCanteenDBError("RESERVATION_EXPIRED", "AI pending action has expired.")

        args = json.loads(pa["args_json"])
        result = executor_fn(conn, user_id, pa["tool"], args)

        rc, _ = _exec(
            conn,
            """
            UPDATE ai_pending_actions
            SET status = 'CONFIRMED', confirmed_at = %s, executed_at = %s
            WHERE id = %s AND status = 'PENDING' AND executed_at IS NULL
            """,
            (now, now, pending_action_id),
        )
        if rc == 0:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "AI action was already executed.")
        try:
            _exec(
                conn,
                "INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at) VALUES (%s, %s, 'SUCCESS', %s, %s)",
                (pending_action_id, pa["tool"], json.dumps(result, sort_keys=True), now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "AI action already logged as SUCCESS.") from exc
            raise
        _record_audit(conn, user_id, "EXECUTE_AI_ACTION", "ai_pending_actions", pending_action_id, None, result, now)
        return {"pending_action_id": pending_action_id, "status": "CONFIRMED", "result": result}

    try:
        return _run_txn_with_retry(conn, _op)
    except SmartCanteenDBError as exc:
        if exc.code == "FORBIDDEN" and "tool" in exc.details:
            def _log_denied() -> None:
                _exec(
                    conn,
                    "INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at) VALUES (%s, %s, 'DENIED', '{\"error\":\"FORBIDDEN\"}', %s)",
                    (pending_action_id, exc.details["tool"], now),
                )
            _run_txn_with_retry(conn, _log_denied)
        elif exc.code == "RESERVATION_EXPIRED":
            # Ensure EXPIRED status + log persist outside rolled-back transaction
            def _mark_expired() -> None:
                pa_chk = _q_one(conn, "SELECT tool, status FROM ai_pending_actions WHERE id = %s FOR UPDATE", (pending_action_id,))
                if pa_chk and pa_chk["status"] == "PENDING":
                    _exec(conn, "UPDATE ai_pending_actions SET status = 'EXPIRED' WHERE id = %s", (pending_action_id,))
                    _exec(
                        conn,
                        "INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at) VALUES (%s, %s, 'EXPIRED', '{\"error\":\"EXPIRED\"}', %s)",
                        (pending_action_id, pa_chk["tool"], now),
                    )
            _run_txn_with_retry(conn, _mark_expired)
        raise


# ============================================================================
# BITA SCHEDULING, CAMPUS PLANNER & SMART KITCHEN HELPERS
# ============================================================================


def save_bita_decision(
    conn: pymysql.connections.Connection,
    user_id: int,
    order_id: int,
    slack_min: float,
    base_priority: float,
    urgency_boost: float,
    reliability_adjustment: float,
    aging_adjustment: float,
    final_priority: float,
    feasible: bool,
    selected_slot_id: int | None,
    reasoning: str,
    candidate_slots: list[dict[str, Any]] | None = None,
    decided_at: str | None = None,
) -> dict[str, Any]:
    ts = decided_at or utc_now_iso()
    if not reasoning or not reasoning.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "BITA reasoning is required.")

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id FROM users WHERE id = %s", (user_id,))
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", f"User {user_id} not found.")
        order = _q_one(conn, "SELECT id, user_id FROM orders WHERE id = %s", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(order["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Order does not belong to user.")
        if selected_slot_id is not None:
            slot = _q_one(conn, "SELECT id FROM pickup_slots WHERE id = %s", (selected_slot_id,))
            if slot is None:
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Slot {selected_slot_id} not found.")

        rel_row = _q_one(conn, "SELECT score FROM user_reliability WHERE user_id = %s", (user_id,))
        rel_snap = int(rel_row["score"]) if rel_row else 100
        _, did = _exec(
            conn,
            """
            INSERT INTO bita_decision_logs (
                user_id, order_id, slack_min, base_priority, urgency_boost,
                reliability_adjustment, reliability_score_snapshot, aging_adjustment,
                final_priority, feasible, selected_slot_id, candidate_slots_json, reasoning, decided_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                user_id, order_id, float(slack_min), float(base_priority), float(urgency_boost),
                float(reliability_adjustment), rel_snap, float(aging_adjustment),
                float(final_priority), 1 if feasible else 0, selected_slot_id,
                json.dumps(candidate_slots, sort_keys=True) if candidate_slots is not None else None,
                reasoning.strip(), ts,
            ),
        )
        return {
            "decision_id": did,
            "user_id": user_id,
            "order_id": order_id,
            "final_priority": float(final_priority),
            "feasible": bool(feasible),
            "selected_slot_id": selected_slot_id,
            "reliability_score_snapshot": rel_snap,
            "decided_at": ts,
        }

    return _run_txn_with_retry(conn, _op)


def get_user_bita_decisions(conn: pymysql.connections.Connection, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    return _q_all(
        conn,
        """
        SELECT b.*, ps.service_date, ps.lane, ps.starts_at
        FROM bita_decision_logs b
        LEFT JOIN pickup_slots ps ON ps.id = b.selected_slot_id
        WHERE b.user_id = %s
        ORDER BY b.decided_at DESC, b.id DESC
        LIMIT %s
        """,
        (user_id, int(limit)),
    )


def get_slot_bita_decisions(conn: pymysql.connections.Connection, slot_id: int) -> list[dict[str, Any]]:
    return _q_all(
        conn,
        """
        SELECT b.*, u.name AS user_name, u.role AS user_role
        FROM bita_decision_logs b
        JOIN users u ON u.id = b.user_id
        WHERE b.selected_slot_id = %s
        ORDER BY b.final_priority DESC, b.decided_at ASC
        """,
        (slot_id,),
    )


def get_bita_admin_report(
    conn: pymysql.connections.Connection,
    service_date: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if service_date:
        return _q_all(
            conn,
            """
            SELECT b.*, ps.service_date, ps.lane, ps.starts_at
            FROM bita_decision_logs b
            LEFT JOIN pickup_slots ps ON ps.id = b.selected_slot_id
            WHERE ps.service_date = %s
            ORDER BY b.decided_at DESC
            LIMIT %s
            """,
            (service_date, int(limit)),
        )
    return _q_all(
        conn,
        """
        SELECT b.*, ps.service_date, ps.lane, ps.starts_at
        FROM bita_decision_logs b
        LEFT JOIN pickup_slots ps ON ps.id = b.selected_slot_id
        ORDER BY b.decided_at DESC
        LIMIT %s
        """,
        (int(limit),),
    )


def _validate_hhmm(value: str, field_name: str) -> str:
    try:
        datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"{field_name} must be HH:MM (24h), got '{value}'.") from exc
    return value


def create_timetable_entry(
    conn: pymysql.connections.Connection,
    user_id: int,
    day_of_week: int,
    course_code: str,
    starts_at_local: str,
    ends_at_local: str,
    building: str | None = None,
    now_utc: str | None = None,
    block_type: str = "CLASS",
    walk_minutes: int = 5,
) -> dict[str, Any]:
    if block_type not in ("CLASS", "BREAK"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid block_type: {block_type}")
    if walk_minutes < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "walk_minutes cannot be negative.")
    if day_of_week < 0 or day_of_week > 6:
        raise SmartCanteenDBError("VALIDATION_ERROR", "day_of_week must be between 0 (Mon) and 6 (Sun).")
    if not course_code or not course_code.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "course_code is required.")
    _validate_hhmm(starts_at_local, "starts_at_local")
    _validate_hhmm(ends_at_local, "ends_at_local")
    if ends_at_local <= starts_at_local:
        raise SmartCanteenDBError("VALIDATION_ERROR", "ends_at_local must be after starts_at_local.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id, is_active FROM users WHERE id = %s", (user_id,))
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required.")
        # Enforce trg_timetable_no_overlap_insert invariant with row locks
        overlap = _q_one(
            conn,
            """
            SELECT id FROM timetable_entries
            WHERE user_id = %s
              AND day_of_week = %s
              AND is_active = 1
              AND %s < ends_at_local
              AND %s > starts_at_local
            FOR UPDATE
            """,
            (user_id, day_of_week, starts_at_local, ends_at_local),
        )
        if overlap is not None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Timetable entry overlaps with an existing active class.")

        _, eid = _exec(
            conn,
            """
            INSERT INTO timetable_entries (
                user_id, day_of_week, course_code, starts_at_local, ends_at_local, building, is_active, block_type, walk_minutes, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s)
            """,
            (user_id, day_of_week, course_code.strip(), starts_at_local, ends_at_local, building, block_type, int(walk_minutes), now, now),
        )
        return {
            "entry_id": eid,
            "user_id": user_id,
            "day_of_week": day_of_week,
            "course_code": course_code.strip(),
            "starts_at_local": starts_at_local,
            "ends_at_local": ends_at_local,
            "building": building,
            "is_active": 1,
            "block_type": block_type,
            "walk_minutes": int(walk_minutes),
        }

    return _run_txn_with_retry(conn, _op)


def update_timetable_entry(
    conn: pymysql.connections.Connection,
    entry_id: int,
    user_id: int,
    course_code: str | None = None,
    day_of_week: int | None = None,
    starts_at_local: str | None = None,
    ends_at_local: str | None = None,
    building: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        existing = _q_one(conn, "SELECT * FROM timetable_entries WHERE id = %s FOR UPDATE", (entry_id,))
        if existing is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Timetable entry {entry_id} not found.")
        if int(existing["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot modify another user's timetable.")
        new_dow = int(day_of_week) if day_of_week is not None else int(existing["day_of_week"])
        new_code = course_code.strip() if course_code is not None else existing["course_code"]
        new_start = _validate_hhmm(starts_at_local, "starts_at_local") if starts_at_local is not None else existing["starts_at_local"]
        new_end = _validate_hhmm(ends_at_local, "ends_at_local") if ends_at_local is not None else existing["ends_at_local"]
        new_bldg = building if building is not None else existing["building"]
        if new_dow < 0 or new_dow > 6 or new_end <= new_start or not new_code:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid updated timetable fields.")

        if int(existing["is_active"]) == 1:
            overlap = _q_one(
                conn,
                """
                SELECT id FROM timetable_entries
                WHERE user_id = %s
                  AND day_of_week = %s
                  AND is_active = 1
                  AND id <> %s
                  AND %s < ends_at_local
                  AND %s > starts_at_local
                FOR UPDATE
                """,
                (user_id, new_dow, entry_id, new_start, new_end),
            )
            if overlap is not None:
                raise SmartCanteenDBError("VALIDATION_ERROR", "Updated timetable overlaps with an existing active class.")

        _exec(
            conn,
            """
            UPDATE timetable_entries
            SET day_of_week = %s, course_code = %s, starts_at_local = %s, ends_at_local = %s, building = %s, updated_at = %s
            WHERE id = %s
            """,
            (new_dow, new_code, new_start, new_end, new_bldg, now, entry_id),
        )
        return {
            "entry_id": entry_id,
            "user_id": user_id,
            "day_of_week": new_dow,
            "course_code": new_code,
            "starts_at_local": new_start,
            "ends_at_local": new_end,
            "building": new_bldg,
            "is_active": int(existing["is_active"]),
        }

    return _run_txn_with_retry(conn, _op)


def deactivate_timetable_entry(
    conn: pymysql.connections.Connection,
    entry_id: int,
    user_id: int,
    hard_delete: bool = False,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        existing = _q_one(conn, "SELECT id, user_id, is_active FROM timetable_entries WHERE id = %s FOR UPDATE", (entry_id,))
        if existing is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Timetable entry {entry_id} not found.")
        if int(existing["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot delete another user's timetable entry.")
        if hard_delete:
            _exec(conn, "DELETE FROM timetable_entries WHERE id = %s", (entry_id,))
            return {"entry_id": entry_id, "deleted": True}
        _exec(conn, "UPDATE timetable_entries SET is_active = 0, updated_at = %s WHERE id = %s", (now, entry_id))
        return {"entry_id": entry_id, "is_active": 0}

    return _run_txn_with_retry(conn, _op)


def get_user_timetable_for_date(
    conn: pymysql.connections.Connection,
    user_id: int,
    service_date: str,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    try:
        dow = datetime.strptime(service_date, "%Y-%m-%d").weekday()
    except ValueError as exc:
        raise SmartCanteenDBError("VALIDATION_ERROR", "service_date must be YYYY-MM-DD.") from exc
    active_filter = "" if include_inactive else "AND is_active = 1"
    return _q_all(
        conn,
        f"""
        SELECT id, user_id, day_of_week, course_code, starts_at_local, ends_at_local, building, is_active, block_type, walk_minutes, created_at, updated_at
        FROM timetable_entries
        WHERE user_id = %s AND day_of_week = %s {active_filter}
        ORDER BY starts_at_local
        """,
        (user_id, dow),
    )


def get_break_periods(
    conn: pymysql.connections.Connection,
    service_date: str,
    target_role: str | None = None,
) -> list[dict[str, Any]]:
    if target_role:
        return _q_all(
            conn,
            "SELECT id, name, service_date, starts_at, ends_at, target_role, created_at FROM break_periods WHERE service_date = %s AND target_role IN (%s, 'ALL') ORDER BY starts_at",
            (service_date, target_role),
        )
    return _q_all(
        conn,
        "SELECT id, name, service_date, starts_at, ends_at, target_role, created_at FROM break_periods WHERE service_date = %s ORDER BY starts_at",
        (service_date,),
    )


def get_scheduling_rules(conn: pymysql.connections.Connection, only_active: bool = True) -> list[dict[str, Any]]:
    where = "WHERE is_active = 1" if only_active else ""
    return _q_all(conn, f"SELECT id, rule_name, weight, parameters_json, is_active, updated_at FROM scheduling_rules {where} ORDER BY rule_name")


def create_station_assignments_for_order(
    conn: pymysql.connections.Connection,
    order_id: int,
    actor_id: int,
    now_utc: str | None = None,
) -> list[dict[str, Any]]:
    now = now_utc or utc_now_iso()

    def _op() -> list[dict[str, Any]]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN", "STAFF"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN, STAFF, or ADMIN required.")
        order = _q_one(conn, "SELECT id, status FROM orders WHERE id = %s", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if order["status"] not in ("CONFIRMED", "PREPARING"):
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot assign stations in status {order['status']}.")

        stations = {r["station_name"]: int(r["id"]) for r in _q_all(conn, "SELECT id, station_name FROM kitchen_stations")}
        oi_rows = _q_all(conn, "SELECT id, qty, preparation_snapshot_json FROM order_items WHERE order_id = %s", (order_id,))
        created: list[dict[str, Any]] = []
        for oi in oi_rows:
            snap = json.loads(oi["preparation_snapshot_json"])
            for res in snap.get("resources", []):
                st_id = stations.get(res["station_name"])
                if st_id is None:
                    continue
                assigned_sec = int(res["workload_sec_per_unit"]) * int(oi["qty"])
                rc, aid = _exec(
                    conn,
                    """
                    INSERT IGNORE INTO station_assignments (order_item_id, station_id, assigned_workload_sec, status, created_at)
                    VALUES (%s, %s, %s, 'PENDING', %s)
                    """,
                    (oi["id"], st_id, assigned_sec, now),
                )
                if rc > 0:
                    created.append({"assignment_id": aid, "order_item_id": int(oi["id"]), "station_id": st_id, "assigned_workload_sec": assigned_sec})
        return created

    return _run_txn_with_retry(conn, _op)


def create_preparation_batch(
    conn: pymysql.connections.Connection,
    station_name: str,
    slot_id: int,
    planned_start_at: str,
    planned_end_at: str,
    actor_id: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if planned_end_at < planned_start_at:
        raise SmartCanteenDBError("VALIDATION_ERROR", "planned_end_at must be >= planned_start_at.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        st = _q_one(conn, "SELECT id FROM kitchen_stations WHERE station_name = %s", (station_name,))
        if st is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Unknown station {station_name}.")
        slot = _q_one(conn, "SELECT id FROM pickup_slots WHERE id = %s", (slot_id,))
        if slot is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Slot {slot_id} not found.")
        _, bid = _exec(
            conn,
            "INSERT INTO preparation_batches (station_id, slot_id, status, planned_start_at, planned_end_at, created_at) VALUES (%s, %s, 'PLANNED', %s, %s, %s)",
            (st["id"], slot_id, planned_start_at, planned_end_at, now),
        )
        return {"batch_id": bid, "station_name": station_name, "slot_id": slot_id, "status": "PLANNED"}

    return _run_txn_with_retry(conn, _op)


def update_preparation_batch_status(
    conn: pymysql.connections.Connection,
    batch_id: int,
    status: str,
    actor_id: int,
) -> dict[str, Any]:
    if status not in ("PLANNED", "PREPARING", "READY", "COMPLETED", "CANCELLED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid batch status: {status}")

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        exists = _q_one(conn, "SELECT id FROM preparation_batches WHERE id = %s FOR UPDATE", (batch_id,))
        if exists is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Batch {batch_id} not found.")
        _exec(conn, "UPDATE preparation_batches SET status = %s WHERE id = %s", (status, batch_id))
        return {"batch_id": batch_id, "status": status}

    return _run_txn_with_retry(conn, _op)


def get_preparation_batches(
    conn: pymysql.connections.Connection,
    service_date: str | None = None,
    station_name: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if service_date:
        clauses.append("ps.service_date = %s")
        params.append(service_date)
    if station_name:
        clauses.append("ks.station_name = %s")
        params.append(station_name)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return _q_all(
        conn,
        f"""
        SELECT pb.id AS batch_id, ks.station_name, pb.slot_id, ps.service_date, ps.lane, ps.starts_at,
               pb.status, pb.planned_start_at, pb.planned_end_at, pb.created_at
        FROM preparation_batches pb
        JOIN kitchen_stations ks ON ks.id = pb.station_id
        JOIN pickup_slots ps ON ps.id = pb.slot_id
        {where}
        ORDER BY pb.planned_start_at, pb.id
        """,
        params,
    )


def get_orders_approaching_deadline(
    conn: pymysql.connections.Connection,
    horizon_minutes: int = 15,
    now_utc: str | None = None,
) -> list[dict[str, Any]]:
    now = now_utc or utc_now_iso()
    cutoff = _add_seconds_iso(now, int(horizon_minutes) * 60)
    return _q_all(
        conn,
        """
        SELECT o.id AS order_id, o.user_id, o.lane, o.status, ps.service_date, ps.starts_at, ps.ends_at
        FROM orders o
        JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
        WHERE o.status IN ('CONFIRMED', 'PREPARING', 'READY')
          AND ps.starts_at <= %s
          AND ps.ends_at >= %s
        ORDER BY ps.starts_at, o.id
        """,
        (cutoff, now),
    )


def update_order_status(
    conn: pymysql.connections.Connection,
    order_id: int,
    to_status: str,
    actor_id: int,
    reason: str = "Status updated",
    now_utc: str | None = None,
    source: str = "ONLINE",
) -> dict[str, Any]:
    if to_status not in ("PREPARING", "READY"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Use dedicated helpers for status {to_status}.")
    if source not in ("ONLINE", "OFFLINE_SYNC"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid status history source: {source}")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN", "STAFF"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN, STAFF, or ADMIN role required.")

        order = _q_one(conn, "SELECT id, user_id, status FROM orders WHERE id = %s FOR UPDATE", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        old_status = order["status"]
        if to_status not in ORDER_STATUS_TRANSITIONS.get(old_status, set()):
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Cannot transition order from {old_status} to {to_status}.",
                {"from_status": old_status, "to_status": to_status},
            )
        _exec(conn, "UPDATE orders SET status = %s, updated_at = %s WHERE id = %s", (to_status, now, order_id))
        _exec(
            conn,
            "INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, source, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (order_id, old_status, to_status, actor_id, reason, source, now),
        )
        if to_status == "READY":
            _exec(
                conn,
                "INSERT INTO notifications (user_id, notification_type, title, message, reference_type, reference_id, created_at) VALUES (%s, 'ORDER_READY', 'Order Ready for Pickup', %s, 'ORDER', %s, %s)",
                (order["user_id"], f"Order #{order_id} is ready at the counter.", order_id, now),
            )
        return {"order_id": order_id, "from_status": old_status, "status": to_status}

    return _run_txn_with_retry(conn, _op)


def get_kitchen_workload(conn: pymysql.connections.Connection, service_date: str) -> dict[str, Any]:
    shared = _q_all(conn, "SELECT * FROM v_shared_kitchen_workload WHERE service_date = %s ORDER BY starts_at, station_name", (service_date,))
    per_slot = _q_all(conn, "SELECT * FROM v_kitchen_workload WHERE service_date = %s ORDER BY starts_at, lane, station_name", (service_date,))
    return {"service_date": service_date, "shared_windows": shared, "per_slot": per_slot}


def get_preparation_queue(conn: pymysql.connections.Connection, service_date: str | None = None) -> list[dict[str, Any]]:
    if service_date:
        return _q_all(
            conn,
            """
            SELECT o.id AS order_id, o.lane, o.status, o.total_paise, ps.service_date, ps.starts_at, ps.ends_at
            FROM orders o
            JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
            WHERE ps.service_date = %s AND o.status IN ('CONFIRMED', 'PREPARING', 'READY')
            ORDER BY ps.starts_at, o.id
            """,
            (service_date,),
        )
    return _q_all(
        conn,
        """
        SELECT o.id AS order_id, o.lane, o.status, o.total_paise, ps.service_date, ps.starts_at, ps.ends_at
        FROM orders o
        LEFT JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
        WHERE o.status IN ('CONFIRMED', 'PREPARING', 'READY')
        ORDER BY ps.starts_at, o.id
        """,
    )


# ============================================================================
# NOTIFICATIONS, FEEDBACK, COMPLAINTS, CONFIG, AUDIT & ANALYTICS
# ============================================================================


def get_user_notifications(
    conn: pymysql.connections.Connection,
    user_id: int,
    unread_only: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    extra = "AND is_read = 0" if unread_only else ""
    return _q_all(
        conn,
        f"SELECT id, notification_type, title, message, reference_type, reference_id, is_read, created_at, read_at FROM notifications WHERE user_id = %s {extra} ORDER BY created_at DESC LIMIT %s",
        (user_id, int(limit)),
    )


def mark_notification_read(
    conn: pymysql.connections.Connection,
    notification_id: int,
    user_id: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        row = _q_one(conn, "SELECT id, user_id FROM notifications WHERE id = %s FOR UPDATE", (notification_id,))
        if row is None or int(row["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Notification not found for user.")
        _exec(conn, "UPDATE notifications SET is_read = 1, read_at = %s WHERE id = %s AND user_id = %s", (now, notification_id, user_id))
        return {"notification_id": notification_id, "is_read": 1, "read_at": now}

    return _run_txn_with_retry(conn, _op)


def submit_feedback(
    conn: pymysql.connections.Connection,
    user_id: int,
    order_id: int,
    rating: int,
    comments: str | None = None,
) -> dict[str, Any]:
    if rating < 1 or rating > 5:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Rating must be between 1 and 5.")
    now = utc_now_iso()

    def _op() -> dict[str, Any]:
        order = _q_one(conn, "SELECT user_id, status FROM orders WHERE id = %s", (order_id,))
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(order["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot rate another user's order.")
        try:
            _, fid = _exec(
                conn,
                "INSERT INTO feedback (user_id, order_id, rating, comments, created_at) VALUES (%s, %s, %s, %s, %s)",
                (user_id, order_id, rating, comments, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Feedback already submitted for order.") from exc
            raise
        return {"feedback_id": fid, "order_id": order_id, "rating": rating}

    return _run_txn_with_retry(conn, _op)


def create_complaint(
    conn: pymysql.connections.Connection,
    user_id: int,
    category: str,
    description: str,
    order_id: int | None = None,
) -> dict[str, Any]:
    valid_cats = ("FOOD_QUALITY", "DELAY", "WRONG_ITEM", "PAYMENT", "SLOT_ISSUE", "STAFF_BEHAVIOR", "OTHER")
    if category not in valid_cats:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid complaint category: {category}")
    if not description or not description.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "Description is required.")
    now = utc_now_iso()

    def _op() -> dict[str, Any]:
        if order_id is not None:
            order = _q_one(conn, "SELECT user_id FROM orders WHERE id = %s", (order_id,))
            if order is None:
                raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
            if int(order["user_id"]) != int(user_id):
                raise SmartCanteenDBError("FORBIDDEN", "Cannot file complaint on another user's order.")
        _, cid = _exec(
            conn,
            "INSERT INTO complaints (user_id, order_id, category, description, status, created_at, updated_at) VALUES (%s, %s, %s, %s, 'OPEN', %s, %s)",
            (user_id, order_id, category, description.strip(), now, now),
        )
        return {"complaint_id": cid, "status": "OPEN"}

    return _run_txn_with_retry(conn, _op)


def get_complaints(
    conn: pymysql.connections.Connection,
    user_id: int | None = None,
    status: str | None = None,
    assigned_admin_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        clauses.append("user_id = %s")
        params.append(user_id)
    if status is not None:
        clauses.append("status = %s")
        params.append(status)
    if assigned_admin_id is not None:
        clauses.append("assigned_admin_id = %s")
        params.append(assigned_admin_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    return _q_all(conn, f"SELECT * FROM complaints {where} ORDER BY created_at DESC, id DESC LIMIT %s", params)


def update_complaint_status(
    conn: pymysql.connections.Connection,
    complaint_id: int,
    new_status: str,
    admin_actor_id: int,
    assigned_admin_id: int | None = None,
    resolution: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if new_status not in ("OPEN", "IN_REVIEW", "RESOLVED", "DISMISSED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid complaint status: {new_status}")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (admin_actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to update complaints.")
        row = _q_one(conn, "SELECT * FROM complaints WHERE id = %s FOR UPDATE", (complaint_id,))
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Complaint {complaint_id} not found.")
        old_status = row["status"]
        if new_status != old_status and new_status not in COMPLAINT_STATUS_TRANSITIONS.get(old_status, set()):
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot transition complaint from {old_status} to {new_status}.", {"from_status": old_status, "to_status": new_status})
        if assigned_admin_id is not None:
            assignee = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (assigned_admin_id,))
            if assignee is None or int(assignee["is_active"]) != 1 or assignee["role"] != "ADMIN":
                raise SmartCanteenDBError("VALIDATION_ERROR", "assigned_admin_id must be an active ADMIN.")
        new_assignee = assigned_admin_id if assigned_admin_id is not None else row["assigned_admin_id"]
        new_res = resolution if resolution is not None else row["resolution"]
        _exec(
            conn,
            "UPDATE complaints SET status = %s, assigned_admin_id = %s, resolution = %s, updated_at = %s WHERE id = %s",
            (new_status, new_assignee, new_res, now, complaint_id),
        )
        _record_audit(
            conn,
            admin_actor_id,
            "UPDATE_COMPLAINT",
            "complaints",
            complaint_id,
            {"status": old_status, "assigned_admin_id": row["assigned_admin_id"]},
            {"status": new_status, "assigned_admin_id": new_assignee, "resolution": new_res},
            now,
        )
        return {"complaint_id": complaint_id, "from_status": old_status, "status": new_status, "assigned_admin_id": new_assignee, "resolution": new_res}

    return _run_txn_with_retry(conn, _op)


def _validate_system_config_value(key: str, value: str) -> None:
    """Enforce trg_system_config_validate_insert/update bounds in Python."""
    if key in _POSITIVE_INT_CONFIG_KEYS:
        if not re.fullmatch(r"[0-9]+", value) or int(value) <= 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"INVALID_SYSTEM_CONFIG_POSITIVE_INT for '{key}': {value!r}")
    elif key in _POSITIVE_REAL_CONFIG_KEYS:
        try:
            fval = float(value)
        except ValueError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"INVALID_SYSTEM_CONFIG_POSITIVE_REAL for '{key}': {value!r}") from exc
        if fval <= 0.0:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"INVALID_SYSTEM_CONFIG_POSITIVE_REAL for '{key}': {value!r}")
    elif key == "offline_pct":
        try:
            fval = float(value)
        except ValueError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"INVALID_SYSTEM_CONFIG_RATIO for '{key}': {value!r}") from exc
        if fval < 0.0 or fval > 1.0:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"INVALID_SYSTEM_CONFIG_RATIO for '{key}': {value!r}")


def get_system_config(conn: pymysql.connections.Connection, key: str | None = None) -> dict[str, Any]:
    if key is not None:
        row = _q_one(conn, "SELECT `key`, `value`, updated_by, updated_at FROM system_config WHERE `key` = %s", (key,))
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"System config key '{key}' not found.")
        return row
    rows = _q_all(conn, "SELECT `key`, `value` FROM system_config ORDER BY `key`")
    return {r["key"]: r["value"] for r in rows}


def upsert_system_config(
    conn: pymysql.connections.Connection,
    key: str,
    value: str,
    updated_by: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if not key or not key.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "Config key cannot be empty.")
    clean_key = key.strip()
    if any(tok in clean_key.lower() for tok in ("secret", "password", "api_key", "jwt", "token")):
        raise SmartCanteenDBError("FORBIDDEN", "Credentials and API secrets must not be stored in system_config.")
    str_val = str(value)
    _validate_system_config_value(clean_key, str_val)
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (updated_by,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to update system_config.")
        before = _q_one(conn, "SELECT `value` FROM system_config WHERE `key` = %s FOR UPDATE", (clean_key,))
        _exec(
            conn,
            """
            INSERT INTO system_config (`key`, `value`, updated_by, updated_at)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                `value` = VALUES(`value`),
                updated_by = VALUES(updated_by),
                updated_at = VALUES(updated_at)
            """,
            (clean_key, str_val, updated_by, now),
        )
        _record_audit(
            conn,
            updated_by,
            "UPSERT_SYSTEM_CONFIG",
            "system_config",
            clean_key,
            {"value": before["value"]} if before else None,
            {"value": str_val},
            now,
        )
        return {"key": clean_key, "value": str_val, "updated_by": updated_by, "updated_at": now}

    return _run_txn_with_retry(conn, _op)


def get_audit_history(
    conn: pymysql.connections.Connection,
    entity: str | None = None,
    entity_id: str | int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if entity is not None and entity_id is not None:
        return _q_all(
            conn,
            "SELECT * FROM audit_logs WHERE entity = %s AND entity_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
            (entity, str(entity_id), int(limit)),
        )
    return _q_all(conn, "SELECT * FROM audit_logs ORDER BY created_at DESC, id DESC LIMIT %s", (int(limit),))


def get_admin_analytics(
    conn: pymysql.connections.Connection,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    date_clauses: list[str] = []
    date_params: list[Any] = []
    if start_date:
        date_clauses.append("service_date >= %s")
        date_params.append(start_date)
    if end_date:
        date_clauses.append("service_date <= %s")
        date_params.append(end_date)
    svc_where = f"WHERE {' AND '.join(date_clauses)}" if date_clauses else ""

    return {
        "daily_orders": _q_all(conn, f"SELECT * FROM v_daily_orders {svc_where}", date_params),
        "revenue_summaries": _q_all(conn, f"SELECT * FROM v_revenue_summaries {svc_where}", date_params),
        "order_status_summaries": _q_all(conn, "SELECT * FROM v_order_status_summaries"),
        "lane_utilization": _q_all(conn, f"SELECT * FROM v_lane_utilization {svc_where}", date_params),
        "shared_kitchen_workload": _q_all(conn, f"SELECT * FROM v_shared_kitchen_workload {svc_where}", date_params),
        "food_rescue_performance": _q_all(conn, "SELECT * FROM v_food_rescue_performance"),
        "no_show_statistics": _q_all(conn, "SELECT * FROM v_no_show_statistics"),
        "simulation_comparisons": _q_all(conn, "SELECT * FROM v_simulation_comparisons"),
    }


# ============================================================================
# SCHEMA VERSION 8 MVP ALIGNMENT HELPERS
# ============================================================================


def check_reliability_policy(
    conn: pymysql.connections.Connection,
    user_id: int,
    requested_qty: int = 1,
    action: str = "ORDER",
    enforce: bool = False,
) -> dict[str, Any]:
    if action not in ("ORDER", "REFUND"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid policy action: {action}")
    if requested_qty < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "requested_qty cannot be negative.")
    user = _q_one(
        conn,
        "SELECT u.id, COALESCE(ur.score, 100) AS score FROM users u LEFT JOIN user_reliability ur ON ur.user_id = u.id WHERE u.id = %s",
        (user_id,),
    )
    if user is None:
        raise SmartCanteenDBError("UNAUTHORIZED", f"User {user_id} not found.")
    cfg_row = _q_one(conn, "SELECT `value` FROM system_config WHERE `key` = 'reliability.restriction_threshold'")
    threshold = int(cfg_row["value"]) if cfg_row else 60
    score = int(user["score"])
    restricted = score < threshold
    policy = {
        "user_id": user_id,
        "score": score,
        "threshold": threshold,
        "restricted": restricted,
        "max_items": 2 if restricted else None,
        "requires_full_prepay": restricted,
        "conditional_refund_eligible": not restricted,
    }
    if enforce and restricted and ((action == "ORDER" and requested_qty > 2) or action == "REFUND"):
        raise SmartCanteenDBError("RELIABILITY_RESTRICTION", f"Account reliability ({score}) is below threshold ({threshold}).", policy)
    return policy


def get_reliability_events(
    conn: pymysql.connections.Connection,
    user_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    return _q_all(
        conn,
        "SELECT id, user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at FROM reliability_events WHERE user_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
        (user_id, int(limit)),
    )


def adjust_user_reliability(
    conn: pymysql.connections.Connection,
    user_id: int,
    delta: int,
    reason: str,
    actor_id: int,
    order_id: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if not reason or not reason.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "reason is required.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to adjust reliability.")
        rel = _q_one(conn, "SELECT score FROM user_reliability WHERE user_id = %s FOR UPDATE", (user_id,))
        if rel is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"User reliability missing for user_id={user_id}.")
        old_score = int(rel["score"])
        new_score = max(0, min(100, old_score + int(delta)))
        applied = new_score - old_score
        _exec(conn, "UPDATE user_reliability SET score = %s, updated_at = %s WHERE user_id = %s", (new_score, now, user_id))
        _, eid = _exec(
            conn,
            "INSERT INTO reliability_events (user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at) VALUES (%s, %s, 'ADMIN_ADJUST', %s, %s, %s, %s, %s)",
            (user_id, order_id, applied, new_score, reason.strip(), actor_id, now),
        )
        _record_audit(conn, actor_id, "ADJUST_RELIABILITY", "user_reliability", user_id, {"score": old_score}, {"score": new_score, "delta": applied, "reason": reason.strip()}, now)
        return {"event_id": eid, "user_id": user_id, "old_score": old_score, "new_score": new_score, "delta": applied}

    return _run_txn_with_retry(conn, _op)


def _load_cart_view(conn: pymysql.connections.Connection, cart_id: int, user_id: int) -> dict[str, Any]:
    cart = _q_one(conn, "SELECT id, user_id, status, created_at, updated_at FROM carts WHERE id = %s", (cart_id,))
    items = _q_all(
        conn,
        "SELECT ci.id, ci.menu_item_id, mi.name AS item_name, mi.price_paise, mi.is_available, ci.qty, (mi.price_paise * ci.qty) AS line_total_paise FROM cart_items ci JOIN menu_items mi ON mi.id = ci.menu_item_id WHERE ci.cart_id = %s ORDER BY ci.id",
        (cart_id,),
    )
    return {
        "cart_id": int(cart["id"]),
        "user_id": user_id,
        "status": cart["status"],
        "items": items,
        "total_paise": sum(int(i["line_total_paise"]) for i in items),
        "updated_at": cart["updated_at"],
    }


def get_or_create_cart(conn: pymysql.connections.Connection, user_id: int, now_utc: str | None = None) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        user = _q_one(conn, "SELECT id, is_active FROM users WHERE id = %s", (user_id,))
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", f"User {user_id} not found.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Inactive account cannot use cart.")
        row = _q_one(conn, "SELECT id FROM carts WHERE user_id = %s AND status = 'ACTIVE' FOR UPDATE", (user_id,))
        if row is None:
            try:
                _, cart_id = _exec(
                    conn,
                    "INSERT INTO carts (user_id, status, created_at, updated_at) VALUES (%s, 'ACTIVE', %s, %s)",
                    (user_id, now, now),
                )
            except pymysql.MySQLError as exc:
                if _is_duplicate_entry(exc):
                    row2 = _q_one(conn, "SELECT id FROM carts WHERE user_id = %s AND status = 'ACTIVE'", (user_id,))
                    if row2 is not None:
                        return _load_cart_view(conn, int(row2["id"]), user_id)
                raise
        else:
            cart_id = int(row["id"])
        return _load_cart_view(conn, cart_id, user_id)

    return _run_txn_with_retry(conn, _op)


def upsert_cart_item(conn: pymysql.connections.Connection, user_id: int, menu_item_id: int, qty: int, now_utc: str | None = None) -> dict[str, Any]:
    if qty <= 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Cart item quantity must be positive.")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        cart = get_or_create_cart(conn, user_id, now_utc=now)
        cart_id = int(cart["cart_id"])
        mi = _q_one(conn, "SELECT id, is_available FROM menu_items WHERE id = %s", (menu_item_id,))
        if mi is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
        if int(mi["is_available"]) != 1:
            raise SmartCanteenDBError("OUT_OF_STOCK", f"Menu item {menu_item_id} is unavailable.")
        _exec(
            conn,
            "INSERT INTO cart_items (cart_id, menu_item_id, qty, created_at, updated_at) VALUES (%s, %s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE qty = VALUES(qty), updated_at = VALUES(updated_at)",
            (cart_id, menu_item_id, int(qty), now, now),
        )
        _exec(conn, "UPDATE carts SET updated_at = %s WHERE id = %s", (now, cart_id))
        return _load_cart_view(conn, cart_id, user_id)

    return _run_txn_with_retry(conn, _op)


def remove_cart_item(conn: pymysql.connections.Connection, user_id: int, menu_item_id: int, now_utc: str | None = None) -> dict[str, Any]:
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        cart = get_or_create_cart(conn, user_id, now_utc=now)
        cart_id = int(cart["cart_id"])
        _exec(conn, "DELETE FROM cart_items WHERE cart_id = %s AND menu_item_id = %s", (cart_id, menu_item_id))
        _exec(conn, "UPDATE carts SET updated_at = %s WHERE id = %s", (now, cart_id))
        return _load_cart_view(conn, cart_id, user_id)

    return _run_txn_with_retry(conn, _op)


def clear_cart(conn: pymysql.connections.Connection, user_id: int, mark_status: str = "ABANDONED", now_utc: str | None = None) -> dict[str, Any]:
    if mark_status not in ("CHECKED_OUT", "ABANDONED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid cart mark_status: {mark_status}")
    now = now_utc or utc_now_iso()

    def _op() -> dict[str, Any]:
        row = _q_one(conn, "SELECT id FROM carts WHERE user_id = %s AND status = 'ACTIVE' FOR UPDATE", (user_id,))
        if row is None:
            return {"cart_id": None, "user_id": user_id, "status": mark_status, "cleared": False}
        cart_id = int(row["id"])
        if mark_status == "ABANDONED":
            _exec(conn, "DELETE FROM cart_items WHERE cart_id = %s", (cart_id,))
        _exec(conn, "UPDATE carts SET status = %s, updated_at = %s WHERE id = %s", (mark_status, now, cart_id))
        return {"cart_id": cart_id, "user_id": user_id, "status": mark_status, "cleared": True}

    return _run_txn_with_retry(conn, _op)


def create_calendar_exception(
    conn: pymysql.connections.Connection,
    exception_type: str,
    title: str,
    date_from: str,
    date_to: str,
    actor_id: int,
    priority: int = 100,
    closed: bool = False,
    break_pattern: list[dict[str, Any]] | None = None,
    capacity_multiplier: float = 1.0,
    version: int = 1,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if exception_type not in ("HOLIDAY", "EXAM", "HALF_DAY", "EVENT", "SPECIAL", "CLOSURE"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid exception_type: {exception_type}")
    if not title or not title.strip() or len(date_from) != 10 or len(date_to) != 10 or date_to < date_from:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid calendar exception fields.")
    if capacity_multiplier < 0.0 or version < 1:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid capacity_multiplier or version.")
    now = now_utc or utc_now_iso()
    pattern_json = json.dumps(break_pattern, sort_keys=True) if break_pattern is not None else None

    def _op() -> dict[str, Any]:
        actor = _q_one(conn, "SELECT id, role, is_active FROM users WHERE id = %s", (actor_id,))
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to manage calendar exceptions.")
        _, exc_id = _exec(
            conn,
            "INSERT INTO calendar_exceptions (exception_type, title, date_from, date_to, priority, closed, break_pattern_json, capacity_multiplier, version, is_active, created_by, created_at, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s)",
            (exception_type, title.strip(), date_from, date_to, int(priority), 1 if closed else 0, pattern_json, float(capacity_multiplier), int(version), actor_id, now, now),
        )
        _record_audit(conn, actor_id, "CREATE_CALENDAR_EXCEPTION", "calendar_exceptions", exc_id, None, {"exception_type": exception_type, "date_from": date_from, "date_to": date_to, "closed": bool(closed)}, now)
        return {
            "exception_id": exc_id,
            "exception_type": exception_type,
            "title": title.strip(),
            "date_from": date_from,
            "date_to": date_to,
            "priority": int(priority),
            "closed": bool(closed),
            "capacity_multiplier": float(capacity_multiplier),
            "version": int(version),
        }

    return _run_txn_with_retry(conn, _op)


def get_effective_calendar(conn: pymysql.connections.Connection, service_date: str) -> dict[str, Any]:
    if len(service_date) != 10:
        raise SmartCanteenDBError("VALIDATION_ERROR", "service_date must be YYYY-MM-DD.")
    exc = _q_one(
        conn,
        "SELECT id, exception_type, title, priority, closed, break_pattern_json, capacity_multiplier, version "
        "FROM calendar_exceptions WHERE is_active = 1 AND date_from <= %s AND date_to >= %s "
        "ORDER BY priority DESC, version DESC, id DESC LIMIT 1",
        (service_date, service_date),
    )
    if exc is not None:
        return {
            "date": service_date,
            "closed": bool(exc["closed"]),
            "source": f"EXCEPTION:{exc['exception_type']}",
            "exception_id": int(exc["id"]),
            "title": exc["title"],
            "breaks": json.loads(exc["break_pattern_json"]) if exc["break_pattern_json"] else [],
            "capacity_multiplier": float(exc["capacity_multiplier"]),
            "version": int(exc["version"]),
        }
    normal = _q_all(
        conn,
        "SELECT id, name, starts_at, ends_at, target_role FROM break_periods WHERE service_date = %s ORDER BY starts_at",
        (service_date,),
    )
    return {
        "date": service_date,
        "closed": False,
        "source": "DEFAULT_SCHEDULE",
        "exception_id": None,
        "title": None,
        "breaks": normal,
        "capacity_multiplier": 1.0,
        "version": 1,
    }


def record_offline_operation(
    conn: pymysql.connections.Connection,
    op_id: str,
    device_id: str,
    seq: int,
    op_type: str,
    payload: dict[str, Any],
    recorded_at_local: str,
    status: str = "LOCAL",
    conflict_reason: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if not op_id or not op_id.strip() or not device_id or not device_id.strip() or seq < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "op_id, device_id, and seq >= 0 are required.")
    if not op_type or not op_type.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "op_type is required.")
    if status not in ("LOCAL", "APPLIED", "DUPLICATE", "CONFLICT", "REJECTED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid offline operation status: {status}")
    now = now_utc or utc_now_iso()
    clean_op_id = op_id.strip()
    clean_dev = device_id.strip()

    def _op() -> dict[str, Any]:
        existing = _q_one(
            conn,
            "SELECT op_id, device_id, seq, status FROM offline_operations WHERE op_id = %s FOR UPDATE",
            (clean_op_id,),
        )
        if existing is not None:
            return {
                "op_id": existing["op_id"],
                "device_id": existing["device_id"],
                "seq": int(existing["seq"]),
                "status": "DUPLICATE",
                "prior_status": existing["status"],
                "idempotent_replay": True,
            }
        try:
            _exec(
                conn,
                "INSERT INTO offline_operations (op_id, device_id, seq, op_type, payload_json, recorded_at_local, received_at, status, conflict_reason, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (clean_op_id, clean_dev, int(seq), op_type.strip(), json.dumps(payload, sort_keys=True), recorded_at_local, now, status, conflict_reason, now),
            )
        except pymysql.MySQLError as exc:
            if _is_duplicate_entry(exc):
                # Check if another concurrent request just inserted the exact same op_id
                race_existing = _q_one(conn, "SELECT op_id, device_id, seq, status FROM offline_operations WHERE op_id = %s", (clean_op_id,))
                if race_existing is not None:
                    return {
                        "op_id": race_existing["op_id"],
                        "device_id": race_existing["device_id"],
                        "seq": int(race_existing["seq"]),
                        "status": "DUPLICATE",
                        "prior_status": race_existing["status"],
                        "idempotent_replay": True,
                    }
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", f"Duplicate (device_id, seq) for {clean_dev}:{seq}.") from exc
            raise
        return {"op_id": clean_op_id, "device_id": clean_dev, "seq": int(seq), "status": status, "idempotent_replay": False}

    return _run_txn_with_retry(conn, _op)


def get_offline_operations(
    conn: pymysql.connections.Connection,
    device_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if device_id is not None:
        clauses.append("device_id = %s")
        params.append(device_id)
    if status is not None:
        clauses.append("status = %s")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    return _q_all(
        conn,
        f"SELECT op_id, device_id, seq, op_type, payload_json, recorded_at_local, received_at, status, conflict_reason, created_at "
        f"FROM offline_operations {where} ORDER BY device_id, seq DESC LIMIT %s",
        params,
    )
