"""Idempotency replay and conflict tests across order, slot, and payment flows."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    confirm_payment,
    create_order,
    managed_conn,
    reserve_pickup_slot,
)
from seed import seed_database  # noqa: E402


def test_idempotency_replays_and_conflicts() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "idem.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            tea_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Tea'").fetchone()["id"]
            slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 LIMIT 1"
            ).fetchone()["id"]

            # Order idempotency replay
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": tea_id, "qty": 2}], "idem-ord-1")
            o1_rep = create_order(conn, s01, "STUDENT", [{"menu_item_id": tea_id, "qty": 2}], "idem-ord-1")
            assert o1_rep["idempotent_replay"] is True
            assert o1_rep["order_id"] == o1["order_id"]
            inv = conn.execute("SELECT reserved FROM inventory WHERE menu_item_id = ?", (tea_id,)).fetchone()
            assert int(inv["reserved"]) == 2  # Not doubled!

            # Reusing same key for a different user raises IDEMPOTENCY_CONFLICT
            with pytest.raises(SmartCanteenDBError) as exc_ord:
                create_order(conn, s07, "STUDENT", [{"menu_item_id": tea_id, "qty": 1}], "idem-ord-1")
            assert exc_ord.value.code == "IDEMPOTENCY_CONFLICT"

            # Slot reservation idempotency replay
            sr1 = reserve_pickup_slot(conn, o1["order_id"], s01, slot_id, "idem-sr-1")
            sr1_rep = reserve_pickup_slot(conn, o1["order_id"], s01, slot_id, "idem-sr-1")
            assert sr1_rep["idempotent_replay"] is True
            assert sr1_rep["reservation_id"] == sr1["reservation_id"]

            # Payment idempotency replay does NOT create multiple payments or tokens
            p1 = confirm_payment(conn, o1["order_id"], s01, "idem-pay-1")
            p1_rep = confirm_payment(conn, o1["order_id"], s01, "idem-pay-1")
            assert p1_rep["idempotent_replay"] is True
            assert p1_rep["payment_id"] == p1["payment_id"]
            assert p1_rep["token_no"] == p1["token_no"]
            tok_count = conn.execute("SELECT COUNT(*) FROM tokens WHERE order_id = ?", (o1["order_id"],)).fetchone()[0]
            assert tok_count == 1
