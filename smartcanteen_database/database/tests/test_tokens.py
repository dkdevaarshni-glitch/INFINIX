"""Token numbering per lane, hashed QR secrets, and duplicate collection prevention tests."""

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
    begin_immediate,
    collect_order,
    confirm_payment,
    create_order,
    managed_conn,
    reserve_pickup_slot,
)
from seed import seed_database  # noqa: E402


def test_lane_token_numbering_and_qr_collection() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "tokens.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            staff01 = conn.execute("SELECT id FROM users WHERE email = 'staff01@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            tea_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Tea'").fetchone()["id"]

            st_slot = conn.execute(
                "SELECT id, service_date FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at LIMIT 1"
            ).fetchone()
            sf_slot = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STAFF' AND service_date = ? ORDER BY starts_at LIMIT 1",
                (st_slot["service_date"],),
            ).fetchone()

            # Fresh seed must have 0 tokens on today/tomorrow and only historical token on yesterday
            assert conn.execute(
                "SELECT COUNT(*) FROM tokens WHERE service_date >= ?", (st_slot["service_date"],)
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT COUNT(*) FROM tokens WHERE service_date < ?", (st_slot["service_date"],)
            ).fetchone()[0] == 1

            # Student order -> token 1 in STUDENT lane
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": tea_id, "qty": 1}], "tok-o1")
            reserve_pickup_slot(conn, o1["order_id"], s01, st_slot["id"], "tok-sr1")
            p1 = confirm_payment(conn, o1["order_id"], s01, "tok-p1")
            assert p1["token_no"] == 1
            assert p1["lane"] == "STUDENT"

            # Staff order on same service date -> independent token 1 in STAFF lane
            o2 = create_order(conn, staff01, "STAFF", [{"menu_item_id": tea_id, "qty": 1}], "tok-o2")
            reserve_pickup_slot(conn, o2["order_id"], staff01, sf_slot["id"], "tok-sr2")
            p2 = confirm_payment(conn, o2["order_id"], staff01, "tok-p2")
            assert p2["token_no"] == 1
            assert p2["lane"] == "STAFF"

            # Raw QR secret must NOT be stored in tokens table
            tok_row = conn.execute("SELECT qr_secret_hash, status FROM tokens WHERE order_id = ?", (o1["order_id"],)).fetchone()
            assert tok_row["qr_secret_hash"] != p1["qr_secret"]
            assert len(tok_row["qr_secret_hash"]) == 64

            # Cannot collect before order is READY
            with pytest.raises(SmartCanteenDBError) as exc_not_ready:
                collect_order(conn, o1["order_id"], p1["qr_secret"], kitchen)
            assert exc_not_ready.value.code == "INVALID_ORDER_STATUS"

            with begin_immediate(conn):
                conn.execute("UPDATE orders SET status = 'PREPARING' WHERE id = ?", (o1["order_id"],))
                conn.execute("UPDATE orders SET status = 'READY' WHERE id = ?", (o1["order_id"],))

            # Student cannot collect own order as staff actor
            with pytest.raises(SmartCanteenDBError) as exc_role:
                collect_order(conn, o1["order_id"], p1["qr_secret"], s01)
            assert exc_role.value.code == "FORBIDDEN"

            # Wrong QR secret rejected
            with pytest.raises(SmartCanteenDBError) as exc_bad_qr:
                collect_order(conn, o1["order_id"], "wrong-secret", kitchen)
            assert exc_bad_qr.value.code == "INVALID_QR_TOKEN"

            # Valid collection succeeds once
            col = collect_order(conn, o1["order_id"], p1["qr_secret"], kitchen)
            assert col["status"] == "COLLECTED"

            # Duplicate collection rejected
            with pytest.raises(SmartCanteenDBError) as exc_dup:
                collect_order(conn, o1["order_id"], p1["qr_secret"], kitchen)
            assert exc_dup.value.code == "INVALID_QR_TOKEN"
