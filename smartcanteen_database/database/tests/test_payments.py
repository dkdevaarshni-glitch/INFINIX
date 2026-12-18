"""Payments, MOCK provider enforcement, duplicate prevention, and refund cap tests."""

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
    cancel_order,
    confirm_payment,
    create_order,
    managed_conn,
    reserve_pickup_slot,
)
from seed import seed_database  # noqa: E402


def test_mock_payment_duplicate_prevention_and_refund_cap() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "pay.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            dosa_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"]
            slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 LIMIT 1"
            ).fetchone()["id"]

            o = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "pay-ord-1")
            reserve_pickup_slot(conn, o["order_id"], s01, slot_id, "pay-sr-1")

            # Non-MOCK provider rejected at DB constraint level
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO payments (order_id, amount_paise, provider, status, idempotency_key) VALUES (?, 4500, 'STRIPE', 'SUCCEEDED', 'bad-prov')",
                    (o["order_id"],),
                )

            p1 = confirm_payment(conn, o["order_id"], s01, "pay-key-1")
            assert p1["status"] == "SUCCEEDED"

            # Different idempotency key for already-confirmed order must not create duplicate payment or token
            with pytest.raises(SmartCanteenDBError) as exc:
                confirm_payment(conn, o["order_id"], s01, "pay-key-2")
            assert exc.value.code == "INVALID_ORDER_STATUS"

            # Over-refunding blocked by trigger trg_refunds_amount_cap
            with pytest.raises(sqlite3.DatabaseError, match="REFUND_EXCEEDS_PAYMENT"):
                conn.execute(
                    """
                    INSERT INTO refunds (payment_id, order_id, amount_paise, reason, status, idempotency_key)
                    VALUES (?, ?, ?, 'Over-refund test', 'PROCESSED', 'over-ref-1')
                    """,
                    (p1["payment_id"], o["order_id"], p1["amount_paise"] + 100),
                )

            # Cancel creates valid full refund
            cancel_res = cancel_order(conn, o["order_id"], s01, "User requested refund")
            assert cancel_res["refund_id"] is not None
            pay_row = conn.execute("SELECT status FROM payments WHERE id = ?", (p1["payment_id"],)).fetchone()
            assert pay_row["status"] == "REFUNDED"
