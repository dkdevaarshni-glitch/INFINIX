"""User authentication, role constraints, password hashing, and reliability tests."""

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
    begin_immediate,
    create_order,
    hash_password,
    managed_conn,
    verify_password,
)
from seed import seed_database  # noqa: E402


def test_seeded_demo_accounts_and_bcrypt_hashing() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "users.db", reset=True)
        with managed_conn(db_path) as conn:
            users = conn.execute(
                "SELECT id, email, password_hash, role, is_active FROM users ORDER BY email"
            ).fetchall()
            assert len(users) == 5
            roles = {u["email"]: u["role"] for u in users}
            assert roles == {
                "student01@demo.local": "STUDENT",
                "student07@demo.local": "STUDENT",
                "staff01@demo.local": "STAFF",
                "kitchen01@demo.local": "KITCHEN",
                "admin01@demo.local": "ADMIN",
            }
            for u in users:
                assert u["password_hash"] != "demo123"
                assert u["password_hash"].startswith("$2")
                assert verify_password("demo123", u["password_hash"]) is True
                assert verify_password("wrongpass", u["password_hash"]) is False

            rel = conn.execute(
                """
                SELECT ur.score FROM user_reliability ur
                JOIN users u ON u.id = ur.user_id
                WHERE u.email = 'student07@demo.local'
                """
            ).fetchone()
            assert rel is not None and int(rel["score"]) == 45


def test_user_constraints_and_inactive_rejection() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "users_constraints.db", reset=True)
        with managed_conn(db_path) as conn:
            # Invalid role rejected
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO users (email, password_hash, name, role) VALUES ('x@demo.local', ?, 'X', 'SUPERUSER')",
                    (hash_password("demo123"),),
                )
            # Duplicate email case-insensitive rejected
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO users (email, password_hash, name, role) VALUES ('STUDENT01@DEMO.LOCAL', ?, 'Dup', 'STUDENT')",
                    (hash_password("demo123"),),
                )
            # Reliability bounds [0, 100] enforced
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE user_reliability SET score = 101 WHERE user_id = ?", (s01,))
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE user_reliability SET score = -1 WHERE user_id = ?", (s01,))

            # Inactive user cannot place orders
            with begin_immediate(conn):
                conn.execute("UPDATE users SET is_active = 0 WHERE id = ?", (s01,))
            dosa_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"]
            with pytest.raises(SmartCanteenDBError) as exc_info:
                create_order(
                    conn,
                    user_id=s01,
                    lane="STUDENT",
                    items=[{"menu_item_id": dosa_id, "qty": 1}],
                    idempotency_key="inactive-user-order",
                )
            assert exc_info.value.code == "FORBIDDEN"
