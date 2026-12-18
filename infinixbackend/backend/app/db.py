"""SQLite WAL database adapter and transaction helpers.

Reuses `/database/db_helpers.py` when present and maintains full schema compatibility.
"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import BACKEND_DIR, get_settings

DATABASE_DIR = (BACKEND_DIR.parent / "database").resolve()
if DATABASE_DIR.exists() and str(DATABASE_DIR) not in sys.path:
    sys.path.insert(0, str(DATABASE_DIR))

try:
    import db_helpers as _repo_db_helpers  # type: ignore[import-not-found]
except ImportError:
    _repo_db_helpers = None

SCHEMA_FILE = DATABASE_DIR / "schema.sql"


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Return a SQLite connection configured for WAL mode and explicit transactions."""
    resolved = Path(db_path) if db_path is not None else get_settings().resolved_db_path
    if _repo_db_helpers is not None:
        return _repo_db_helpers.get_connection(resolved)

    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(resolved),
        timeout=15.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run operations inside a single SQLite BEGIN IMMEDIATE transaction."""
    if _repo_db_helpers is not None:
        with _repo_db_helpers.immediate_transaction(conn) as tx_conn:
            yield tx_conn
        return

    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise


def _migrate_pickup_slots_if_needed(conn: sqlite3.Connection) -> None:
    """In-place, data-preserving migration so pickup_slots accepts OFFLINE lane and unique window index."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'pickup_slots'"
    ).fetchone()
    if row is not None and "'OFFLINE'" not in str(row["sql"]):
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute(
                """
                CREATE TABLE pickup_slots_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lane TEXT NOT NULL CHECK(lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
                    starts_at TEXT NOT NULL,
                    ends_at TEXT NOT NULL,
                    capacity INTEGER NOT NULL CHECK(capacity > 0),
                    booked INTEGER NOT NULL DEFAULT 0 CHECK(booked >= 0),
                    offline_booked INTEGER NOT NULL DEFAULT 0 CHECK(offline_booked >= 0),
                    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN', 'CLOSED')),
                    is_exceptional_final INTEGER NOT NULL DEFAULT 0,
                    prep_capacity_min REAL,
                    counter_capacity_sec REAL
                )
                """
            )
            conn.execute("INSERT INTO pickup_slots_new SELECT * FROM pickup_slots")
            conn.execute("DROP TABLE pickup_slots")
            conn.execute("ALTER TABLE pickup_slots_new RENAME TO pickup_slots")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_slots_lane_starts ON pickup_slots(lane, starts_at)")
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON;")

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_pickup_slots_lane_window ON pickup_slots(lane, starts_at, ends_at)"
    )


def ensure_schema(db_path: str | Path | None = None) -> None:
    """Ensure all required SQLite tables exist and apply additive in-place migrations."""
    resolved = Path(db_path) if db_path is not None else get_settings().resolved_db_path
    if _repo_db_helpers is not None:
        _repo_db_helpers.init_schema(resolved)
    else:
        if not SCHEMA_FILE.exists():
            raise FileNotFoundError(f"Schema file not found at {SCHEMA_FILE}")
        conn = get_connection(resolved)
        try:
            conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
        finally:
            conn.close()

    mig_conn = get_connection(resolved)
    try:
        _migrate_pickup_slots_if_needed(mig_conn)
    finally:
        mig_conn.close()
