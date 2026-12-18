"""
Database connection, migration, transaction, security, backup, reconciliation,
and FastAPI-ready domain helpers for SmartCanteen (SQLite 3 + WAL).

Thread-safety & connection lifecycle:
- SQLite allows multiple concurrent readers and one active writer at a time in WAL mode.
- Callers must NOT share a single sqlite3.Connection across concurrent threads.
- Each request/thread should call `get_conn()` (or `managed_conn()`) to obtain a fresh
  connection configured with `sqlite3.Row`, `PRAGMA foreign_keys = ON`, and
  `PRAGMA busy_timeout`, and close it when finished.
- Write transactions should use `begin_immediate(conn)` which issues `BEGIN IMMEDIATE`
  with bounded exponential backoff on `SQLITE_BUSY` before acquiring the write lock.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import bcrypt

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "smartcanteen.db"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
BACKUP_DIR = Path(__file__).resolve().parent / "backup"
EXPECTED_SCHEMA_VERSION = 8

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

_WRITE_LOCKS_GUARD = threading.Lock()
_WRITE_LOCKS: dict[str, threading.RLock] = {}
_THREAD_ACTIVE_TXNS = threading.local()
_SAVEPOINT_SEQ_LOCK = threading.Lock()
_SAVEPOINT_SEQ = 0


def _get_write_lock(db_key: str) -> threading.RLock:
    """Return a process-local reentrant mutex per database file to prevent SQLITE_BUSY thundering herds."""
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(db_key)
        if lock is None:
            lock = threading.RLock()
            _WRITE_LOCKS[db_key] = lock
        return lock


def _next_savepoint_name() -> str:
    global _SAVEPOINT_SEQ
    with _SAVEPOINT_SEQ_LOCK:
        _SAVEPOINT_SEQ += 1
        return f"sp_sc_{_SAVEPOINT_SEQ}"


def _get_active_txn_map() -> dict[str, sqlite3.Connection]:
    txn_map = getattr(_THREAD_ACTIVE_TXNS, "by_db", None)
    if txn_map is None:
        txn_map = {}
        _THREAD_ACTIVE_TXNS.by_db = txn_map
    return txn_map


def _resolve_conn_db_key(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA database_list;").fetchone()
    db_file = row[2] if row and len(row) > 2 else ""
    if db_file:
        return str(Path(db_file).resolve())
    return f":memory:{id(conn)}"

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


def utc_now_iso(offset_seconds: int = 0) -> str:
    """Return UTC timestamp in strict YYYY-MM-DDTHH:MM:SSZ format."""
    dt = datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _add_seconds_iso(ts_iso: str, seconds: int) -> str:
    dt = datetime.strptime(ts_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (dt + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("SMARTCANTEEN_DB_PATH") or os.environ.get("DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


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
    db_path: str | Path | None = None,
    timeout_ms: int = 5000,
) -> sqlite3.Connection:
    """
    Open a new SQLite connection configured with:
    - isolation_level=None (explicit transaction control)
    - sqlite3.Row row_factory
    - PRAGMA foreign_keys = ON
    - PRAGMA busy_timeout = timeout_ms
    - PRAGMA synchronous = NORMAL (safe & fast in WAL mode)
    - PRAGMA temp_store = MEMORY
    - PRAGMA cache_size = -16000 (16 MiB page cache)
    """
    resolved = resolve_db_path(db_path)
    conn = sqlite3.connect(
        str(resolved),
        timeout=timeout_ms / 1000.0,
        isolation_level=None,
        check_same_thread=True,
    )
    conn.row_factory = sqlite3.Row
    conn.executescript(
        f"""
        PRAGMA foreign_keys = ON;
        PRAGMA busy_timeout = {int(timeout_ms)};
        PRAGMA synchronous = NORMAL;
        PRAGMA temp_store = MEMORY;
        PRAGMA cache_size = -16000;
        """
    )
    return conn


@contextmanager
def managed_conn(
    db_path: str | Path | None = None,
    timeout_ms: int = 5000,
) -> Iterator[sqlite3.Connection]:
    """Context manager that opens and reliably closes a SQLite connection."""
    conn = get_conn(db_path=db_path, timeout_ms=timeout_ms)
    try:
        yield conn
    finally:
        conn.close()


def _is_sqlite_busy(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


@contextmanager
def begin_immediate(
    conn: sqlite3.Connection,
    max_retries: int = 8,
    base_backoff_sec: float = 0.012,
    stats: dict[str, Any] | None = None,
) -> Iterator[sqlite3.Connection]:
    """
    Acquire an immediate SQLite write transaction with:
    1. A process-local per-DB reentrant mutex (`threading.RLock`).
    2. Top-level calls: `BEGIN IMMEDIATE` with bounded SQLITE_BUSY retries.
    3. Nested calls on the SAME connection (`conn.in_transaction`): SQLite
       `SAVEPOINT` / `RELEASE SAVEPOINT` / `ROLLBACK TO SAVEPOINT` so nested
       helpers (e.g., inside `confirm_and_execute_ai_action`) compose atomically
       without deadlocking.
    4. Nested calls on a DIFFERENT independent connection on the same thread while
       an outer transaction is active fail immediately instead of blocking.
    """
    db_key = _resolve_conn_db_key(conn)
    active_map = _get_active_txn_map()
    outer_conn = active_map.get(db_key)
    if outer_conn is not None and outer_conn is not conn:
        raise SmartCanteenDBError(
            "VALIDATION_ERROR",
            "Nested write on a second independent connection while an outer transaction is active is forbidden.",
        )

    write_lock = _get_write_lock(db_key)
    t_wait_start = time.perf_counter()
    with write_lock:
        if conn.in_transaction:
            sp_name = _next_savepoint_name()
            conn.execute(f"SAVEPOINT {sp_name};")
            t_lock_acquired = time.perf_counter()
            if stats is not None:
                stats["lock_wait_ms"] = stats.get("lock_wait_ms", 0.0) + (t_lock_acquired - t_wait_start) * 1000.0
            try:
                yield conn
                t_rel_start = time.perf_counter()
                conn.execute(f"RELEASE SAVEPOINT {sp_name};")
                t_rel_end = time.perf_counter()
                if stats is not None:
                    stats["exec_ms"] = stats.get("exec_ms", 0.0) + (t_rel_start - t_lock_acquired) * 1000.0
                    stats["commit_ms"] = stats.get("commit_ms", 0.0) + (t_rel_end - t_rel_start) * 1000.0
            except Exception:
                try:
                    if conn.in_transaction:
                        conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
                        conn.execute(f"RELEASE SAVEPOINT {sp_name};")
                except sqlite3.Error:
                    pass
                raise
            return

        attempt = 0
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE;")
                break
            except sqlite3.OperationalError as exc:
                if _is_sqlite_busy(exc) and attempt < max_retries:
                    if stats is not None:
                        stats["busy_retries"] = stats.get("busy_retries", 0) + 1
                    sleep_sec = base_backoff_sec * (2 ** attempt) + secrets.randbelow(10) * 0.001
                    time.sleep(sleep_sec)
                    attempt += 1
                    continue
                if _is_sqlite_busy(exc) and stats is not None:
                    stats["busy_failures"] = stats.get("busy_failures", 0) + 1
                raise

        t_lock_acquired = time.perf_counter()
        if stats is not None:
            stats["lock_wait_ms"] = stats.get("lock_wait_ms", 0.0) + (t_lock_acquired - t_wait_start) * 1000.0

        active_map[db_key] = conn
        try:
            yield conn
            t_commit_start = time.perf_counter()
            conn.execute("COMMIT;")
            t_commit_end = time.perf_counter()
            if stats is not None:
                stats["exec_ms"] = stats.get("exec_ms", 0.0) + (t_commit_start - t_lock_acquired) * 1000.0
                stats["commit_ms"] = stats.get("commit_ms", 0.0) + (t_commit_end - t_commit_start) * 1000.0
        except Exception:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            if active_map.get(db_key) is conn:
                active_map.pop(db_key, None)


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Return the highest applied migration version (0 if uninitialized)."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    ver = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
    return int(ver["v"])


def validate_schema_version(
    conn: sqlite3.Connection,
    expected_version: int = EXPECTED_SCHEMA_VERSION,
) -> int:
    """Verify the database schema version matches the expected migration version."""
    current = get_schema_version(conn)
    if current != expected_version:
        raise SmartCanteenDBError(
            "SCHEMA_VERSION_MISMATCH",
            f"Expected schema version {expected_version}, found {current}.",
            {"expected": expected_version, "actual": current},
        )
    return current


def init_db(
    db_path: str | Path | None = None,
    migrations_dir: str | Path | None = None,
    reset: bool = False,
) -> Path:
    """
    Initialize or migrate the SQLite database in WAL mode.
    If reset=True, removes existing database and WAL/SHM sidecar files first.
    """
    resolved = resolve_db_path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    mig_dir = Path(migrations_dir) if migrations_dir else MIGRATIONS_DIR

    if reset:
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = Path(f"{resolved}{suffix}")
            if candidate.exists():
                candidate.unlink()

    with managed_conn(resolved) as conn:
        mode_row = conn.execute("PRAGMA journal_mode = WAL;").fetchone()
        if not mode_row or str(mode_row[0]).lower() != "wal":
            raise SmartCanteenDBError(
                "WAL_INIT_FAILED",
                f"Failed to enable WAL mode on {resolved}.",
            )
        conn.execute("PRAGMA synchronous = NORMAL;")

        migration_files = sorted(mig_dir.glob("[0-9][0-9][0-9]_*.sql"))
        if not migration_files:
            raise SmartCanteenDBError(
                "MIGRATIONS_MISSING",
                f"No migration files found in {mig_dir}.",
            )

        current_ver = get_schema_version(conn)
        for mig_path in migration_files:
            version = int(mig_path.name.split("_", 1)[0])
            sql_text = mig_path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()

            if version <= current_ver:
                existing = conn.execute(
                    "SELECT checksum FROM schema_migrations WHERE version = ?",
                    (version,),
                ).fetchone()
                if existing and existing["checksum"] != checksum:
                    raise SmartCanteenDBError(
                        "MIGRATION_CHECKSUM_MISMATCH",
                        f"Migration {mig_path.name} checksum changed after being applied.",
                    )
                continue

            with begin_immediate(conn):
                _execute_sql_script_in_txn(conn, sql_text)
                conn.execute(
                    """
                    INSERT INTO schema_migrations (version, name, checksum)
                    VALUES (?, ?, ?)
                    """,
                    (version, mig_path.name, checksum),
                )
                conn.execute(f"PRAGMA user_version = {version};")

    return resolved


def _execute_sql_script_in_txn(conn: sqlite3.Connection, sql_text: str) -> None:
    """Execute multi-statement SQL inside an already-open transaction."""
    buffer: list[str] = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        if stripped.upper().startswith("PRAGMA FOREIGN_KEYS"):
            continue
        buffer.append(line)
        joined = "\n".join(buffer)
        if sqlite3.complete_statement(joined):
            conn.execute(joined)
            buffer.clear()
    if buffer:
        remainder = "\n".join(buffer).strip()
        if remainder:
            conn.execute(remainder)


def check_database_integrity(conn: sqlite3.Connection) -> dict[str, Any]:
    """Run PRAGMA integrity_check and PRAGMA foreign_key_check."""
    integrity_rows = [r[0] for r in conn.execute("PRAGMA integrity_check;").fetchall()]
    fk_rows = [dict(r) for r in conn.execute("PRAGMA foreign_key_check;").fetchall()]
    journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
    return {
        "ok": integrity_rows == ["ok"] and len(fk_rows) == 0 and foreign_keys == 1,
        "integrity_check": integrity_rows,
        "foreign_key_violations": fk_rows,
        "journal_mode": journal_mode,
        "foreign_keys_enabled": bool(foreign_keys),
    }


def reconcile_slot_occupancy(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    Compare pickup_slots.booked against authoritative active reservations:
    - HELD + CONFIRMED (currently active holds/bookings)
    - COLLECTED (completed handovers that consumed capacity in that slot window)
    Returns a list of mismatches (empty = healthy).
    """
    rows = conn.execute(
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
        GROUP BY ps.id
        HAVING cached_booked != actual_booked OR cached_booked < 0 OR cached_booked > ps.capacity
        """
    ).fetchall()
    return [dict(r) for r in rows]


def reconcile_inventory(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    Compare inventory.reserved against active RESERVED rows in inventory_reservations.
    Returns a list of mismatches (empty = healthy).
    """
    rows = conn.execute(
        """
        SELECT
            inv.menu_item_id,
            inv.on_hand,
            inv.reserved AS cached_reserved,
            COALESCE(SUM(CASE WHEN ir.status = 'RESERVED' THEN ir.quantity ELSE 0 END), 0) AS actual_reserved
        FROM inventory inv
        LEFT JOIN inventory_reservations ir ON ir.menu_item_id = inv.menu_item_id
        GROUP BY inv.menu_item_id
        HAVING cached_reserved != actual_reserved OR inv.on_hand < 0 OR inv.reserved < 0 OR inv.reserved > inv.on_hand
        """
    ).fetchall()
    return [dict(r) for r in rows]


def reconcile_workload(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    Compare slot_station_workload, window_station_workload, and slot_workload
    against active workload_reservations (RESERVED, CONFIRMED, CONSUMED).
    Returns a list of mismatches (empty = healthy).
    """
    mismatches: list[dict[str, Any]] = []

    slot_st_rows = conn.execute(
        """
        SELECT
            ssw.slot_id,
            ssw.station_id,
            ssw.workload_sec AS cached_sec,
            COALESCE(SUM(CASE WHEN wr.status IN ('RESERVED', 'CONFIRMED', 'CONSUMED') THEN wr.workload_sec ELSE 0 END), 0) AS actual_sec
        FROM slot_station_workload ssw
        LEFT JOIN workload_reservations wr ON wr.slot_id = ssw.slot_id AND wr.station_id = ssw.station_id
        GROUP BY ssw.slot_id, ssw.station_id
        HAVING cached_sec != actual_sec OR ssw.workload_sec < 0 OR ssw.workload_sec > ssw.capacity_sec
        """
    ).fetchall()
    for r in slot_st_rows:
        mismatches.append({"scope": "slot_station_workload", **dict(r)})

    win_st_rows = conn.execute(
        """
        SELECT
            wsw.service_date,
            wsw.starts_at,
            wsw.station_id,
            wsw.workload_sec AS cached_sec,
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
        WHERE cached_sec != actual_sec OR wsw.workload_sec < 0 OR wsw.workload_sec > wsw.capacity_sec
        """
    ).fetchall()
    for r in win_st_rows:
        mismatches.append({"scope": "window_station_workload", **dict(r)})

    sw_rows = conn.execute(
        """
        SELECT
            sw.slot_id,
            sw.prep_workload_sec AS cached_prep,
            sw.counter_workload_sec AS cached_counter,
            COALESCE(SUM(CASE WHEN wr.status IN ('RESERVED', 'CONFIRMED', 'CONSUMED') THEN wr.workload_sec ELSE 0 END), 0) AS actual_prep,
            COALESCE(SUM(CASE WHEN wr.status IN ('RESERVED', 'CONFIRMED', 'CONSUMED') THEN wr.counter_workload_sec ELSE 0 END), 0) AS actual_counter
        FROM slot_workload sw
        LEFT JOIN workload_reservations wr ON wr.slot_id = sw.slot_id
        GROUP BY sw.slot_id
        HAVING cached_prep != actual_prep OR cached_counter != actual_counter
        """
    ).fetchall()
    for r in sw_rows:
        mismatches.append({"scope": "slot_workload", **dict(r)})

    return mismatches


# ============================================================================
# BACKUP AND RECOVERY (PHASE J)
# ============================================================================

def backup_database(
    db_path: str | Path | None = None,
    backup_path: str | Path | None = None,
    checkpoint_wal: bool = True,
) -> dict[str, Any]:
    """
    Safely back up the SQLite database using the official SQLite Online Backup API.
    Optionally checkpoints the WAL first, copies all committed WAL frames atomically,
    and validates integrity + foreign keys on the created backup.
    """
    src_path = resolve_db_path(db_path)
    if not src_path.exists():
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Source database does not exist: {src_path}")

    if backup_path is None:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dst_path = BACKUP_DIR / f"smartcanteen_{stamp}.db"
    else:
        dst_path = Path(backup_path)
        dst_path.parent.mkdir(parents=True, exist_ok=True)

    with managed_conn(src_path) as src_conn:
        if checkpoint_wal:
            src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        dst_conn = sqlite3.connect(str(dst_path), isolation_level=None)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()

    with managed_conn(dst_path) as check_conn:
        integrity = check_database_integrity(check_conn)
        schema_ver = get_schema_version(check_conn)

    if not integrity["ok"]:
        raise SmartCanteenDBError(
            "BACKUP_CORRUPT",
            "Backup failed post-copy integrity or foreign key verification.",
            integrity,
        )

    return {
        "source": str(src_path),
        "backup_path": str(dst_path),
        "schema_version": schema_ver,
        "integrity_ok": integrity["ok"],
        "size_bytes": dst_path.stat().st_size,
    }


def restore_database(
    backup_path: str | Path,
    target_db_path: str | Path | None = None,
) -> dict[str, Any]:
    """
    Restore a SQLite database from a verified backup file using SQLite Backup API.
    Validates backup integrity before overwriting target and verifies restored target.
    """
    src_path = Path(backup_path)
    if not src_path.exists():
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Backup file not found: {src_path}")

    with managed_conn(src_path) as check_conn:
        src_integrity = check_database_integrity(check_conn)
        if not src_integrity["ok"]:
            raise SmartCanteenDBError(
                "BACKUP_CORRUPT",
                "Refusing to restore from corrupt backup.",
                src_integrity,
            )

    dst_path = resolve_db_path(target_db_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{dst_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()

    with managed_conn(src_path) as src_conn:
        dst_conn = sqlite3.connect(str(dst_path), isolation_level=None)
        try:
            src_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA journal_mode = WAL;")
        finally:
            dst_conn.close()

    with managed_conn(dst_path) as verified_conn:
        dst_integrity = check_database_integrity(verified_conn)
        schema_ver = get_schema_version(verified_conn)

    return {
        "restored_from": str(src_path),
        "target_db": str(dst_path),
        "schema_version": schema_ver,
        "integrity_ok": dst_integrity["ok"],
    }


# ============================================================================
# INTERNAL AUDIT & CLEANUP HELPERS
# ============================================================================

def _record_audit(
    conn: sqlite3.Connection,
    actor_id: int | None,
    action: str,
    entity: str,
    entity_id: str | int | None,
    before_obj: Any = None,
    after_obj: Any = None,
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs (actor_id, action, entity, entity_id, before_json, after_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            actor_id,
            action,
            entity,
            str(entity_id) if entity_id is not None else None,
            json.dumps(before_obj, sort_keys=True) if before_obj is not None else None,
            json.dumps(after_obj, sort_keys=True) if after_obj is not None else None,
        ),
    )


def _release_order_inventory_in_txn(
    conn: sqlite3.Connection,
    order_id: int,
    movement_type: str,
    target_res_status: str,
    now: str,
    actor_id: int | None,
) -> None:
    rows = conn.execute(
        """
        SELECT id, menu_item_id, quantity
        FROM inventory_reservations
        WHERE order_id = ? AND status = 'RESERVED'
        """,
        (order_id,),
    ).fetchall()
    for row in rows:
        qty = int(row["quantity"])
        mid = int(row["menu_item_id"])
        conn.execute(
            """
            UPDATE inventory
            SET reserved = reserved - ?, updated_at = ?
            WHERE menu_item_id = ? AND reserved >= ?
            """,
            (qty, now, mid, qty),
        )
        conn.execute(
            "UPDATE inventory_reservations SET status = ?, updated_at = ? WHERE id = ?",
            (target_res_status, now, row["id"]),
        )
        conn.execute(
            """
            INSERT INTO inventory_movements (
                menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
            )
            VALUES (?, ?, ?, 'ORDER', ?, ?, ?, ?)
            """,
            (mid, movement_type, qty, order_id, f"Inventory {target_res_status.lower()}", actor_id, now),
        )


def _release_order_workload_in_txn(
    conn: sqlite3.Connection,
    order_id: int,
    target_status: str,
    now: str,
) -> None:
    rows = conn.execute(
        """
        SELECT wr.id, wr.slot_id, wr.station_id, wr.workload_sec, wr.counter_workload_sec,
               ps.service_date, ps.starts_at
        FROM workload_reservations wr
        JOIN pickup_slots ps ON ps.id = wr.slot_id
        WHERE wr.order_id = ? AND wr.status IN ('RESERVED', 'CONFIRMED')
        """,
        (order_id,),
    ).fetchall()
    for row in rows:
        sid = int(row["slot_id"])
        stid = int(row["station_id"])
        wsec = int(row["workload_sec"])
        csec = int(row["counter_workload_sec"])
        conn.execute(
            """
            UPDATE slot_station_workload
            SET workload_sec = workload_sec - ?, updated_at = ?
            WHERE slot_id = ? AND station_id = ? AND workload_sec >= ?
            """,
            (wsec, now, sid, stid, wsec),
        )
        conn.execute(
            """
            UPDATE window_station_workload
            SET workload_sec = workload_sec - ?, updated_at = ?
            WHERE service_date = ? AND starts_at = ? AND station_id = ? AND workload_sec >= ?
            """,
            (wsec, now, row["service_date"], row["starts_at"], stid, wsec),
        )
        conn.execute(
            """
            UPDATE slot_workload
            SET prep_workload_sec = prep_workload_sec - ?,
                counter_workload_sec = counter_workload_sec - ?,
                updated_at = ?
            WHERE slot_id = ? AND prep_workload_sec >= ? AND counter_workload_sec >= ?
            """,
            (wsec, csec, now, sid, wsec, csec),
        )
        conn.execute(
            """
            UPDATE workload_reservations
            SET status = ?, released_at = ?
            WHERE id = ?
            """,
            (target_status, now, row["id"]),
        )


def _release_expired_holds_in_txn(conn: sqlite3.Connection, now: str) -> int:
    """Release expired HELD slot reservations and expired RESERVED inventory inside an active txn."""
    expired_slots = conn.execute(
        """
        SELECT sr.id, sr.order_id, sr.slot_id
        FROM slot_reservations sr
        WHERE sr.status = 'HELD' AND sr.expires_at <= ?
        """,
        (now,),
    ).fetchall()

    released_count = 0
    for sr in expired_slots:
        oid = int(sr["order_id"])
        sid = int(sr["slot_id"])
        conn.execute(
            "UPDATE slot_reservations SET status = 'EXPIRED', updated_at = ? WHERE id = ?",
            (now, sr["id"]),
        )
        conn.execute(
            "UPDATE pickup_slots SET booked = booked - 1 WHERE id = ? AND booked > 0",
            (sid,),
        )
        _release_order_inventory_in_txn(conn, oid, "EXPIRE_RELEASE", "EXPIRED", now, None)
        _release_order_workload_in_txn(conn, oid, "EXPIRED", now)
        order_row = conn.execute("SELECT status FROM orders WHERE id = ?", (oid,)).fetchone()
        if order_row and order_row["status"] == "SLOT_HELD":
            conn.execute(
                "UPDATE orders SET status = 'CANCELLED', updated_at = ? WHERE id = ?",
                (now, oid),
            )
            conn.execute(
                """
                INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
                VALUES (?, 'SLOT_HELD', 'CANCELLED', NULL, 'Slot reservation expired', ?)
                """,
                (oid, now),
            )
        released_count += 1

    orphaned_inv = conn.execute(
        """
        SELECT ir.id, ir.order_id, ir.menu_item_id, ir.quantity
        FROM inventory_reservations ir
        JOIN orders o ON o.id = ir.order_id
        WHERE ir.status = 'RESERVED'
          AND ir.expires_at <= ?
          AND o.status = 'PLACED'
        """,
        (now,),
    ).fetchall()
    for ir in orphaned_inv:
        conn.execute(
            "UPDATE inventory SET reserved = reserved - ?, updated_at = ? WHERE menu_item_id = ? AND reserved >= ?",
            (ir["quantity"], now, ir["menu_item_id"], ir["quantity"]),
        )
        conn.execute(
            "UPDATE inventory_reservations SET status = 'EXPIRED', updated_at = ? WHERE id = ?",
            (now, ir["id"]),
        )
        conn.execute(
            """
            INSERT INTO inventory_movements (
                menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
            )
            VALUES (?, 'EXPIRE_RELEASE', ?, 'ORDER', ?, 'Order hold expired', NULL, ?)
            """,
            (ir["menu_item_id"], ir["quantity"], ir["order_id"], now),
        )

    conn.execute(
        "UPDATE rescue_offers SET status = 'EXPIRED' WHERE status = 'OPEN' AND (expires_at <= ? OR safe_until <= ?)",
        (now, now),
    )
    conn.execute(
        "UPDATE ai_pending_actions SET status = 'EXPIRED' WHERE status = 'PENDING' AND expires_at <= ?",
        (now,),
    )
    return released_count


def cleanup_expired_reservations(
    conn: sqlite3.Connection,
    now_utc: str | None = None,
) -> int:
    """Expire and release all elapsed HELD slot holds, inventory holds, rescue offers, and AI actions."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        return _release_expired_holds_in_txn(conn, now)


# ============================================================================
# USER & MENU READ/WRITE HELPERS (PHASE M)
# ============================================================================

def get_user_by_id(conn: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT u.id, u.email, u.name, u.role, u.is_active, u.email_verified,
               u.created_at, u.updated_at, u.last_login_at,
               COALESCE(ur.score, 100) AS reliability_score
        FROM users u
        LEFT JOIN user_reliability ur ON ur.user_id = u.id
        WHERE u.id = ?
        """,
        (user_id,),
    ).fetchone()
    return dict(row) if row else None


def get_user_by_email(
    conn: sqlite3.Connection,
    email: str,
    include_password_hash: bool = False,
) -> dict[str, Any] | None:
    cols = (
        "u.id, u.email, u.password_hash, u.name, u.role, u.is_active, u.email_verified, u.created_at, u.last_login_at"
        if include_password_hash
        else "u.id, u.email, u.name, u.role, u.is_active, u.email_verified, u.created_at, u.last_login_at"
    )
    row = conn.execute(
        f"""
        SELECT {cols}, COALESCE(ur.score, 100) AS reliability_score
        FROM users u
        LEFT JOIN user_reliability ur ON ur.user_id = u.id
        WHERE u.email = ?
        """,
        (email.strip(),),
    ).fetchone()
    return dict(row) if row else None


def create_user(
    conn: sqlite3.Connection,
    email: str,
    password: str,
    name: str,
    role: str = "STUDENT",
    allow_privileged: bool = False,
    actor_id: int | None = None,
) -> dict[str, Any]:
    """
    Create a new user with bcrypt password hashing and reliability row.
    Blocks self-registration as ADMIN/KITCHEN unless allow_privileged=True.
    """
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
    with begin_immediate(conn):
        try:
            cur = conn.execute(
                """
                INSERT INTO users (email, password_hash, name, role, is_active, email_verified, created_at, updated_at)
                VALUES (?, ?, ?, ?, 1, 0, ?, ?)
                """,
                (clean_email, pw_hash, name.strip(), role, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Email already registered.") from exc
        uid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO user_reliability (user_id, score, updated_at) VALUES (?, 100, ?)",
            (uid, now),
        )
        _record_audit(conn, actor_id, "CREATE_USER", "users", uid, None, {"email": clean_email, "role": role})
    return get_user_by_id(conn, uid)  # type: ignore[return-value]


def get_menu_categories(conn: sqlite3.Connection, only_active: bool = True) -> list[dict[str, Any]]:
    where = "WHERE is_active = 1" if only_active else ""
    rows = conn.execute(
        f"SELECT id, name, description, is_active, display_order, created_at FROM menu_categories {where} ORDER BY display_order, name"
    ).fetchall()
    return [dict(r) for r in rows]


def get_menu_item_details(conn: sqlite3.Connection, menu_item_id: int) -> dict[str, Any]:
    row = conn.execute(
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
        WHERE mi.id = ?
        """,
        (menu_item_id,),
    ).fetchone()
    if row is None:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
    reqs = [
        dict(r)
        for r in conn.execute(
            "SELECT station_name, workload_sec_per_unit, counter_workload_sec_per_order FROM menu_item_resource_requirements WHERE menu_item_id = ?",
            (menu_item_id,),
        ).fetchall()
    ]
    return {**dict(row), "resources": reqs}


def update_last_login(conn: sqlite3.Connection, user_id: int, now_utc: str | None = None) -> None:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        conn.execute("UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?", (now, now, user_id))


def get_menu_items(conn: sqlite3.Connection, only_available: bool = True) -> list[dict[str, Any]]:
    where = "WHERE mi.is_available = 1 AND mc.is_active = 1" if only_available else ""
    rows = conn.execute(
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
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_inventory(conn: sqlite3.Connection, menu_item_id: int | None = None) -> list[dict[str, Any]]:
    if menu_item_id is not None:
        rows = conn.execute(
            "SELECT * FROM v_inventory_availability WHERE menu_item_id = ?",
            (menu_item_id,),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM v_inventory_availability ORDER BY category_name, item_name").fetchall()
    return [dict(r) for r in rows]


def adjust_inventory(
    conn: sqlite3.Connection,
    menu_item_id: int,
    delta_qty: int,
    actor_id: int,
    reason: str,
    movement_type: str = "ADJUSTMENT",
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Admin/Kitchen inventory adjustment or restock, preventing on_hand < reserved."""
    if delta_qty == 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "delta_qty cannot be zero.")
    if movement_type not in ("RESTOCK", "ADJUSTMENT", "WASTE", "RESCUE_RETURN"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid adjustment movement_type: {movement_type}")
    now = now_utc or utc_now_iso()

    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")

        before = conn.execute(
            "SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?",
            (menu_item_id,),
        ).fetchone()
        if before is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Inventory missing for menu_item_id={menu_item_id}.")

        upd = conn.execute(
            """
            UPDATE inventory
            SET on_hand = on_hand + ?, updated_at = ?
            WHERE menu_item_id = ? AND (on_hand + ?) >= reserved AND (on_hand + ?) >= 0
            """,
            (delta_qty, now, menu_item_id, delta_qty, delta_qty),
        )
        if upd.rowcount == 0:
            raise SmartCanteenDBError(
                "OUT_OF_STOCK",
                "Inventory adjustment would drop on_hand below reserved or zero.",
                {"on_hand": before["on_hand"], "reserved": before["reserved"], "delta_qty": delta_qty},
            )
        after = conn.execute(
            "SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?",
            (menu_item_id,),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO inventory_movements (
                menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
            )
            VALUES (?, ?, ?, 'ADMIN_ADJUSTMENT', ?, ?, ?, ?)
            """,
            (menu_item_id, movement_type, abs(delta_qty), actor_id, reason, actor_id, now),
        )
        _record_audit(
            conn,
            actor_id,
            "ADJUST_INVENTORY",
            "inventory",
            menu_item_id,
            dict(before),
            dict(after),
        )

    return {"menu_item_id": menu_item_id, "on_hand": int(after["on_hand"]), "reserved": int(after["reserved"])}


# ============================================================================
# CORE TRANSACTION LOGIC (PHASES B–F)
# ============================================================================

def create_order(
    conn: sqlite3.Connection,
    user_id: int,
    lane: str,
    items: Sequence[dict[str, int]],
    idempotency_key: str,
    hold_ttl_sec: int = 300,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
    pos_actor_id: int | None = None,
) -> dict[str, Any]:
    """
    Transaction A: Create order atomically with authoritative pricing and stock hold.
    Enforces strict role-to-lane validation (`STUDENT->STUDENT`, `STAFF->STAFF`,
    `KITCHEN/ADMIN->OFFLINE`) with optional authorized `pos_actor_id` (`KITCHEN`/`ADMIN`)
    for walk-in `OFFLINE` POS order attribution.
    """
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

    # Fast-path read-only idempotency check outside write lock
    pre_existing = conn.execute(
        "SELECT id, user_id, lane, status, total_paise FROM orders WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    if pre_existing is not None:
        if int(pre_existing["user_id"]) != int(user_id):
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Idempotency key belongs to another user.")
        return {
            "order_id": pre_existing["id"],
            "status": pre_existing["status"],
            "total_paise": pre_existing["total_paise"],
            "lane": pre_existing["lane"],
            "idempotent_replay": True,
        }

    with begin_immediate(conn, stats=retry_stats):
        existing = conn.execute(
            "SELECT id, user_id, lane, status, total_paise FROM orders WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            if int(existing["user_id"]) != int(user_id):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Idempotency key belongs to another user.")
            return {
                "order_id": existing["id"],
                "status": existing["status"],
                "total_paise": existing["total_paise"],
                "lane": existing["lane"],
                "idempotent_replay": True,
            }

        user = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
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
            pos_actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (pos_actor_id,)).fetchone()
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
        placeholders = ",".join("?" for _ in sorted_mids)
        mi_rows = conn.execute(
            f"""
            SELECT id, name, price_paise, prep_elapsed_sec, cook_to_order, max_hold_minutes, is_available
            FROM menu_items
            WHERE id IN ({placeholders})
            """,
            sorted_mids,
        ).fetchall()
        mi_map = {int(r["id"]): r for r in mi_rows}

        req_rows = conn.execute(
            f"""
            SELECT menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order
            FROM menu_item_resource_requirements
            WHERE menu_item_id IN ({placeholders})
            ORDER BY menu_item_id, station_name
            """,
            sorted_mids,
        ).fetchall()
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

            reqs = req_map.get(menu_item_id, [])

            upd = conn.execute(
                """
                UPDATE inventory
                SET reserved = reserved + ?, updated_at = ?
                WHERE menu_item_id = ? AND (on_hand - reserved) >= ?
                """,
                (qty, now, menu_item_id, qty),
            )
            if upd.rowcount == 0:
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
                "resources": reqs,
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

        cur = conn.execute(
            """
            INSERT INTO orders (user_id, lane, status, total_paise, idempotency_key, created_at, updated_at)
            VALUES (?, ?, 'PLACED', ?, ?, ?, ?)
            """,
            (user_id, lane, total_paise, idempotency_key, now, now),
        )
        order_id = int(cur.lastrowid)

        for item in resolved_items:
            conn.execute(
                """
                INSERT INTO order_items (
                    order_id, menu_item_id, item_name_snapshot, qty, unit_price_paise, preparation_snapshot_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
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
            conn.execute(
                """
                INSERT INTO inventory_reservations (
                    order_id, menu_item_id, quantity, status, expires_at, created_at, updated_at
                )
                VALUES (?, ?, ?, 'RESERVED', ?, ?, ?)
                """,
                (order_id, item["menu_item_id"], item["qty"], expires_at, now, now),
            )
            conn.execute(
                """
                INSERT INTO inventory_movements (
                    menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                )
                VALUES (?, 'RESERVE', ?, 'ORDER', ?, 'Order stock reservation', ?, ?)
                """,
                (item["menu_item_id"], item["qty"], order_id, effective_actor_id, now),
            )

        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (?, NULL, 'PLACED', ?, ?, ?)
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
            )

    return {
        "order_id": order_id,
        "status": "PLACED",
        "total_paise": total_paise,
        "lane": lane,
        "idempotent_replay": False,
    }


def get_order(conn: sqlite3.Connection, order_id: int, user_id: int | None = None) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
    if user_id is not None and int(row["user_id"]) != int(user_id):
        raise SmartCanteenDBError("FORBIDDEN", "Order belongs to another user.")
    items = [
        dict(r)
        for r in conn.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()
    ]
    history = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM order_status_history WHERE order_id = ? ORDER BY created_at, id", (order_id,)
        ).fetchall()
    ]
    return {**dict(row), "items": items, "history": history}


def get_user_orders(conn: sqlite3.Connection, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, user_id, lane, status, total_paise, pickup_slot_id, booked_at, created_at, updated_at
        FROM orders
        WHERE user_id = ?
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def get_available_slots(
    conn: sqlite3.Connection,
    service_date: str,
    lane: str,
    include_exceptional: bool = False,
    now_utc: str | None = None,
) -> list[dict[str, Any]]:
    """
    Return OPEN, non-full, unexpired slots for a service_date and lane.
    Excludes smart buffer / exceptional slots (`is_exceptional_final = 1`) unless
    `include_exceptional=True` is explicitly requested.
    """
    if lane not in ("STUDENT", "STAFF", "OFFLINE"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid lane: {lane}")
    now = now_utc or utc_now_iso()
    exc_clause = "" if include_exceptional else "AND is_exceptional_final = 0"
    rows = conn.execute(
        f"""
        SELECT id, service_date, lane, starts_at, ends_at, duration_min,
               capacity, booked, (capacity - booked) AS remaining, is_exceptional_final, status
        FROM pickup_slots
        WHERE service_date = ?
          AND lane = ?
          AND status = 'OPEN'
          AND booked < capacity
          AND ends_at > ?
          {exc_clause}
        ORDER BY starts_at
        """,
        (service_date, lane, now),
    ).fetchall()
    return [dict(r) for r in rows]


def _get_lane_counter_capacity_sec(conn: sqlite3.Connection, lane: str, slot_duration_min: int) -> int:
    cfg = {
        r["key"]: r["value"]
        for r in conn.execute(
            "SELECT key, value FROM system_config WHERE key IN ('counters_student', 'counters_staff', 'counters_offline', 'counter_capacity_sec')"
        ).fetchall()
    }
    counters_key = f"counters_{lane.lower()}"
    if counters_key in cfg:
        lane_cap = int(cfg[counters_key]) * int(slot_duration_min) * 60
        if "counter_capacity_sec" in cfg:
            return min(lane_cap, int(cfg["counter_capacity_sec"]))
        return lane_cap
    return int(cfg.get("counter_capacity_sec", "900"))


def reserve_pickup_slot(
    conn: sqlite3.Connection,
    order_id: int,
    user_id: int,
    slot_id: int,
    idempotency_key: str,
    hold_ttl_sec: int = 300,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """
    Transaction B: Reserve pickup slot atomically with lane capacity,
    shared physical kitchen station workload (across STUDENT/STAFF/OFFLINE),
    lane-specific counter workload, and inventory verification.
    """
    if not idempotency_key or not idempotency_key.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "idempotency_key is required.")
    now = now_utc or utc_now_iso()
    expires_at = _add_seconds_iso(now, hold_ttl_sec)

    # Fast-path read-only idempotency check outside write lock
    pre_res = conn.execute(
        "SELECT id, order_id, slot_id, status, expires_at FROM slot_reservations WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    if pre_res is not None:
        if int(pre_res["order_id"]) != int(order_id) or int(pre_res["slot_id"]) != int(slot_id):
            raise SmartCanteenDBError(
                "IDEMPOTENCY_CONFLICT",
                "Idempotency key already used for a different order or slot.",
            )
        return {
            "reservation_id": pre_res["id"],
            "order_id": pre_res["order_id"],
            "slot_id": pre_res["slot_id"],
            "status": pre_res["status"],
            "expires_at": pre_res["expires_at"],
            "idempotent_replay": True,
        }

    with begin_immediate(conn, stats=retry_stats):
        existing_res = conn.execute(
            "SELECT id, order_id, slot_id, status, expires_at FROM slot_reservations WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing_res is not None:
            if int(existing_res["order_id"]) != int(order_id) or int(existing_res["slot_id"]) != int(slot_id):
                raise SmartCanteenDBError(
                    "IDEMPOTENCY_CONFLICT",
                    "Idempotency key already used for a different order or slot.",
                )
            return {
                "reservation_id": existing_res["id"],
                "order_id": existing_res["order_id"],
                "slot_id": existing_res["slot_id"],
                "status": existing_res["status"],
                "expires_at": existing_res["expires_at"],
                "idempotent_replay": True,
            }

        # Only run hold-expiration cleanup if an indexed HELD/RESERVED expiration actually exists
        has_expired = conn.execute(
            """
            SELECT 1 FROM slot_reservations WHERE status = 'HELD' AND expires_at <= ?
            UNION ALL
            SELECT 1 FROM inventory_reservations WHERE status = 'RESERVED' AND expires_at <= ?
            LIMIT 1
            """,
            (now, now),
        ).fetchone()
        if has_expired is not None:
            _release_expired_holds_in_txn(conn, now)

        order = conn.execute("SELECT id, user_id, lane, status FROM orders WHERE id = ?", (order_id,)).fetchone()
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

        slot = conn.execute(
            "SELECT id, service_date, lane, starts_at, ends_at, duration_min, capacity, booked, status FROM pickup_slots WHERE id = ?",
            (slot_id,),
        ).fetchone()
        if slot is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Pickup slot {slot_id} not found.")
        if slot["lane"] != order["lane"]:
            raise SmartCanteenDBError(
                "VALIDATION_ERROR",
                f"Slot lane {slot['lane']} does not match order lane {order['lane']}.",
            )
        if slot["status"] != "OPEN":
            raise SmartCanteenDBError("SLOT_FULL", "Pickup slot is closed.", {"slot_id": slot_id})

        upd_slot = conn.execute(
            """
            UPDATE pickup_slots
            SET booked = booked + 1
            WHERE id = ? AND status = 'OPEN' AND booked < capacity
            """,
            (slot_id,),
        )
        if upd_slot.rowcount == 0:
            raise SmartCanteenDBError("SLOT_FULL", "Pickup slot has reached full capacity.", {"slot_id": slot_id})

        order_items = conn.execute(
            "SELECT id, menu_item_id, qty, preparation_snapshot_json FROM order_items WHERE order_id = ?",
            (order_id,),
        ).fetchall()
        if not order_items:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Order has no items.")

        station_loads: dict[str, int] = {}
        counter_load_total = 0

        for oi in order_items:
            mid = int(oi["menu_item_id"])
            qty = int(oi["qty"])
            inv_res = conn.execute(
                "SELECT id, status, expires_at FROM inventory_reservations WHERE order_id = ? AND menu_item_id = ?",
                (order_id, mid),
            ).fetchone()
            if inv_res is None:
                upd_inv = conn.execute(
                    """
                    UPDATE inventory
                    SET reserved = reserved + ?, updated_at = ?
                    WHERE menu_item_id = ? AND (on_hand - reserved) >= ?
                    """,
                    (qty, now, mid, qty),
                )
                if upd_inv.rowcount == 0:
                    raise SmartCanteenDBError("OUT_OF_STOCK", "Insufficient inventory.", {"menu_item_id": mid})
                conn.execute(
                    """
                    INSERT INTO inventory_reservations (
                        order_id, menu_item_id, quantity, status, expires_at, created_at, updated_at
                    )
                    VALUES (?, ?, ?, 'RESERVED', ?, ?, ?)
                    """,
                    (order_id, mid, qty, expires_at, now, now),
                )
                conn.execute(
                    """
                    INSERT INTO inventory_movements (
                        menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                    )
                    VALUES (?, 'RESERVE', ?, 'ORDER', ?, 'Slot reservation stock hold', ?, ?)
                    """,
                    (mid, qty, order_id, user_id, now),
                )
            else:
                if inv_res["status"] != "RESERVED":
                    raise SmartCanteenDBError("OUT_OF_STOCK", "Inventory reservation is no longer active.")
                if inv_res["expires_at"] <= now:
                    raise SmartCanteenDBError("RESERVATION_EXPIRED", "Inventory hold expired.")
                conn.execute(
                    "UPDATE inventory_reservations SET expires_at = ?, updated_at = ? WHERE id = ?",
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
            cfg_row = conn.execute("SELECT value FROM system_config WHERE key = ?", (cfg_key,)).fetchone()
            handover_min = float(cfg_row["value"]) if cfg_row else 0.5
            counter_load_total = max(1, int(round(handover_min * 60)))

        counter_cap_sec = _get_lane_counter_capacity_sec(conn, order["lane"], int(slot["duration_min"]))

        conn.execute(
            "INSERT OR IGNORE INTO slot_workload (slot_id, prep_workload_sec, counter_workload_sec, updated_at) VALUES (?, 0, 0, ?)",
            (slot_id, now),
        )

        total_prep_load = 0
        station_rows_to_insert: list[tuple[int, int, int]] = []
        for idx, (st_name, load_sec) in enumerate(sorted(station_loads.items())):
            ks = conn.execute(
                "SELECT id, capacity_sec, is_available FROM kitchen_stations WHERE station_name = ?",
                (st_name,),
            ).fetchone()
            if ks is None or int(ks["is_available"]) != 1:
                raise SmartCanteenDBError(
                    "WORKLOAD_LIMIT_EXCEEDED",
                    f"Kitchen station {st_name} is unavailable.",
                    {"station_name": st_name},
                )
            st_id = int(ks["id"])
            st_cap = int(ks["capacity_sec"])

            # 1. Shared physical kitchen window capacity (across STUDENT, STAFF, OFFLINE)
            conn.execute(
                """
                INSERT OR IGNORE INTO window_station_workload (
                    service_date, starts_at, ends_at, station_id, workload_sec, capacity_sec, updated_at
                )
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (slot["service_date"], slot["starts_at"], slot["ends_at"], st_id, st_cap, now),
            )
            upd_win = conn.execute(
                """
                UPDATE window_station_workload
                SET workload_sec = workload_sec + ?, updated_at = ?
                WHERE service_date = ? AND starts_at = ? AND station_id = ? AND (workload_sec + ?) <= capacity_sec
                """,
                (load_sec, now, slot["service_date"], slot["starts_at"], st_id, load_sec),
            )
            if upd_win.rowcount == 0:
                raise SmartCanteenDBError(
                    "WORKLOAD_LIMIT_EXCEEDED",
                    f"Shared physical station {st_name} workload capacity exceeded across lanes for window {slot['starts_at']}.",
                    {"station_name": st_name, "starts_at": slot["starts_at"], "requested_sec": load_sec},
                )

            # 2. Per-slot station attribution
            conn.execute(
                """
                INSERT OR IGNORE INTO slot_station_workload (slot_id, station_id, workload_sec, capacity_sec, updated_at)
                VALUES (?, ?, 0, ?, ?)
                """,
                (slot_id, st_id, st_cap, now),
            )
            upd_st = conn.execute(
                """
                UPDATE slot_station_workload
                SET workload_sec = workload_sec + ?, updated_at = ?
                WHERE slot_id = ? AND station_id = ? AND (workload_sec + ?) <= capacity_sec
                """,
                (load_sec, now, slot_id, st_id, load_sec),
            )
            if upd_st.rowcount == 0:
                raise SmartCanteenDBError(
                    "WORKLOAD_LIMIT_EXCEEDED",
                    f"Station {st_name} workload capacity exceeded for slot {slot_id}.",
                    {"station_name": st_name, "slot_id": slot_id, "requested_sec": load_sec},
                )
            total_prep_load += load_sec
            c_part = counter_load_total if idx == 0 else 0
            station_rows_to_insert.append((st_id, load_sec, c_part))

        upd_sw = conn.execute(
            """
            UPDATE slot_workload
            SET prep_workload_sec = prep_workload_sec + ?,
                counter_workload_sec = counter_workload_sec + ?,
                updated_at = ?
            WHERE slot_id = ? AND (counter_workload_sec + ?) <= ?
            """,
            (total_prep_load, counter_load_total, now, slot_id, counter_load_total, counter_cap_sec),
        )
        if upd_sw.rowcount == 0:
            raise SmartCanteenDBError(
                "WORKLOAD_LIMIT_EXCEEDED",
                f"Counter handover workload limit exceeded for slot {slot_id}.",
                {"slot_id": slot_id, "lane": order["lane"], "counter_capacity_sec": counter_cap_sec},
            )

        for st_id, wsec, csec in station_rows_to_insert:
            conn.execute(
                """
                INSERT INTO workload_reservations (
                    order_id, slot_id, station_id, workload_sec, counter_workload_sec, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'RESERVED', ?)
                """,
                (order_id, slot_id, st_id, wsec, csec, now),
            )

        cur_sr = conn.execute(
            """
            INSERT INTO slot_reservations (order_id, slot_id, status, expires_at, idempotency_key, created_at, updated_at)
            VALUES (?, ?, 'HELD', ?, ?, ?, ?)
            """,
            (order_id, slot_id, expires_at, idempotency_key, now, now),
        )
        conn.execute(
            """
            UPDATE orders
            SET status = 'SLOT_HELD', pickup_slot_id = ?, booked_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (slot_id, now, now, order_id),
        )
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (?, 'PLACED', 'SLOT_HELD', ?, 'Pickup slot held', ?)
            """,
            (order_id, user_id, now),
        )

    return {
        "reservation_id": int(cur_sr.lastrowid),
        "order_id": order_id,
        "slot_id": slot_id,
        "status": "HELD",
        "expires_at": expires_at,
        "idempotent_replay": False,
    }


def record_payment_failure(
    conn: sqlite3.Connection,
    order_id: int,
    user_id: int,
    idempotency_key: str,
    callback_ref: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Record a FAILED MOCK payment attempt without confirming order or generating a token."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        existing = conn.execute(
            "SELECT id, order_id, amount_paise, status FROM payments WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            if int(existing["order_id"]) != int(order_id):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Payment key belongs to another order.")
            return {
                "payment_id": existing["id"],
                "order_id": order_id,
                "status": existing["status"],
                "idempotent_replay": True,
            }

        order = conn.execute(
            "SELECT id, user_id, status, total_paise FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(order["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Order belongs to another user.")
        if order["status"] != "SLOT_HELD":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot record failure in status {order['status']}.")

        try:
            cur = conn.execute(
                """
                INSERT INTO payments (
                    order_id, amount_paise, provider, status, idempotency_key, callback_ref, created_at, updated_at
                )
                VALUES (?, ?, 'MOCK', 'FAILED', ?, ?, ?, ?)
                """,
                (order_id, order["total_paise"], idempotency_key, callback_ref, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError(
                "IDEMPOTENCY_CONFLICT",
                "Duplicate payment callback_ref or idempotency key.",
                {"order_id": order_id},
            ) from exc
    return {
        "payment_id": int(cur.lastrowid),
        "order_id": order_id,
        "status": "FAILED",
        "idempotent_replay": False,
    }


def confirm_payment(
    conn: sqlite3.Connection,
    order_id: int,
    user_id: int,
    idempotency_key: str,
    callback_ref: str | None = None,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Transaction C: Confirm MOCK payment atomically with slot, order, and QR token."""
    if not idempotency_key or not idempotency_key.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "idempotency_key is required.")
    now = now_utc or utc_now_iso()

    # Fast-path read-only idempotency check outside write lock
    pre_pay = conn.execute(
        "SELECT id, order_id, amount_paise, status FROM payments WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    if pre_pay is not None:
        if int(pre_pay["order_id"]) != int(order_id):
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Payment idempotency key used for a different order.")
        tok = conn.execute(
            "SELECT id, token_no, service_date, lane, status FROM tokens WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        return {
            "payment_id": pre_pay["id"],
            "order_id": order_id,
            "amount_paise": pre_pay["amount_paise"],
            "status": pre_pay["status"],
            "token_no": tok["token_no"] if tok else None,
            "service_date": tok["service_date"] if tok else None,
            "lane": tok["lane"] if tok else None,
            "idempotent_replay": True,
        }

    with begin_immediate(conn, stats=retry_stats):
        if callback_ref is not None:
            existing_cb = conn.execute(
                "SELECT id, order_id, amount_paise, status FROM payments WHERE callback_ref = ?",
                (callback_ref,),
            ).fetchone()
            if existing_cb is not None:
                if int(existing_cb["order_id"]) != int(order_id):
                    raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "callback_ref already used for a different order.")
                tok_cb = conn.execute(
                    "SELECT id, token_no, service_date, lane, status FROM tokens WHERE order_id = ?",
                    (order_id,),
                ).fetchone()
                return {
                    "payment_id": existing_cb["id"],
                    "order_id": order_id,
                    "amount_paise": existing_cb["amount_paise"],
                    "status": existing_cb["status"],
                    "token_no": tok_cb["token_no"] if tok_cb else None,
                    "service_date": tok_cb["service_date"] if tok_cb else None,
                    "lane": tok_cb["lane"] if tok_cb else None,
                    "idempotent_replay": True,
                }

        existing_pay = conn.execute(
            "SELECT id, order_id, amount_paise, status FROM payments WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing_pay is not None:
            if int(existing_pay["order_id"]) != int(order_id):
                raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Payment idempotency key used for a different order.")
            tok = conn.execute(
                "SELECT id, token_no, service_date, lane, status FROM tokens WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            return {
                "payment_id": existing_pay["id"],
                "order_id": order_id,
                "amount_paise": existing_pay["amount_paise"],
                "status": existing_pay["status"],
                "token_no": tok["token_no"] if tok else None,
                "service_date": tok["service_date"] if tok else None,
                "lane": tok["lane"] if tok else None,
                "idempotent_replay": True,
            }

        row = conn.execute(
            """
            SELECT o.id, o.user_id, o.lane, o.status, o.total_paise, o.pickup_slot_id,
                   sr.id AS sr_id, sr.slot_id AS sr_slot_id, sr.status AS sr_status, sr.expires_at AS sr_expires_at,
                   ps.service_date AS slot_service_date, ps.lane AS slot_lane
            FROM orders o
            LEFT JOIN slot_reservations sr ON sr.order_id = o.id
            LEFT JOIN pickup_slots ps ON ps.id = sr.slot_id
            WHERE o.id = ?
            """,
            (order_id,),
        ).fetchone()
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

        order = row
        sr = {"id": row["sr_id"], "slot_id": row["sr_slot_id"]}
        slot = {"service_date": row["slot_service_date"], "lane": row["slot_lane"]}

        try:
            cur_pay = conn.execute(
                """
                INSERT INTO payments (
                    order_id, amount_paise, provider, status, idempotency_key, callback_ref, created_at, updated_at
                )
                VALUES (?, ?, 'MOCK', 'SUCCEEDED', ?, ?, ?, ?)
                """,
                (order_id, order["total_paise"], idempotency_key, callback_ref, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError(
                "IDEMPOTENCY_CONFLICT",
                "Duplicate payment prevented for order.",
                {"order_id": order_id},
            ) from exc

        conn.execute("UPDATE slot_reservations SET status = 'CONFIRMED', updated_at = ? WHERE id = ?", (now, sr["id"]))
        conn.execute(
            "UPDATE workload_reservations SET status = 'CONFIRMED' WHERE order_id = ? AND status = 'RESERVED'",
            (order_id,),
        )
        conn.execute("UPDATE orders SET status = 'CONFIRMED', updated_at = ? WHERE id = ?", (now, order_id))
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (?, 'SLOT_HELD', 'CONFIRMED', ?, 'Mock payment succeeded', ?)
            """,
            (order_id, user_id, now),
        )

        next_tok_row = conn.execute(
            "SELECT COALESCE(MAX(token_no), 0) + 1 AS next_no FROM tokens WHERE service_date = ? AND lane = ?",
            (slot["service_date"], slot["lane"]),
        ).fetchone()
        token_no = int(next_tok_row["next_no"])
        raw_qr, qr_hash = generate_qr_secret()

        conn.execute(
            """
            INSERT INTO tokens (
                order_id, token_no, service_date, lane, qr_secret_hash, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?)
            """,
            (order_id, token_no, slot["service_date"], slot["lane"], qr_hash, now),
        )

        conn.execute(
            """
            INSERT INTO notifications (
                user_id, notification_type, title, message, reference_type, reference_id, created_at
            )
            VALUES (?, 'ORDER_CONFIRMED', 'Order Confirmed', ?, 'ORDER', ?, ?)
            """,
            (
                user_id,
                f"Your {slot['lane']} token #{token_no} is confirmed for {slot['service_date']}.",
                order_id,
                now,
            ),
        )

    return {
        "payment_id": int(cur_pay.lastrowid),
        "order_id": order_id,
        "amount_paise": int(order["total_paise"]),
        "status": "SUCCEEDED",
        "token_no": token_no,
        "service_date": slot["service_date"],
        "lane": slot["lane"],
        "qr_secret": raw_qr,
        "idempotent_replay": False,
    }


def cancel_order(
    conn: sqlite3.Connection,
    order_id: int,
    actor_id: int,
    reason: str = "Cancelled by user",
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Transaction D: Cancel an order atomically, releasing slot, inventory, and shared workload."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        order = conn.execute(
            "SELECT id, user_id, status, pickup_slot_id, total_paise FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")

        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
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

        conn.execute("UPDATE orders SET status = 'CANCELLED', updated_at = ? WHERE id = ?", (now, order_id))
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (?, ?, 'CANCELLED', ?, ?, ?)
            """,
            (order_id, old_status, actor_id, reason, now),
        )

        sr = conn.execute(
            "SELECT id, slot_id, status FROM slot_reservations WHERE order_id = ? AND status IN ('HELD', 'CONFIRMED')",
            (order_id,),
        ).fetchone()
        if sr is not None:
            conn.execute("UPDATE slot_reservations SET status = 'RELEASED', updated_at = ? WHERE id = ?", (now, sr["id"]))
            conn.execute("UPDATE pickup_slots SET booked = booked - 1 WHERE id = ? AND booked > 0", (sr["slot_id"],))

        _release_order_inventory_in_txn(conn, order_id, "RELEASE", "RELEASED", now, actor_id)
        _release_order_workload_in_txn(conn, order_id, "RELEASED", now)

        conn.execute("UPDATE tokens SET status = 'CANCELLED' WHERE order_id = ? AND status = 'ACTIVE'", (order_id,))

        refund_id = None
        pay = conn.execute(
            "SELECT id, amount_paise, status FROM payments WHERE order_id = ? AND status = 'SUCCEEDED'",
            (order_id,),
        ).fetchone()
        if pay is not None:
            cur_ref = conn.execute(
                """
                INSERT INTO refunds (
                    payment_id, order_id, amount_paise, reason, status, idempotency_key, created_at, processed_at
                )
                VALUES (?, ?, ?, ?, 'PROCESSED', ?, ?, ?)
                """,
                (pay["id"], order_id, pay["amount_paise"], reason, f"cancel-refund-{order_id}", now, now),
            )
            refund_id = int(cur_ref.lastrowid)
            conn.execute("UPDATE payments SET status = 'REFUNDED', updated_at = ? WHERE id = ?", (now, pay["id"]))
            conn.execute(
                """
                INSERT INTO notifications (
                    user_id, notification_type, title, message, reference_type, reference_id, created_at
                )
                VALUES (?, 'REFUND_UPDATE', 'Refund Processed', ?, 'ORDER', ?, ?)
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
        )

    return {
        "order_id": order_id,
        "from_status": old_status,
        "status": "CANCELLED",
        "refund_id": refund_id,
    }


def verify_qr_token(conn: sqlite3.Connection, order_id: int, qr_secret: str) -> dict[str, Any]:
    """Read-only verification of QR token status & secret hash before collection."""
    tok = conn.execute(
        """
        SELECT t.id, t.order_id, t.token_no, t.service_date, t.lane, t.qr_secret_hash, t.status, o.status AS order_status
        FROM tokens t
        JOIN orders o ON o.id = t.order_id
        WHERE t.order_id = ?
        """,
        (order_id,),
    ).fetchone()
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
    conn: sqlite3.Connection,
    order_id: int,
    qr_secret: str,
    staff_actor_id: int,
    now_utc: str | None = None,
    source: str = "ONLINE",
) -> dict[str, Any]:
    """Transaction E: Validate QR secret & READY status, prevent duplicate collection, and consume stock."""
    if source not in ("ONLINE", "OFFLINE_SYNC"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid status history source: {source}")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        staff = conn.execute(
            "SELECT id, role, is_active FROM users WHERE id = ?",
            (staff_actor_id,),
        ).fetchone()
        if staff is None or int(staff["is_active"]) != 1 or staff["role"] not in ("KITCHEN", "STAFF", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Authorized active staff/kitchen member required.")

        token = conn.execute(
            "SELECT id, token_no, qr_secret_hash, status FROM tokens WHERE order_id = ?",
            (order_id,),
        ).fetchone()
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

        order = conn.execute("SELECT id, user_id, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if order["status"] != "READY":
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Order must be READY for collection, currently {order['status']}.",
                {"current_status": order["status"]},
            )

        conn.execute(
            "UPDATE tokens SET status = 'COLLECTED', collected_by = ?, collected_at = ? WHERE id = ?",
            (staff_actor_id, now, token["id"]),
        )
        conn.execute("UPDATE orders SET status = 'COLLECTED', updated_at = ? WHERE id = ?", (now, order_id))
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, source, created_at)
            VALUES (?, 'READY', 'COLLECTED', ?, 'Order collected via QR verification', ?, ?)
            """,
            (order_id, staff_actor_id, source, now),
        )

        inv_rows = conn.execute(
            "SELECT id, menu_item_id, quantity FROM inventory_reservations WHERE order_id = ? AND status = 'RESERVED'",
            (order_id,),
        ).fetchall()
        for ir in inv_rows:
            qty = int(ir["quantity"])
            mid = int(ir["menu_item_id"])
            upd = conn.execute(
                """
                UPDATE inventory
                SET on_hand = on_hand - ?, reserved = reserved - ?, updated_at = ?
                WHERE menu_item_id = ? AND on_hand >= ? AND reserved >= ?
                """,
                (qty, qty, now, mid, qty, qty),
            )
            if upd.rowcount == 0:
                raise SmartCanteenDBError("OUT_OF_STOCK", "Inventory state inconsistent on collection.")
            conn.execute("UPDATE inventory_reservations SET status = 'CONSUMED', updated_at = ? WHERE id = ?", (now, ir["id"]))
            conn.execute(
                """
                INSERT INTO inventory_movements (
                    menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                )
                VALUES (?, 'CONSUME', ?, 'ORDER', ?, 'Order collected', ?, ?)
                """,
                (mid, qty, order_id, staff_actor_id, now),
            )

        conn.execute(
            "UPDATE slot_reservations SET status = 'COLLECTED', updated_at = ? WHERE order_id = ? AND status = 'CONFIRMED'",
            (now, order_id),
        )
        conn.execute(
            "UPDATE workload_reservations SET status = 'CONSUMED' WHERE order_id = ? AND status IN ('RESERVED', 'CONFIRMED')",
            (order_id,),
        )
        conn.execute(
            """
            UPDATE station_assignments
            SET status = 'COMPLETED'
            WHERE order_item_id IN (SELECT id FROM order_items WHERE order_id = ?)
              AND status IN ('PENDING', 'IN_PROGRESS')
            """,
            (order_id,),
        )

        cfg_col = conn.execute(
            "SELECT value FROM system_config WHERE key = 'reliability.collected_delta'"
        ).fetchone()
        col_delta = int(cfg_col["value"]) if cfg_col else 5
        rel_row = conn.execute(
            "SELECT score FROM user_reliability WHERE user_id = ?", (order["user_id"],)
        ).fetchone()
        if rel_row is not None:
            old_score = int(rel_row["score"])
            new_score = max(0, min(100, old_score + col_delta))
            conn.execute(
                "UPDATE user_reliability SET score = ?, updated_at = ? WHERE user_id = ?",
                (new_score, now, order["user_id"]),
            )
            conn.execute(
                "INSERT INTO reliability_events (user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at) "
                "VALUES (?, ?, 'COLLECTED', ?, ?, 'Order collected via QR', ?, ?)",
                (order["user_id"], order_id, new_score - old_score, new_score, staff_actor_id, now),
            )

    return {
        "order_id": order_id,
        "token_no": int(token["token_no"]),
        "status": "COLLECTED",
        "collected_at": now,
    }


def mark_order_wasted(
    conn: sqlite3.Connection,
    order_id: int,
    actor_id: int,
    reason: str = "Food safety deadline exceeded",
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Transition READY or NO_SHOW_FLAGGED order to WASTED and permanently consume reserved stock."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required to waste an order.")

        order = conn.execute("SELECT id, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        old_status = order["status"]
        if old_status not in ("READY", "NO_SHOW_FLAGGED"):
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot waste order in status {old_status}.")

        conn.execute("UPDATE orders SET status = 'WASTED', updated_at = ? WHERE id = ?", (now, order_id))
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (?, ?, 'WASTED', ?, ?, ?)
            """,
            (order_id, old_status, actor_id, reason, now),
        )
        conn.execute("UPDATE tokens SET status = 'EXPIRED' WHERE order_id = ? AND status = 'ACTIVE'", (order_id,))
        conn.execute(
            "UPDATE no_show_records SET status = 'WASTED', resolution = ? WHERE order_id = ? AND status = 'FLAGGED'",
            (reason, order_id),
        )

        inv_rows = conn.execute(
            "SELECT id, menu_item_id, quantity FROM inventory_reservations WHERE order_id = ? AND status = 'RESERVED'",
            (order_id,),
        ).fetchall()
        for ir in inv_rows:
            qty = int(ir["quantity"])
            mid = int(ir["menu_item_id"])
            conn.execute(
                """
                UPDATE inventory
                SET on_hand = on_hand - ?, reserved = reserved - ?, updated_at = ?
                WHERE menu_item_id = ? AND on_hand >= ? AND reserved >= ?
                """,
                (qty, qty, now, mid, qty, qty),
            )
            conn.execute("UPDATE inventory_reservations SET status = 'CONSUMED', updated_at = ? WHERE id = ?", (now, ir["id"]))
            conn.execute(
                """
                INSERT INTO inventory_movements (
                    menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                )
                VALUES (?, 'WASTE', ?, 'ORDER', ?, ?, ?, ?)
                """,
                (mid, qty, order_id, reason, actor_id, now),
            )
        _record_audit(conn, actor_id, "WASTE_ORDER", "orders", order_id, {"status": old_status}, {"status": "WASTED"})
    return {"order_id": order_id, "status": "WASTED"}


# ============================================================================
# NO-SHOW & FOOD RESCUE (PHASE F)
# ============================================================================

def process_no_show(
    conn: sqlite3.Connection,
    order_id: int,
    actor_id: int,
    reliability_penalty: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Flag a READY order as NO_SHOW_FLAGGED only after slot ends_at + grace_min."""
    if reliability_penalty is not None and reliability_penalty > 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "reliability_penalty must be <= 0.")
    now = now_utc or utc_now_iso()

    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "STAFF", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Authorized staff/kitchen/admin required to process no-show.")

        order = conn.execute(
            "SELECT id, user_id, status, pickup_slot_id FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if order["status"] != "READY":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Only READY orders can be flagged as no-show, got {order['status']}.")
        if order["pickup_slot_id"] is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Order has no pickup_slot_id.")

        slot = conn.execute("SELECT ends_at FROM pickup_slots WHERE id = ?", (order["pickup_slot_id"],)).fetchone()
        cfg_grace = conn.execute("SELECT value FROM system_config WHERE key = 'grace_min'").fetchone()
        grace_min = int(cfg_grace["value"]) if cfg_grace else 10
        scheduled_pickup_at = slot["ends_at"]
        grace_deadline_at = _add_seconds_iso(scheduled_pickup_at, grace_min * 60)

        if now < grace_deadline_at:
            raise SmartCanteenDBError(
                "VALIDATION_ERROR",
                "Cannot mark order as no-show before grace deadline.",
                {"grace_deadline_at": grace_deadline_at, "now": now},
            )

        conn.execute("UPDATE orders SET status = 'NO_SHOW_FLAGGED', updated_at = ? WHERE id = ?", (now, order_id))
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, created_at)
            VALUES (?, 'READY', 'NO_SHOW_FLAGGED', ?, 'No-show after grace period', ?)
            """,
            (order_id, actor_id, now),
        )
        conn.execute("UPDATE tokens SET status = 'EXPIRED' WHERE order_id = ? AND status = 'ACTIVE'", (order_id,))
        if reliability_penalty is None:
            cfg_pen = conn.execute(
                "SELECT value FROM system_config WHERE key = 'reliability.no_show_delta'"
            ).fetchone()
            eff_penalty = int(cfg_pen["value"]) if cfg_pen else -15
        else:
            eff_penalty = int(reliability_penalty)
        cur_ns = conn.execute(
            """
            INSERT INTO no_show_records (
                order_id, user_id, scheduled_pickup_at, grace_deadline_at, detected_at,
                status, reliability_impact, resolution, created_at
            )
            VALUES (?, ?, ?, ?, ?, 'FLAGGED', ?, 'Pending rescue or waste', ?)
            """,
            (order_id, order["user_id"], scheduled_pickup_at, grace_deadline_at, now, eff_penalty, now),
        )
        rel_ns = conn.execute(
            "SELECT score FROM user_reliability WHERE user_id = ?", (order["user_id"],)
        ).fetchone()
        old_ns = int(rel_ns["score"]) if rel_ns else 100
        new_ns = max(0, min(100, old_ns + eff_penalty))
        conn.execute(
            "UPDATE user_reliability SET score = ?, updated_at = ? WHERE user_id = ?",
            (new_ns, now, order["user_id"]),
        )
        conn.execute(
            "INSERT INTO reliability_events (user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at) "
            "VALUES (?, ?, 'NO_SHOW', ?, ?, 'No-show after grace period', ?, ?)",
            (order["user_id"], order_id, new_ns - old_ns, new_ns, actor_id, now),
        )
        conn.execute(
            """
            INSERT INTO notifications (
                user_id, notification_type, title, message, reference_type, reference_id, created_at
            )
            VALUES (?, 'NO_SHOW_ALERT', 'Missed Pickup Window', ?, 'ORDER', ?, ?)
            """,
            (order["user_id"], f"Order #{order_id} was marked as a no-show after the grace period.", order_id, now),
        )
        _record_audit(conn, actor_id, "NO_SHOW_FLAG", "orders", order_id, {"status": "READY"}, {"status": "NO_SHOW_FLAGGED"})

    return {
        "no_show_id": int(cur_ns.lastrowid),
        "order_id": order_id,
        "grace_deadline_at": grace_deadline_at,
        "status": "FLAGGED",
    }


def create_rescue_offer(
    conn: sqlite3.Connection,
    order_item_id: int,
    price_paise: int,
    actor_id: int,
    expires_in_min: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """
    Create a discounted rescue offer using server-authoritative food-safety
    hold limits (`menu_items.max_hold_minutes`). Never trusts frontend deadlines.
    """
    if price_paise < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Rescue price cannot be negative.")
    now = now_utc or utc_now_iso()

    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required to create rescue offer.")

        row = conn.execute(
            """
            SELECT oi.id, oi.order_id, oi.item_name_snapshot, oi.qty,
                   o.status AS order_status, o.updated_at AS ready_ref_ts,
                   mi.max_hold_minutes
            FROM order_items oi
            JOIN orders o ON o.id = oi.order_id
            JOIN menu_items mi ON mi.id = oi.menu_item_id
            WHERE oi.id = ?
            """,
            (order_item_id,),
        ).fetchone()
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"order_item_id={order_item_id} not found.")
        if row["order_status"] not in ("NO_SHOW_FLAGGED", "READY"):
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Rescue offers require READY or NO_SHOW_FLAGGED order.")
        if int(row["qty"]) <= 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Order item quantity must be positive.")

        existing_active = conn.execute(
            "SELECT id, status FROM rescue_offers WHERE order_item_id = ? AND status IN ('OPEN', 'CLAIMED') LIMIT 1",
            (order_item_id,),
        ).fetchone()
        if existing_active is not None:
            raise SmartCanteenDBError(
                "IDEMPOTENCY_CONFLICT",
                f"An active ({existing_active['status']}) rescue offer already exists for order_item_id={order_item_id}.",
                {
                    "order_item_id": order_item_id,
                    "existing_offer_id": int(existing_active["id"]),
                    "existing_status": existing_active["status"],
                },
            )

        # Authoritative food-safety deadline from trusted DB metadata
        safe_until = _add_seconds_iso(row["ready_ref_ts"], int(row["max_hold_minutes"]) * 60)
        if safe_until <= now:
            raise SmartCanteenDBError("OFFER_EXPIRED", "Food-safety hold limit already exceeded.")

        if expires_in_min is not None:
            candidate_exp = _add_seconds_iso(now, int(expires_in_min) * 60)
            expires_at = min(candidate_exp, safe_until)
        else:
            expires_at = safe_until

        try:
            cur = conn.execute(
                """
                INSERT INTO rescue_offers (
                    order_item_id, item_name, qty, price_paise, safe_until, expires_at, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (order_item_id, row["item_name_snapshot"], row["qty"], price_paise, safe_until, expires_at, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError(
                "IDEMPOTENCY_CONFLICT",
                f"Duplicate active rescue offer prevented for order_item_id={order_item_id}.",
                {"order_item_id": order_item_id},
            ) from exc
        offer_id = int(cur.lastrowid)
        _record_audit(
            conn,
            actor_id,
            "CREATE_RESCUE_OFFER",
            "rescue_offers",
            offer_id,
            None,
            {"order_item_id": order_item_id, "safe_until": safe_until, "price_paise": price_paise},
        )
    return {
        "offer_id": offer_id,
        "item_name": row["item_name_snapshot"],
        "price_paise": price_paise,
        "safe_until": safe_until,
        "expires_at": expires_at,
        "status": "OPEN",
    }


def list_open_rescue_offers(conn: sqlite3.Connection, now_utc: str | None = None) -> list[dict[str, Any]]:
    now = now_utc or utc_now_iso()
    rows = conn.execute(
        """
        SELECT id, order_item_id, item_name, qty, price_paise, safe_until, expires_at, status, created_at
        FROM rescue_offers
        WHERE status = 'OPEN' AND expires_at > ? AND safe_until > ?
        ORDER BY expires_at
        """,
        (now, now),
    ).fetchall()
    return [dict(r) for r in rows]


def claim_rescue_offer(
    conn: sqlite3.Connection,
    offer_id: int,
    user_id: int,
    now_utc: str | None = None,
    retry_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Transaction F: Atomically claim an OPEN food rescue offer before expiry and food-safety deadline."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn, stats=retry_stats):
        user = conn.execute("SELECT id, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required to claim rescue offer.")

        offer = conn.execute(
            """
            SELECT ro.id, ro.order_item_id, ro.status, ro.expires_at, ro.safe_until, ro.price_paise, ro.item_name,
                   oi.order_id
            FROM rescue_offers ro
            JOIN order_items oi ON oi.id = ro.order_item_id
            WHERE ro.id = ?
            """,
            (offer_id,),
        ).fetchone()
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

        upd = conn.execute(
            """
            UPDATE rescue_offers
            SET status = 'CLAIMED', claimed_by = ?
            WHERE id = ? AND status = 'OPEN' AND expires_at > ? AND safe_until > ?
            """,
            (user_id, offer_id, now, now),
        )
        if upd.rowcount == 0:
            raise SmartCanteenDBError("OFFER_TAKEN", "Rescue offer was claimed concurrently.")

        cur_claim = conn.execute(
            "INSERT INTO rescue_claims (offer_id, user_id, claimed_at) VALUES (?, ?, ?)",
            (offer_id, user_id, now),
        )
        conn.execute(
            "UPDATE no_show_records SET status = 'RESCUED', resolution = ? WHERE order_id = ? AND status = 'FLAGGED'",
            (f"Rescued via offer #{offer_id}", offer["order_id"]),
        )
        _record_audit(
            conn,
            user_id,
            "CLAIM_RESCUE_OFFER",
            "rescue_offers",
            offer_id,
            {"status": "OPEN"},
            {"status": "CLAIMED", "claimed_by": user_id},
        )
        conn.execute(
            """
            INSERT INTO notifications (
                user_id, notification_type, title, message, reference_type, reference_id, created_at
            )
            VALUES (?, 'RESCUE_OFFER', 'Rescue Offer Claimed', ?, 'RESCUE_OFFER', ?, ?)
            """,
            (user_id, f"You claimed rescue offer '{offer['item_name']}'.", offer_id, now),
        )

    return {
        "claim_id": int(cur_claim.lastrowid),
        "offer_id": offer_id,
        "user_id": user_id,
        "status": "CLAIMED",
        "claimed_at": now,
    }


# ============================================================================
# GEMINI AI SECURITY HELPERS (PHASE G)
# ============================================================================

def create_ai_conversation(
    conn: sqlite3.Connection,
    user_id: int,
    session_reference: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Create a user-owned AI conversation session."""
    now = now_utc or utc_now_iso()
    sess_ref = session_reference or f"ai-{user_id}-{secrets.token_hex(8)}"
    with begin_immediate(conn):
        user = conn.execute("SELECT id, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required.")
        try:
            cur = conn.execute(
                "INSERT INTO ai_conversations (user_id, session_reference, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (user_id, sess_ref, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "session_reference already exists.") from exc
    return {"conversation_id": int(cur.lastrowid), "user_id": user_id, "session_reference": sess_ref, "created_at": now}


def list_user_ai_conversations(conn: sqlite3.Connection, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, user_id, session_reference, created_at, updated_at FROM ai_conversations WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def append_ai_message(
    conn: sqlite3.Connection,
    conversation_id: int,
    user_id: int,
    sender_type: str,
    message: str,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Append a message to an AI conversation after verifying ownership."""
    if sender_type not in ("USER", "ASSISTANT", "SYSTEM"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid sender_type: {sender_type}")
    if not message or not message.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "Message cannot be empty.")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        conv = conn.execute("SELECT id, user_id FROM ai_conversations WHERE id = ?", (conversation_id,)).fetchone()
        if conv is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
        if int(conv["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot append to another user's AI conversation.")
        cur = conn.execute(
            "INSERT INTO ai_messages (conversation_id, sender_type, message, created_at) VALUES (?, ?, ?, ?)",
            (conversation_id, sender_type, message, now),
        )
        conn.execute("UPDATE ai_conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
    return {"message_id": int(cur.lastrowid), "conversation_id": conversation_id, "sender_type": sender_type, "created_at": now}


def get_ai_conversation(
    conn: sqlite3.Connection,
    conversation_id: int,
    user_id: int,
) -> dict[str, Any]:
    """Fetch an AI conversation and messages only if owned by `user_id`."""
    conv = conn.execute("SELECT * FROM ai_conversations WHERE id = ?", (conversation_id,)).fetchone()
    if conv is None:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
    if int(conv["user_id"]) != int(user_id):
        raise SmartCanteenDBError("FORBIDDEN", "Cannot access another user's AI conversation.")
    msgs = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM ai_messages WHERE conversation_id = ? ORDER BY created_at, id", (conversation_id,)
        ).fetchall()
    ]
    return {**dict(conv), "messages": msgs}


def create_ai_pending_action(
    conn: sqlite3.Connection,
    user_id: int,
    tool: str,
    args_dict: dict[str, Any],
    ttl_sec: int = 300,
    now_utc: str | None = None,
    conversation_id: int | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    expires_at = _add_seconds_iso(now, ttl_sec)
    with begin_immediate(conn):
        user = conn.execute("SELECT id, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required.")
        if conversation_id is not None:
            conv = conn.execute(
                "SELECT id, user_id FROM ai_conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if conv is None:
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
            if int(conv["user_id"]) != int(user_id):
                raise SmartCanteenDBError("FORBIDDEN", "Cannot attach pending action to another user's conversation.")
        cur = conn.execute(
            """
            INSERT INTO ai_pending_actions (user_id, conversation_id, tool, args_json, status, expires_at, created_at)
            VALUES (?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (user_id, conversation_id, tool, json.dumps(args_dict, sort_keys=True), expires_at, now),
        )
    return {
        "pending_action_id": int(cur.lastrowid),
        "user_id": user_id,
        "conversation_id": conversation_id,
        "tool": tool,
        "status": "PENDING",
        "expires_at": expires_at,
    }


def get_conversation_pending_actions(
    conn: sqlite3.Connection,
    conversation_id: int,
    user_id: int,
) -> list[dict[str, Any]]:
    """Retrieve all pending/confirmed/cancelled/expired actions linked to a user-owned conversation."""
    conv = conn.execute("SELECT id, user_id FROM ai_conversations WHERE id = ?", (conversation_id,)).fetchone()
    if conv is None:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Conversation {conversation_id} not found.")
    if int(conv["user_id"]) != int(user_id):
        raise SmartCanteenDBError("FORBIDDEN", "Cannot access another user's conversation actions.")
    rows = conn.execute(
        """
        SELECT id, user_id, conversation_id, tool, args_json, status, expires_at, created_at, confirmed_at, executed_at
        FROM ai_pending_actions
        WHERE conversation_id = ?
        ORDER BY created_at DESC, id DESC
        """,
        (conversation_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def cancel_ai_pending_action(
    conn: sqlite3.Connection,
    pending_action_id: int,
    user_id: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        pa = conn.execute("SELECT id, user_id, status FROM ai_pending_actions WHERE id = ?", (pending_action_id,)).fetchone()
        if pa is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Pending action not found.")
        if int(pa["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot cancel another user's AI action.")
        if pa["status"] != "PENDING":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Action already {pa['status']}.")
        conn.execute("UPDATE ai_pending_actions SET status = 'CANCELLED' WHERE id = ?", (pending_action_id,))
        conn.execute(
            """
            INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at)
            VALUES (?, 'CANCEL', 'DENIED', '{"reason":"User cancelled"}', ?)
            """,
            (pending_action_id, now),
        )
    return {"pending_action_id": pending_action_id, "status": "CANCELLED"}


def confirm_and_execute_ai_action(
    conn: sqlite3.Connection,
    pending_action_id: int,
    user_id: int,
    executor_fn: Callable[[sqlite3.Connection, int, str, dict[str, Any]], dict[str, Any]],
    now_utc: str | None = None,
) -> dict[str, Any]:
    """
    Safely confirm and execute a pending AI action inside a single atomic boundary:
    - Verifies ownership (`pa.user_id == user_id`)
    - Blocks CANCELLED, EXPIRED, already-CONFIRMED, or already-executed actions
    - Records SUCCESS/FAILED/EXPIRED/DENIED in `ai_action_logs`
    """
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        pa = conn.execute(
            "SELECT id, user_id, tool, args_json, status, expires_at, executed_at FROM ai_pending_actions WHERE id = ?",
            (pending_action_id,),
        ).fetchone()
        if pa is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Pending action not found.")
        if int(pa["user_id"]) != int(user_id):
            conn.execute(
                """
                INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at)
                VALUES (?, ?, 'DENIED', '{"error":"FORBIDDEN"}', ?)
                """,
                (pending_action_id, pa["tool"], now),
            )
            raise SmartCanteenDBError("FORBIDDEN", "Not authorized to confirm another user's AI action.")

        if pa["status"] == "CANCELLED":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Cancelled AI action cannot be executed.")
        if pa["status"] == "CONFIRMED" or pa["executed_at"] is not None:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "AI action has already been executed.")
        if pa["status"] == "EXPIRED" or pa["expires_at"] <= now:
            conn.execute("UPDATE ai_pending_actions SET status = 'EXPIRED' WHERE id = ?", (pending_action_id,))
            conn.execute(
                """
                INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at)
                VALUES (?, ?, 'EXPIRED', '{"error":"EXPIRED"}', ?)
                """,
                (pending_action_id, pa["tool"], now),
            )
            raise SmartCanteenDBError("RESERVATION_EXPIRED", "AI pending action has expired.")

        args = json.loads(pa["args_json"])
        result = executor_fn(conn, user_id, pa["tool"], args)

        conn.execute(
            """
            UPDATE ai_pending_actions
            SET status = 'CONFIRMED', confirmed_at = ?, executed_at = ?
            WHERE id = ? AND status = 'PENDING' AND executed_at IS NULL
            """,
            (now, now, pending_action_id),
        )
        conn.execute(
            """
            INSERT INTO ai_action_logs (pending_action_id, action, result_status, result_json, created_at)
            VALUES (?, ?, 'SUCCESS', ?, ?)
            """,
            (pending_action_id, pa["tool"], json.dumps(result, sort_keys=True), now),
        )
        _record_audit(conn, user_id, "EXECUTE_AI_ACTION", "ai_pending_actions", pending_action_id, None, result)
    return {"pending_action_id": pending_action_id, "status": "CONFIRMED", "result": result}


# ============================================================================
# NOTIFICATIONS, FEEDBACK, COMPLAINTS & ANALYTICS (PHASE M)
# ============================================================================

def get_user_notifications(
    conn: sqlite3.Connection,
    user_id: int,
    unread_only: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    extra = "AND is_read = 0" if unread_only else ""
    rows = conn.execute(
        f"""
        SELECT id, notification_type, title, message, reference_type, reference_id, is_read, created_at, read_at
        FROM notifications
        WHERE user_id = ? {extra}
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_notification_read(
    conn: sqlite3.Connection,
    notification_id: int,
    user_id: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        upd = conn.execute(
            "UPDATE notifications SET is_read = 1, read_at = ? WHERE id = ? AND user_id = ?",
            (now, notification_id, user_id),
        )
        if upd.rowcount == 0:
            raise SmartCanteenDBError("FORBIDDEN", "Notification not found for user.")
    return {"notification_id": notification_id, "is_read": 1, "read_at": now}


def submit_feedback(
    conn: sqlite3.Connection,
    user_id: int,
    order_id: int,
    rating: int,
    comments: str | None = None,
) -> dict[str, Any]:
    if rating < 1 or rating > 5:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Rating must be between 1 and 5.")
    now = utc_now_iso()
    with begin_immediate(conn):
        order = conn.execute("SELECT user_id, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(order["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot rate another user's order.")
        try:
            cur = conn.execute(
                "INSERT INTO feedback (user_id, order_id, rating, comments, created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, order_id, rating, comments, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Feedback already submitted for order.") from exc
    return {"feedback_id": int(cur.lastrowid), "order_id": order_id, "rating": rating}


def create_complaint(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        if order_id is not None:
            order = conn.execute("SELECT user_id FROM orders WHERE id = ?", (order_id,)).fetchone()
            if order is None:
                raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
            if int(order["user_id"]) != int(user_id):
                raise SmartCanteenDBError("FORBIDDEN", "Cannot file complaint on another user's order.")
        cur = conn.execute(
            """
            INSERT INTO complaints (user_id, order_id, category, description, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'OPEN', ?, ?)
            """,
            (user_id, order_id, category, description.strip(), now, now),
        )
    return {"complaint_id": int(cur.lastrowid), "status": "OPEN"}


def withdraw_rescue_offer(
    conn: sqlite3.Connection,
    offer_id: int,
    actor_id: int,
    reason: str = "Withdrawn by kitchen",
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Withdraw an OPEN rescue offer before it is claimed."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        offer = conn.execute("SELECT id, status FROM rescue_offers WHERE id = ?", (offer_id,)).fetchone()
        if offer is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Rescue offer {offer_id} not found.")
        if offer["status"] != "OPEN":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot withdraw offer in status {offer['status']}.")
        conn.execute("UPDATE rescue_offers SET status = 'WITHDRAWN' WHERE id = ? AND status = 'OPEN'", (offer_id,))
        _record_audit(conn, actor_id, "WITHDRAW_RESCUE_OFFER", "rescue_offers", offer_id, {"status": "OPEN"}, {"status": "WITHDRAWN", "reason": reason, "at": now})
    return {"offer_id": offer_id, "status": "WITHDRAWN"}


def record_rescue_recovery_refund(
    conn: sqlite3.Connection,
    offer_id: int,
    actor_id: int,
    recovery_refund_paise: int,
    reason: str = "Food rescue resale recovery refund",
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Record a policy-permitted partial/full recovery refund to the original payer after rescue resale."""
    if recovery_refund_paise <= 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "recovery_refund_paise must be positive.")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        row = conn.execute(
            """
            SELECT ro.id, ro.status, oi.order_id, o.user_id AS original_user_id
            FROM rescue_offers ro
            JOIN order_items oi ON oi.id = ro.order_item_id
            JOIN orders o ON o.id = oi.order_id
            WHERE ro.id = ?
            """,
            (offer_id,),
        ).fetchone()
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Rescue offer {offer_id} not found.")
        if row["status"] != "CLAIMED":
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Recovery refund requires a CLAIMED rescue offer.")

        pay = conn.execute(
            "SELECT id, amount_paise, status FROM payments WHERE order_id = ? AND status IN ('SUCCEEDED', 'PARTIALLY_REFUNDED')",
            (row["order_id"],),
        ).fetchone()
        if pay is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "No refundable payment found for source order.")

        idem_key = f"rescue-recovery-{offer_id}"
        existing_ref = conn.execute("SELECT id, amount_paise FROM refunds WHERE idempotency_key = ?", (idem_key,)).fetchone()
        if existing_ref is not None:
            return {"refund_id": int(existing_ref["id"]), "offer_id": offer_id, "amount_paise": int(existing_ref["amount_paise"]), "idempotent_replay": True}

        try:
            cur_ref = conn.execute(
                """
                INSERT INTO refunds (payment_id, order_id, amount_paise, reason, status, idempotency_key, created_at, processed_at)
                VALUES (?, ?, ?, ?, 'PROCESSED', ?, ?, ?)
                """,
                (pay["id"], row["order_id"], recovery_refund_paise, f"{reason} (offer #{offer_id})" if reason == "Food rescue resale recovery refund" else reason, idem_key, now, now),
            )
        except sqlite3.DatabaseError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", str(exc)) from exc

        total_ref = int(
            conn.execute(
                "SELECT COALESCE(SUM(amount_paise), 0) FROM refunds WHERE payment_id = ? AND status = 'PROCESSED'",
                (pay["id"],),
            ).fetchone()[0]
        )
        new_pay_status = "REFUNDED" if total_ref >= int(pay["amount_paise"]) else "PARTIALLY_REFUNDED"
        conn.execute("UPDATE payments SET status = ?, updated_at = ? WHERE id = ?", (new_pay_status, now, pay["id"]))
        conn.execute(
            "UPDATE no_show_records SET resolution = ? WHERE order_id = ?",
            (f"Rescued via offer #{offer_id}; recovery refund {recovery_refund_paise} paise", row["order_id"]),
        )
        conn.execute(
            """
            INSERT INTO notifications (user_id, notification_type, title, message, reference_type, reference_id, created_at)
            VALUES (?, 'REFUND_UPDATE', 'Rescue Recovery Credit', ?, 'ORDER', ?, ?)
            """,
            (row["original_user_id"], f"Order #{row['order_id']} rescued; {recovery_refund_paise} paise refunded.", row["order_id"], now),
        )
        _record_audit(conn, actor_id, "RESCUE_RECOVERY_REFUND", "refunds", cur_ref.lastrowid, None, {"offer_id": offer_id, "amount_paise": recovery_refund_paise})
    return {"refund_id": int(cur_ref.lastrowid), "offer_id": offer_id, "order_id": int(row["order_id"]), "amount_paise": recovery_refund_paise, "idempotent_replay": False}


# ============================================================================
# BITA SCHEDULING, CAMPUS PLANNER & SMART KITCHEN HELPERS (PHASE 4)
# ============================================================================

def save_bita_decision(
    conn: sqlite3.Connection,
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
    """Persist backend-computed BITA scheduling inputs, priority breakdown, and reasoning."""
    ts = decided_at or utc_now_iso()
    if not reasoning or not reasoning.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "BITA reasoning is required.")
    with begin_immediate(conn):
        user = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", f"User {user_id} not found.")
        order = conn.execute("SELECT id, user_id FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if int(order["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Order does not belong to user.")
        if selected_slot_id is not None:
            slot = conn.execute("SELECT id FROM pickup_slots WHERE id = ?", (selected_slot_id,)).fetchone()
            if slot is None:
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Slot {selected_slot_id} not found.")

        rel_row = conn.execute("SELECT score FROM user_reliability WHERE user_id = ?", (user_id,)).fetchone()
        rel_snap = int(rel_row["score"]) if rel_row else 100
        cur = conn.execute(
            """
            INSERT INTO bita_decision_logs (
                user_id, order_id, slack_min, base_priority, urgency_boost,
                reliability_adjustment, reliability_score_snapshot, aging_adjustment,
                final_priority, feasible, selected_slot_id, candidate_slots_json, reasoning, decided_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        "decision_id": int(cur.lastrowid),
        "user_id": user_id,
        "order_id": order_id,
        "final_priority": float(final_priority),
        "feasible": bool(feasible),
        "selected_slot_id": selected_slot_id,
        "reliability_score_snapshot": rel_snap,
        "decided_at": ts,
    }


def get_user_bita_decisions(conn: sqlite3.Connection, user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.*, ps.service_date, ps.lane, ps.starts_at
        FROM bita_decision_logs b
        LEFT JOIN pickup_slots ps ON ps.id = b.selected_slot_id
        WHERE b.user_id = ?
        ORDER BY b.decided_at DESC, b.id DESC
        LIMIT ?
        """,
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def get_slot_bita_decisions(conn: sqlite3.Connection, slot_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.*, u.name AS user_name, u.role AS user_role
        FROM bita_decision_logs b
        JOIN users u ON u.id = b.user_id
        WHERE b.selected_slot_id = ?
        ORDER BY b.final_priority DESC, b.decided_at ASC
        """,
        (slot_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_bita_admin_report(
    conn: sqlite3.Connection,
    service_date: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if service_date:
        rows = conn.execute(
            """
            SELECT b.*, ps.service_date, ps.lane, ps.starts_at
            FROM bita_decision_logs b
            LEFT JOIN pickup_slots ps ON ps.id = b.selected_slot_id
            WHERE ps.service_date = ?
            ORDER BY b.decided_at DESC
            LIMIT ?
            """,
            (service_date, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT b.*, ps.service_date, ps.lane, ps.starts_at
            FROM bita_decision_logs b
            LEFT JOIN pickup_slots ps ON ps.id = b.selected_slot_id
            ORDER BY b.decided_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def _validate_hhmm(value: str, field_name: str) -> str:
    try:
        datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise SmartCanteenDBError("VALIDATION_ERROR", f"{field_name} must be HH:MM (24h), got '{value}'.") from exc
    return value


def create_timetable_entry(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        user = conn.execute("SELECT id, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None or int(user["is_active"]) != 1:
            raise SmartCanteenDBError("UNAUTHORIZED", "Active user required.")
        try:
            cur = conn.execute(
                """
                INSERT INTO timetable_entries (
                    user_id, day_of_week, course_code, starts_at_local, ends_at_local, building, is_active, block_type, walk_minutes, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                """,
                (user_id, day_of_week, course_code.strip(), starts_at_local, ends_at_local, building, block_type, int(walk_minutes), now, now),
            )
        except sqlite3.DatabaseError as exc:
            if "TIMETABLE_OVERLAP" in str(exc):
                raise SmartCanteenDBError("VALIDATION_ERROR", "Timetable entry overlaps with an existing active class.") from exc
            raise
    return {"entry_id": int(cur.lastrowid), "user_id": user_id, "day_of_week": day_of_week, "course_code": course_code.strip(), "starts_at_local": starts_at_local, "ends_at_local": ends_at_local, "building": building, "is_active": 1, "block_type": block_type, "walk_minutes": int(walk_minutes)}


def update_timetable_entry(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        existing = conn.execute("SELECT * FROM timetable_entries WHERE id = ?", (entry_id,)).fetchone()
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
        try:
            conn.execute(
                """
                UPDATE timetable_entries
                SET day_of_week = ?, course_code = ?, starts_at_local = ?, ends_at_local = ?, building = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_dow, new_code, new_start, new_end, new_bldg, now, entry_id),
            )
        except sqlite3.DatabaseError as exc:
            if "TIMETABLE_OVERLAP" in str(exc):
                raise SmartCanteenDBError("VALIDATION_ERROR", "Updated timetable overlaps with an existing active class.") from exc
            raise
    return {"entry_id": entry_id, "user_id": user_id, "day_of_week": new_dow, "course_code": new_code, "starts_at_local": new_start, "ends_at_local": new_end, "building": new_bldg, "is_active": int(existing["is_active"])}


def deactivate_timetable_entry(
    conn: sqlite3.Connection,
    entry_id: int,
    user_id: int,
    hard_delete: bool = False,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        existing = conn.execute("SELECT id, user_id, is_active FROM timetable_entries WHERE id = ?", (entry_id,)).fetchone()
        if existing is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Timetable entry {entry_id} not found.")
        if int(existing["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot delete another user's timetable entry.")
        if hard_delete:
            conn.execute("DELETE FROM timetable_entries WHERE id = ?", (entry_id,))
            return {"entry_id": entry_id, "deleted": True}
        conn.execute("UPDATE timetable_entries SET is_active = 0, updated_at = ? WHERE id = ?", (now, entry_id))
        return {"entry_id": entry_id, "is_active": 0}


def get_user_timetable_for_date(
    conn: sqlite3.Connection,
    user_id: int,
    service_date: str,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    try:
        dow = datetime.strptime(service_date, "%Y-%m-%d").weekday()
    except ValueError as exc:
        raise SmartCanteenDBError("VALIDATION_ERROR", "service_date must be YYYY-MM-DD.") from exc
    active_filter = "" if include_inactive else "AND is_active = 1"
    rows = conn.execute(
        f"""
        SELECT id, user_id, day_of_week, course_code, starts_at_local, ends_at_local, building, is_active, block_type, walk_minutes, created_at, updated_at
        FROM timetable_entries
        WHERE user_id = ? AND day_of_week = ? {active_filter}
        ORDER BY starts_at_local
        """,
        (user_id, dow),
    ).fetchall()
    return [dict(r) for r in rows]


def get_break_periods(
    conn: sqlite3.Connection,
    service_date: str,
    target_role: str | None = None,
) -> list[dict[str, Any]]:
    if target_role:
        rows = conn.execute(
            """
            SELECT id, name, service_date, starts_at, ends_at, target_role, created_at
            FROM break_periods
            WHERE service_date = ? AND target_role IN (?, 'ALL')
            ORDER BY starts_at
            """,
            (service_date, target_role),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, name, service_date, starts_at, ends_at, target_role, created_at FROM break_periods WHERE service_date = ? ORDER BY starts_at",
            (service_date,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_scheduling_rules(conn: sqlite3.Connection, only_active: bool = True) -> list[dict[str, Any]]:
    where = "WHERE is_active = 1" if only_active else ""
    rows = conn.execute(
        f"SELECT id, rule_name, weight, parameters_json, is_active, updated_at FROM scheduling_rules {where} ORDER BY rule_name"
    ).fetchall()
    return [dict(r) for r in rows]


def create_station_assignments_for_order(
    conn: sqlite3.Connection,
    order_id: int,
    actor_id: int,
    now_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Create idempotent station_assignments for every order_item using preparation snapshots."""
    now = now_utc or utc_now_iso()
    created: list[dict[str, Any]] = []
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN", "STAFF"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN, STAFF, or ADMIN required.")
        order = conn.execute("SELECT id, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        if order["status"] not in ("CONFIRMED", "PREPARING"):
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", f"Cannot assign stations in status {order['status']}.")

        stations = {r["station_name"]: int(r["id"]) for r in conn.execute("SELECT id, station_name FROM kitchen_stations").fetchall()}
        oi_rows = conn.execute("SELECT id, qty, preparation_snapshot_json FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
        for oi in oi_rows:
            snap = json.loads(oi["preparation_snapshot_json"])
            for res in snap.get("resources", []):
                st_id = stations.get(res["station_name"])
                if st_id is None:
                    continue
                assigned_sec = int(res["workload_sec_per_unit"]) * int(oi["qty"])
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO station_assignments (order_item_id, station_id, assigned_workload_sec, status, created_at)
                    VALUES (?, ?, ?, 'PENDING', ?)
                    """,
                    (oi["id"], st_id, assigned_sec, now),
                )
                if cur.rowcount > 0:
                    created.append({"assignment_id": int(cur.lastrowid), "order_item_id": int(oi["id"]), "station_id": st_id, "assigned_workload_sec": assigned_sec})
    return created


def create_preparation_batch(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        st = conn.execute("SELECT id FROM kitchen_stations WHERE station_name = ?", (station_name,)).fetchone()
        if st is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Unknown station {station_name}.")
        slot = conn.execute("SELECT id FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
        if slot is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Slot {slot_id} not found.")
        cur = conn.execute(
            """
            INSERT INTO preparation_batches (station_id, slot_id, status, planned_start_at, planned_end_at, created_at)
            VALUES (?, ?, 'PLANNED', ?, ?, ?)
            """,
            (st["id"], slot_id, planned_start_at, planned_end_at, now),
        )
    return {"batch_id": int(cur.lastrowid), "station_name": station_name, "slot_id": slot_id, "status": "PLANNED"}


def update_preparation_batch_status(
    conn: sqlite3.Connection,
    batch_id: int,
    status: str,
    actor_id: int,
) -> dict[str, Any]:
    if status not in ("PLANNED", "PREPARING", "READY", "COMPLETED", "CANCELLED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid batch status: {status}")
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN or ADMIN required.")
        upd = conn.execute("UPDATE preparation_batches SET status = ? WHERE id = ?", (status, batch_id))
        if upd.rowcount == 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Batch {batch_id} not found.")
    return {"batch_id": batch_id, "status": status}


def get_preparation_batches(
    conn: sqlite3.Connection,
    service_date: str | None = None,
    station_name: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if service_date:
        clauses.append("ps.service_date = ?")
        params.append(service_date)
    if station_name:
        clauses.append("ks.station_name = ?")
        params.append(station_name)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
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
    ).fetchall()
    return [dict(r) for r in rows]


def get_orders_approaching_deadline(
    conn: sqlite3.Connection,
    horizon_minutes: int = 15,
    now_utc: str | None = None,
) -> list[dict[str, Any]]:
    now = now_utc or utc_now_iso()
    cutoff = _add_seconds_iso(now, int(horizon_minutes) * 60)
    rows = conn.execute(
        """
        SELECT o.id AS order_id, o.user_id, o.lane, o.status, ps.service_date, ps.starts_at, ps.ends_at
        FROM orders o
        JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
        WHERE o.status IN ('CONFIRMED', 'PREPARING', 'READY')
          AND ps.starts_at <= ?
          AND ps.ends_at >= ?
        ORDER BY ps.starts_at, o.id
        """,
        (cutoff, now),
    ).fetchall()
    return [dict(r) for r in rows]


def update_order_status(
    conn: sqlite3.Connection,
    order_id: int,
    to_status: str,
    actor_id: int,
    reason: str = "Status updated",
    now_utc: str | None = None,
    source: str = "ONLINE",
) -> dict[str, Any]:
    """Advance an order across permitted kitchen states (e.g. CONFIRMED -> PREPARING -> READY)."""
    if to_status not in ("PREPARING", "READY"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Use dedicated helpers for status {to_status}.")
    if source not in ("ONLINE", "OFFLINE_SYNC"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid status history source: {source}")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("KITCHEN", "ADMIN", "STAFF"):
            raise SmartCanteenDBError("FORBIDDEN", "Active KITCHEN, STAFF, or ADMIN role required.")

        order = conn.execute("SELECT id, user_id, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise SmartCanteenDBError("ORDER_NOT_FOUND", f"Order {order_id} not found.")
        old_status = order["status"]
        if to_status not in ORDER_STATUS_TRANSITIONS.get(old_status, set()):
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Cannot transition order from {old_status} to {to_status}.",
                {"from_status": old_status, "to_status": to_status},
            )
        conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (to_status, now, order_id))
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (order_id, old_status, to_status, actor_id, reason, source, now),
        )
        if to_status == "READY":
            conn.execute(
                """
                INSERT INTO notifications (
                    user_id, notification_type, title, message, reference_type, reference_id, created_at
                )
                VALUES (?, 'ORDER_READY', 'Order Ready for Pickup', ?, 'ORDER', ?, ?)
                """,
                (order["user_id"], f"Order #{order_id} is ready at the counter.", order_id, now),
            )
    return {"order_id": order_id, "from_status": old_status, "status": to_status}


def get_kitchen_workload(conn: sqlite3.Connection, service_date: str) -> dict[str, Any]:
    """Return both per-slot and shared cross-lane physical kitchen workload for a service date."""
    shared = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM v_shared_kitchen_workload WHERE service_date = ? ORDER BY starts_at, station_name",
            (service_date,),
        ).fetchall()
    ]
    per_slot = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM v_kitchen_workload WHERE service_date = ? ORDER BY starts_at, lane, station_name",
            (service_date,),
        ).fetchall()
    ]
    return {"service_date": service_date, "shared_windows": shared, "per_slot": per_slot}


def get_preparation_queue(conn: sqlite3.Connection, service_date: str | None = None) -> list[dict[str, Any]]:
    """Return active CONFIRMED / PREPARING / READY orders ordered by pickup window."""
    if service_date:
        rows = conn.execute(
            """
            SELECT o.id AS order_id, o.lane, o.status, o.total_paise, ps.service_date, ps.starts_at, ps.ends_at
            FROM orders o
            JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
            WHERE ps.service_date = ? AND o.status IN ('CONFIRMED', 'PREPARING', 'READY')
            ORDER BY ps.starts_at, o.id
            """,
            (service_date,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT o.id AS order_id, o.lane, o.status, o.total_paise, ps.service_date, ps.starts_at, ps.ends_at
            FROM orders o
            LEFT JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
            WHERE o.status IN ('CONFIRMED', 'PREPARING', 'READY')
            ORDER BY ps.starts_at, o.id
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_audit_history(
    conn: sqlite3.Connection,
    entity: str | None = None,
    entity_id: str | int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if entity is not None and entity_id is not None:
        rows = conn.execute(
            "SELECT * FROM audit_logs WHERE entity = ? AND entity_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (entity, str(entity_id), limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM audit_logs ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_admin_analytics(
    conn: sqlite3.Connection,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Read-only operational analytics from safe SQL views using consistent campus-local service_date filtering."""
    date_clauses: list[str] = []
    date_params: list[Any] = []
    if start_date:
        date_clauses.append("service_date >= ?")
        date_params.append(start_date)
    if end_date:
        date_clauses.append("service_date <= ?")
        date_params.append(end_date)
    svc_where = f"WHERE {' AND '.join(date_clauses)}" if date_clauses else ""

    return {
        "daily_orders": [dict(r) for r in conn.execute(f"SELECT * FROM v_daily_orders {svc_where}", date_params).fetchall()],
        "revenue_summaries": [dict(r) for r in conn.execute(f"SELECT * FROM v_revenue_summaries {svc_where}", date_params).fetchall()],
        "order_status_summaries": [dict(r) for r in conn.execute("SELECT * FROM v_order_status_summaries").fetchall()],
        "lane_utilization": [dict(r) for r in conn.execute(f"SELECT * FROM v_lane_utilization {svc_where}", date_params).fetchall()],
        "shared_kitchen_workload": [dict(r) for r in conn.execute(f"SELECT * FROM v_shared_kitchen_workload {svc_where}", date_params).fetchall()],
        "food_rescue_performance": [dict(r) for r in conn.execute("SELECT * FROM v_food_rescue_performance").fetchall()],
        "no_show_statistics": [dict(r) for r in conn.execute("SELECT * FROM v_no_show_statistics").fetchall()],
        "simulation_comparisons": [dict(r) for r in conn.execute("SELECT * FROM v_simulation_comparisons").fetchall()],
    }


# ============================================================================
# SECONDARY ADMINISTRATION, SESSION, RESET & CONFIG HELPERS (PHASE 5C)
# ============================================================================

def create_user_session(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        user = conn.execute("SELECT id, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", "User not found.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Inactive user cannot create session.")
        try:
            cur = conn.execute(
                """
                INSERT INTO user_sessions (user_id, token_jti_hash, expires_at, user_agent, ip_address, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, token_jti_hash.strip(), expires_at, user_agent, ip_address, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Session token JTI already exists.") from exc
    return {"session_id": int(cur.lastrowid), "user_id": user_id, "expires_at": expires_at, "created_at": now}


def get_user_session(
    conn: sqlite3.Connection,
    token_jti_hash: str,
    now_utc: str | None = None,
) -> dict[str, Any] | None:
    now = now_utc or utc_now_iso()
    row = conn.execute(
        """
        SELECT s.id, s.user_id, s.expires_at, s.revoked_at, s.user_agent, s.ip_address, s.created_at,
               u.role, u.is_active
        FROM user_sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_jti_hash = ?
        """,
        (token_jti_hash,),
    ).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["is_valid"] = d["revoked_at"] is None and d["expires_at"] > now and int(d["is_active"]) == 1
    return d


def revoke_user_session(
    conn: sqlite3.Connection,
    token_jti_hash: str,
    user_id: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        row = conn.execute("SELECT id, user_id, revoked_at FROM user_sessions WHERE token_jti_hash = ?", (token_jti_hash,)).fetchone()
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Session not found.")
        if user_id is not None and int(row["user_id"]) != int(user_id):
            raise SmartCanteenDBError("FORBIDDEN", "Cannot revoke another user's session.")
        if row["revoked_at"] is None:
            conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE id = ?", (now, row["id"]))
    return {"session_id": int(row["id"]), "revoked_at": row["revoked_at"] or now}


def revoke_all_user_sessions(
    conn: sqlite3.Connection,
    user_id: int,
    now_utc: str | None = None,
) -> int:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        cur = conn.execute(
            "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
            (now, user_id),
        )
        return int(cur.rowcount)


def cleanup_expired_sessions(conn: sqlite3.Connection, now_utc: str | None = None) -> int:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        cur = conn.execute(
            "DELETE FROM user_sessions WHERE expires_at <= ? OR (revoked_at IS NOT NULL AND revoked_at <= ?)",
            (now, now),
        )
        return int(cur.rowcount)


def create_password_reset_token(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        user = conn.execute("SELECT id, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", "User not found.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Inactive user cannot reset password.")
        try:
            cur = conn.execute(
                "INSERT INTO password_reset_tokens (user_id, token_hash, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (user_id, token_hash.strip(), expires_at, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Reset token hash already exists.") from exc
    return {"reset_id": int(cur.lastrowid), "user_id": user_id, "expires_at": expires_at, "created_at": now}


def validate_password_reset_token(
    conn: sqlite3.Connection,
    token_hash: str,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    row = conn.execute(
        """
        SELECT prt.id, prt.user_id, prt.expires_at, prt.used_at, u.is_active
        FROM password_reset_tokens prt
        JOIN users u ON u.id = prt.user_id
        WHERE prt.token_hash = ?
        """,
        (token_hash,),
    ).fetchone()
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
    conn: sqlite3.Connection,
    token_hash: str,
    new_password_hash: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    if new_password_hash is not None and len(new_password_hash) < 20:
        raise SmartCanteenDBError("VALIDATION_ERROR", "new_password_hash must be a valid secure hash.")
    with begin_immediate(conn):
        row = conn.execute(
            """
            SELECT prt.id, prt.user_id, prt.expires_at, prt.used_at, u.is_active
            FROM password_reset_tokens prt
            JOIN users u ON u.id = prt.user_id
            WHERE prt.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if row is None:
            raise SmartCanteenDBError("UNAUTHORIZED", "Invalid password reset token.")
        if int(row["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Account is inactive.")
        if row["used_at"] is not None:
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Password reset token has already been used.")
        if row["expires_at"] <= now:
            raise SmartCanteenDBError("RESERVATION_EXPIRED", "Password reset token has expired.")

        upd = conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE id = ? AND used_at IS NULL AND expires_at > ?",
            (now, row["id"], now),
        )
        if upd.rowcount == 0:
            raise SmartCanteenDBError("INVALID_ORDER_STATUS", "Password reset token could not be consumed.")
        uid = int(row["user_id"])
        if new_password_hash is not None:
            conn.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (new_password_hash, now, uid))
            conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now, uid))
        _record_audit(conn, uid, "PASSWORD_RESET_CONSUMED", "users", uid, None, {"reset_id": int(row["id"])})
    return {"reset_id": int(row["id"]), "user_id": uid, "used_at": now}


def cleanup_expired_password_reset_tokens(conn: sqlite3.Connection, now_utc: str | None = None) -> int:
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        cur = conn.execute(
            "DELETE FROM password_reset_tokens WHERE expires_at <= ? OR (used_at IS NOT NULL AND used_at <= ?)",
            (now, now),
        )
        return int(cur.rowcount)


def change_user_role(
    conn: sqlite3.Connection,
    user_id: int,
    new_role: str,
    changed_by: int,
    reason: str | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Admin-only role change recording immutable role_audit_history and audit_logs."""
    if new_role not in ("STUDENT", "STAFF", "KITCHEN", "ADMIN"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid role: {new_role}")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (changed_by,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to change user roles.")
        target = conn.execute("SELECT id, role FROM users WHERE id = ?", (user_id,)).fetchone()
        if target is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"User {user_id} not found.")
        old_role = target["role"]
        if old_role == new_role:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"User already has role {new_role}.")
        conn.execute("UPDATE users SET role = ?, updated_at = ? WHERE id = ?", (new_role, now, user_id))
        cur = conn.execute(
            """
            INSERT INTO role_audit_history (user_id, old_role, new_role, changed_by, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, old_role, new_role, changed_by, reason, now),
        )
        _record_audit(conn, changed_by, "CHANGE_USER_ROLE", "users", user_id, {"role": old_role}, {"role": new_role, "reason": reason})
    return {"audit_id": int(cur.lastrowid), "user_id": user_id, "old_role": old_role, "new_role": new_role, "changed_by": changed_by}


def get_role_audit_history(
    conn: sqlite3.Connection,
    user_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if user_id is not None:
        rows = conn.execute(
            "SELECT * FROM role_audit_history WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM role_audit_history ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_system_config(conn: sqlite3.Connection, key: str | None = None) -> dict[str, Any]:
    """Retrieve one config entry or all config entries as a dictionary."""
    if key is not None:
        row = conn.execute("SELECT key, value, updated_by, updated_at FROM system_config WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"System config key '{key}' not found.")
        return dict(row)
    rows = conn.execute("SELECT key, value FROM system_config ORDER BY key").fetchall()
    return {r["key"]: r["value"] for r in rows}


def upsert_system_config(
    conn: sqlite3.Connection,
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
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (updated_by,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to update system_config.")
        before = conn.execute("SELECT value FROM system_config WHERE key = ?", (clean_key,)).fetchone()
        try:
            conn.execute(
                """
                INSERT INTO system_config (key, value, updated_by, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (clean_key, str(value), updated_by, now),
            )
        except sqlite3.DatabaseError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid configuration value for '{clean_key}': {exc}") from exc
        _record_audit(
            conn,
            updated_by,
            "UPSERT_SYSTEM_CONFIG",
            "system_config",
            clean_key,
            {"value": before["value"]} if before else None,
            {"value": str(value)},
        )
    return {"key": clean_key, "value": str(value), "updated_by": updated_by, "updated_at": now}


def get_complaints(
    conn: sqlite3.Connection,
    user_id: int | None = None,
    status: str | None = None,
    assigned_admin_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(user_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if assigned_admin_id is not None:
        clauses.append("assigned_admin_id = ?")
        params.append(assigned_admin_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    rows = conn.execute(
        f"SELECT * FROM complaints {where} ORDER BY created_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def update_complaint_status(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (admin_actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to update complaints.")
        row = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        if row is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Complaint {complaint_id} not found.")
        old_status = row["status"]
        if new_status != old_status and new_status not in COMPLAINT_STATUS_TRANSITIONS.get(old_status, set()):
            raise SmartCanteenDBError(
                "INVALID_ORDER_STATUS",
                f"Cannot transition complaint from {old_status} to {new_status}.",
                {"from_status": old_status, "to_status": new_status},
            )
        if assigned_admin_id is not None:
            assignee = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (assigned_admin_id,)).fetchone()
            if assignee is None or int(assignee["is_active"]) != 1 or assignee["role"] != "ADMIN":
                raise SmartCanteenDBError("VALIDATION_ERROR", "assigned_admin_id must be an active ADMIN.")
        new_assignee = assigned_admin_id if assigned_admin_id is not None else row["assigned_admin_id"]
        new_res = resolution if resolution is not None else row["resolution"]
        conn.execute(
            """
            UPDATE complaints
            SET status = ?, assigned_admin_id = ?, resolution = ?, updated_at = ?
            WHERE id = ?
            """,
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
        )
    return {"complaint_id": complaint_id, "from_status": old_status, "status": new_status, "assigned_admin_id": new_assignee, "resolution": new_res}


def create_menu_item(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")
        cat = conn.execute("SELECT id FROM menu_categories WHERE id = ?", (category_id,)).fetchone()
        if cat is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Category {category_id} not found.")
        try:
            cur = conn.execute(
                """
                INSERT INTO menu_items (
                    category_id, name, description, price_paise, image_url,
                    prep_elapsed_sec, cook_to_order, max_hold_minutes, is_available, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (category_id, name.strip(), description, price_paise, image_url, prep_elapsed_sec, 1 if cook_to_order else 0, max_hold_minutes, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item '{name.strip()}' already exists.") from exc
        mid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO inventory (menu_item_id, on_hand, reserved, updated_at) VALUES (?, ?, 0, ?)",
            (mid, initial_on_hand, now),
        )
        if initial_on_hand > 0:
            conn.execute(
                """
                INSERT INTO inventory_movements (
                    menu_item_id, movement_type, quantity, reference_type, reference_id, reason, actor_id, created_at
                )
                VALUES (?, 'RESTOCK', ?, 'MENU_CREATE', ?, 'Initial item stock', ?, ?)
                """,
                (mid, initial_on_hand, mid, actor_id, now),
            )
        for req in station_requirements or []:
            conn.execute(
                """
                INSERT INTO menu_item_resource_requirements (
                    menu_item_id, station_name, workload_sec_per_unit, counter_workload_sec_per_order
                )
                VALUES (?, ?, ?, ?)
                """,
                (mid, req["station_name"], int(req["workload_sec_per_unit"]), int(req.get("counter_workload_sec_per_order", 0))),
            )
        _record_audit(conn, actor_id, "CREATE_MENU_ITEM", "menu_items", mid, None, {"name": name.strip(), "price_paise": price_paise})
    return get_menu_item_details(conn, mid)


def update_menu_item(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")
        before = conn.execute("SELECT * FROM menu_items WHERE id = ?", (menu_item_id,)).fetchone()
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
            conn.execute(
                """
                UPDATE menu_items
                SET category_id = ?, name = ?, description = ?, price_paise = ?, image_url = ?,
                    prep_elapsed_sec = ?, cook_to_order = ?, max_hold_minutes = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_cat, new_name, new_desc, new_price, new_img, new_prep, new_cto, new_hold, now, menu_item_id),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu update failed: {exc}") from exc
        _record_audit(conn, actor_id, "UPDATE_MENU_ITEM", "menu_items", menu_item_id, {"price_paise": before["price_paise"], "name": before["name"]}, {"price_paise": new_price, "name": new_name})
    return get_menu_item_details(conn, menu_item_id)


def set_menu_item_availability(
    conn: sqlite3.Connection,
    menu_item_id: int,
    is_available: bool,
    actor_id: int,
    now_utc: str | None = None,
) -> dict[str, Any]:
    now = now_utc or utc_now_iso()
    flag = 1 if is_available else 0
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] not in ("ADMIN", "KITCHEN"):
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN or KITCHEN role required.")
        before = conn.execute("SELECT is_available FROM menu_items WHERE id = ?", (menu_item_id,)).fetchone()
        if before is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
        conn.execute("UPDATE menu_items SET is_available = ?, updated_at = ? WHERE id = ?", (flag, now, menu_item_id))
        _record_audit(conn, actor_id, "SET_MENU_AVAILABILITY", "menu_items", menu_item_id, {"is_available": before["is_available"]}, {"is_available": flag})
    return {"menu_item_id": menu_item_id, "is_available": flag}


def create_pickup_slot(
    conn: sqlite3.Connection,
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
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to create pickup slots.")
        try:
            cur = conn.execute(
                """
                INSERT INTO pickup_slots (
                    service_date, lane, starts_at, ends_at, duration_min, capacity, booked, is_exceptional_final, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (service_date, lane, starts_at, ends_at, duration_min, capacity, 1 if is_exceptional_final else 0, status, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", "Pickup slot already exists for (service_date, lane, starts_at).") from exc
        sid = int(cur.lastrowid)
        _record_audit(conn, actor_id, "CREATE_PICKUP_SLOT", "pickup_slots", sid, None, {"service_date": service_date, "lane": lane, "capacity": capacity})
    return {"slot_id": sid, "service_date": service_date, "lane": lane, "starts_at": starts_at, "ends_at": ends_at, "capacity": capacity, "booked": 0, "is_exceptional_final": 1 if is_exceptional_final else 0, "status": status}


def update_pickup_slot(
    conn: sqlite3.Connection,
    slot_id: int,
    actor_id: int,
    capacity: int | None = None,
    status: str | None = None,
    is_exceptional_final: bool | None = None,
) -> dict[str, Any]:
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to update pickup slots.")
        before = conn.execute("SELECT * FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
        if before is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Slot {slot_id} not found.")
        new_cap = int(capacity) if capacity is not None else int(before["capacity"])
        new_status = status if status is not None else before["status"]
        new_exc = (1 if is_exceptional_final else 0) if is_exceptional_final is not None else int(before["is_exceptional_final"])
        if new_status not in ("OPEN", "CLOSED") or new_cap < 0:
            raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid slot capacity or status.")
        if new_cap < int(before["booked"]):
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Cannot reduce capacity ({new_cap}) below current booked count ({before['booked']}).")
        conn.execute(
            "UPDATE pickup_slots SET capacity = ?, status = ?, is_exceptional_final = ? WHERE id = ? AND booked <= ?",
            (new_cap, new_status, new_exc, slot_id, new_cap),
        )
        _record_audit(conn, actor_id, "UPDATE_PICKUP_SLOT", "pickup_slots", slot_id, {"capacity": before["capacity"], "status": before["status"]}, {"capacity": new_cap, "status": new_status, "is_exceptional_final": new_exc})
    return {"slot_id": slot_id, "capacity": new_cap, "booked": int(before["booked"]), "status": new_status, "is_exceptional_final": new_exc}


def set_pickup_slot_status(
    conn: sqlite3.Connection,
    slot_id: int,
    status: str,
    actor_id: int,
) -> dict[str, Any]:
    return update_pickup_slot(conn, slot_id=slot_id, actor_id=actor_id, status=status)


# ============================================================================
# SCHEMA VERSION 8: RELIABILITY POLICY, CARTS, CALENDAR EXCEPTIONS & OFFLINE SYNC
# ============================================================================

def check_reliability_policy(
    conn: sqlite3.Connection,
    user_id: int,
    requested_qty: int = 1,
    action: str = "ORDER",
    enforce: bool = False,
) -> dict[str, Any]:
    """Evaluate reliability restrictions (Decision D3)."""
    if action not in ("ORDER", "REFUND"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid policy action: {action}")
    if requested_qty < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "requested_qty cannot be negative.")
    user = conn.execute(
        "SELECT u.id, COALESCE(ur.score, 100) AS score FROM users u "
        "LEFT JOIN user_reliability ur ON ur.user_id = u.id WHERE u.id = ?",
        (user_id,),
    ).fetchone()
    if user is None:
        raise SmartCanteenDBError("UNAUTHORIZED", f"User {user_id} not found.")
    cfg_row = conn.execute(
        "SELECT value FROM system_config WHERE key = 'reliability.restriction_threshold'"
    ).fetchone()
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
        raise SmartCanteenDBError(
            "RELIABILITY_RESTRICTION",
            f"Account reliability ({score}) is below threshold ({threshold}).",
            policy,
        )
    return policy


def get_reliability_events(
    conn: sqlite3.Connection,
    user_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return append-only reliability change history for a user, newest first."""
    rows = conn.execute(
        "SELECT id, user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at "
        "FROM reliability_events WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def adjust_user_reliability(
    conn: sqlite3.Connection,
    user_id: int,
    delta: int,
    reason: str,
    actor_id: int,
    order_id: int | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Admin-only manual reliability adjustment with append-only event logging."""
    if not reason or not reason.strip():
        raise SmartCanteenDBError("VALIDATION_ERROR", "reason is required.")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to adjust reliability.")
        rel = conn.execute("SELECT score FROM user_reliability WHERE user_id = ?", (user_id,)).fetchone()
        if rel is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"User reliability missing for user_id={user_id}.")
        old_score = int(rel["score"])
        new_score = max(0, min(100, old_score + int(delta)))
        applied = new_score - old_score
        conn.execute(
            "UPDATE user_reliability SET score = ?, updated_at = ? WHERE user_id = ?",
            (new_score, now, user_id),
        )
        cur = conn.execute(
            "INSERT INTO reliability_events (user_id, order_id, event_type, delta, score_after, reason, actor_id, created_at) "
            "VALUES (?, ?, 'ADMIN_ADJUST', ?, ?, ?, ?, ?)",
            (user_id, order_id, applied, new_score, reason.strip(), actor_id, now),
        )
        _record_audit(conn, actor_id, "ADJUST_RELIABILITY", "user_reliability", user_id,
                      {"score": old_score}, {"score": new_score, "delta": applied, "reason": reason.strip()})
    return {"event_id": int(cur.lastrowid), "user_id": user_id, "old_score": old_score, "new_score": new_score, "delta": applied}


def _load_cart_view(conn: sqlite3.Connection, cart_id: int, user_id: int) -> dict[str, Any]:
    cart = conn.execute("SELECT id, user_id, status, created_at, updated_at FROM carts WHERE id = ?", (cart_id,)).fetchone()
    rows = conn.execute(
        "SELECT ci.id, ci.menu_item_id, mi.name AS item_name, mi.price_paise, mi.is_available, "
        "ci.qty, (mi.price_paise * ci.qty) AS line_total_paise "
        "FROM cart_items ci JOIN menu_items mi ON mi.id = ci.menu_item_id "
        "WHERE ci.cart_id = ? ORDER BY ci.id",
        (cart_id,),
    ).fetchall()
    items = [dict(r) for r in rows]
    return {
        "cart_id": int(cart["id"]),
        "user_id": user_id,
        "status": cart["status"],
        "items": items,
        "total_paise": sum(int(i["line_total_paise"]) for i in items),
        "updated_at": cart["updated_at"],
    }


def get_or_create_cart(conn: sqlite3.Connection, user_id: int, now_utc: str | None = None) -> dict[str, Any]:
    """Return the user's single ACTIVE shopping cart, creating one if absent."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        user = conn.execute("SELECT id, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None:
            raise SmartCanteenDBError("UNAUTHORIZED", f"User {user_id} not found.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Inactive account cannot use cart.")
        row = conn.execute("SELECT id FROM carts WHERE user_id = ? AND status = 'ACTIVE'", (user_id,)).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO carts (user_id, status, created_at, updated_at) VALUES (?, 'ACTIVE', ?, ?)",
                (user_id, now, now),
            )
            cart_id = int(cur.lastrowid)
        else:
            cart_id = int(row["id"])
        return _load_cart_view(conn, cart_id, user_id)


def upsert_cart_item(conn: sqlite3.Connection, user_id: int, menu_item_id: int, qty: int, now_utc: str | None = None) -> dict[str, Any]:
    """Add or update quantity for a menu item in the user's ACTIVE cart."""
    if qty <= 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Cart item quantity must be positive.")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        cart = get_or_create_cart(conn, user_id, now_utc=now)
        cart_id = int(cart["cart_id"])
        mi = conn.execute("SELECT id, is_available FROM menu_items WHERE id = ?", (menu_item_id,)).fetchone()
        if mi is None:
            raise SmartCanteenDBError("VALIDATION_ERROR", f"Menu item {menu_item_id} not found.")
        if int(mi["is_available"]) != 1:
            raise SmartCanteenDBError("OUT_OF_STOCK", f"Menu item {menu_item_id} is unavailable.")
        conn.execute(
            "INSERT INTO cart_items (cart_id, menu_item_id, qty, created_at, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(cart_id, menu_item_id) DO UPDATE SET qty = excluded.qty, updated_at = excluded.updated_at",
            (cart_id, menu_item_id, int(qty), now, now),
        )
        conn.execute("UPDATE carts SET updated_at = ? WHERE id = ?", (now, cart_id))
        return _load_cart_view(conn, cart_id, user_id)


def remove_cart_item(conn: sqlite3.Connection, user_id: int, menu_item_id: int, now_utc: str | None = None) -> dict[str, Any]:
    """Remove a menu item from the user's ACTIVE cart."""
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        cart = get_or_create_cart(conn, user_id, now_utc=now)
        cart_id = int(cart["cart_id"])
        conn.execute("DELETE FROM cart_items WHERE cart_id = ? AND menu_item_id = ?", (cart_id, menu_item_id))
        conn.execute("UPDATE carts SET updated_at = ? WHERE id = ?", (now, cart_id))
        return _load_cart_view(conn, cart_id, user_id)


def clear_cart(conn: sqlite3.Connection, user_id: int, mark_status: str = "ABANDONED", now_utc: str | None = None) -> dict[str, Any]:
    """Transition the user's ACTIVE cart to CHECKED_OUT or ABANDONED."""
    if mark_status not in ("CHECKED_OUT", "ABANDONED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid cart mark_status: {mark_status}")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        row = conn.execute("SELECT id FROM carts WHERE user_id = ? AND status = 'ACTIVE'", (user_id,)).fetchone()
        if row is None:
            return {"cart_id": None, "user_id": user_id, "status": mark_status, "cleared": False}
        cart_id = int(row["id"])
        if mark_status == "ABANDONED":
            conn.execute("DELETE FROM cart_items WHERE cart_id = ?", (cart_id,))
        conn.execute("UPDATE carts SET status = ?, updated_at = ? WHERE id = ?", (mark_status, now, cart_id))
        return {"cart_id": cart_id, "user_id": user_id, "status": mark_status, "cleared": True}


def create_calendar_exception(
    conn: sqlite3.Connection,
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
    """Admin-only creation of a versioned calendar exception overriding default break patterns."""
    if exception_type not in ("HOLIDAY", "EXAM", "HALF_DAY", "EVENT", "SPECIAL", "CLOSURE"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid exception_type: {exception_type}")
    if not title or not title.strip() or len(date_from) != 10 or len(date_to) != 10 or date_to < date_from:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid calendar exception fields.")
    if capacity_multiplier < 0.0 or version < 1:
        raise SmartCanteenDBError("VALIDATION_ERROR", "Invalid capacity_multiplier or version.")
    now = now_utc or utc_now_iso()
    pattern_json = json.dumps(break_pattern, sort_keys=True) if break_pattern is not None else None
    with begin_immediate(conn):
        actor = conn.execute("SELECT id, role, is_active FROM users WHERE id = ?", (actor_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1 or actor["role"] != "ADMIN":
            raise SmartCanteenDBError("FORBIDDEN", "Active ADMIN role required to manage calendar exceptions.")
        cur = conn.execute(
            "INSERT INTO calendar_exceptions (exception_type, title, date_from, date_to, priority, closed, "
            "break_pattern_json, capacity_multiplier, version, is_active, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
            (exception_type, title.strip(), date_from, date_to, int(priority), 1 if closed else 0,
             pattern_json, float(capacity_multiplier), int(version), actor_id, now, now),
        )
        exc_id = int(cur.lastrowid)
        _record_audit(conn, actor_id, "CREATE_CALENDAR_EXCEPTION", "calendar_exceptions", exc_id,
                      None, {"exception_type": exception_type, "date_from": date_from, "date_to": date_to, "closed": bool(closed)})
    return {"exception_id": exc_id, "exception_type": exception_type, "title": title.strip(),
            "date_from": date_from, "date_to": date_to, "priority": int(priority),
            "closed": bool(closed), "capacity_multiplier": float(capacity_multiplier), "version": int(version)}


def get_effective_calendar(conn: sqlite3.Connection, service_date: str) -> dict[str, Any]:
    """Resolve effective calendar for a service date (priority DESC, version DESC, id DESC)."""
    if len(service_date) != 10:
        raise SmartCanteenDBError("VALIDATION_ERROR", "service_date must be YYYY-MM-DD.")
    exc = conn.execute(
        "SELECT id, exception_type, title, priority, closed, break_pattern_json, capacity_multiplier, version "
        "FROM calendar_exceptions WHERE is_active = 1 AND date_from <= ? AND date_to >= ? "
        "ORDER BY priority DESC, version DESC, id DESC LIMIT 1",
        (service_date, service_date),
    ).fetchone()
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
    normal = [dict(r) for r in conn.execute(
        "SELECT id, name, starts_at, ends_at, target_role FROM break_periods WHERE service_date = ? ORDER BY starts_at",
        (service_date,),
    ).fetchall()]
    return {"date": service_date, "closed": False, "source": "DEFAULT_SCHEDULE", "exception_id": None,
            "title": None, "breaks": normal, "capacity_multiplier": 1.0, "version": 1}


def record_offline_operation(
    conn: sqlite3.Connection,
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
    """Idempotently record an offline sync operation keyed by op_id and UNIQUE(device_id, seq)."""
    if not op_id or not op_id.strip() or not device_id or not device_id.strip() or seq < 0:
        raise SmartCanteenDBError("VALIDATION_ERROR", "op_id, device_id, and seq >= 0 are required.")
    if status not in ("LOCAL", "APPLIED", "DUPLICATE", "CONFLICT", "REJECTED"):
        raise SmartCanteenDBError("VALIDATION_ERROR", f"Invalid offline operation status: {status}")
    now = now_utc or utc_now_iso()
    with begin_immediate(conn):
        existing = conn.execute(
            "SELECT op_id, device_id, seq, status FROM offline_operations WHERE op_id = ?", (op_id.strip(),)
        ).fetchone()
        if existing is not None:
            return {"op_id": existing["op_id"], "device_id": existing["device_id"], "seq": int(existing["seq"]),
                    "status": "DUPLICATE", "prior_status": existing["status"], "idempotent_replay": True}
        try:
            conn.execute(
                "INSERT INTO offline_operations (op_id, device_id, seq, op_type, payload_json, recorded_at_local, received_at, status, conflict_reason, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (op_id.strip(), device_id.strip(), int(seq), op_type.strip(), json.dumps(payload, sort_keys=True),
                 recorded_at_local, now, status, conflict_reason, now),
            )
        except sqlite3.IntegrityError as exc:
            raise SmartCanteenDBError("IDEMPOTENCY_CONFLICT", f"Duplicate (device_id, seq) for {device_id}:{seq}.") from exc
    return {"op_id": op_id.strip(), "device_id": device_id.strip(), "seq": int(seq), "status": status, "idempotent_replay": False}


def get_offline_operations(
    conn: sqlite3.Connection,
    device_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Query offline synchronization operation ledger with optional filters."""
    clauses, params = [], []
    if device_id is not None:
        clauses.append("device_id = ?")
        params.append(device_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    return [dict(r) for r in conn.execute(
        f"SELECT op_id, device_id, seq, op_type, payload_json, recorded_at_local, received_at, status, conflict_reason, created_at "
        f"FROM offline_operations {where} ORDER BY device_id, seq DESC LIMIT ?",
        params,
    ).fetchall()]
