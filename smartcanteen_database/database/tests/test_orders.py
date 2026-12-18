"""Order lifecycle, state transition enforcement, and price/prep snapshot immutability tests."""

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
    collect_order,
    confirm_payment,
    create_order,
    managed_conn,
    reconcile_inventory,
    reconcile_slot_occupancy,
    reserve_pickup_slot,
)
from seed import seed_database  # noqa: E402


def test_order_state_machine_and_price_snapshot_immutability() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "orders.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            dosa = conn.execute("SELECT id, price_paise FROM menu_items WHERE name = 'Dosa'").fetchone()
            slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 LIMIT 1"
            ).fetchone()["id"]

            # Create order at current price (4500 paise)
            o = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa["id"], "qty": 2}], "ord-snap-1")
            assert o["total_paise"] == int(dosa["price_paise"]) * 2

            # Modify menu item price and name AFTER order placement
            with begin_immediate(conn):
                conn.execute(
                    "UPDATE menu_items SET name = 'Royal Dosa', price_paise = 9900 WHERE id = ?",
                    (dosa["id"],),
                )

            # Historical order item snapshot and total must stay untouched
            oi = conn.execute(
                "SELECT item_name_snapshot, unit_price_paise FROM order_items WHERE order_id = ?",
                (o["order_id"],),
            ).fetchone()
            assert oi["item_name_snapshot"] == "Dosa"
            assert int(oi["unit_price_paise"]) == 4500
            ord_row = conn.execute("SELECT total_paise FROM orders WHERE id = ?", (o["order_id"],)).fetchone()
            assert int(ord_row["total_paise"]) == 9000

            # Invalid skip transition PLACED -> COLLECTED blocked by SQLite trigger
            with pytest.raises(sqlite3.DatabaseError, match="INVALID_ORDER_STATUS_TRANSITION"):
                conn.execute("UPDATE orders SET status = 'COLLECTED' WHERE id = ?", (o["order_id"],))

            # Full valid forward transitions: PLACED -> SLOT_HELD -> CONFIRMED -> PREPARING -> READY -> COLLECTED
            reserve_pickup_slot(conn, o["order_id"], s01, slot_id, "ord-sr-1")
            pay = confirm_payment(conn, o["order_id"], s01, "ord-pay-1")
            with begin_immediate(conn):
                conn.execute("UPDATE orders SET status = 'PREPARING' WHERE id = ?", (o["order_id"],))
                conn.execute("INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason) VALUES (?, 'CONFIRMED', 'PREPARING', ?, 'Prep started')", (o["order_id"], kitchen))
                conn.execute("UPDATE orders SET status = 'READY' WHERE id = ?", (o["order_id"],))
                conn.execute("INSERT INTO order_status_history (order_id, from_status, to_status, actor_id, reason) VALUES (?, 'PREPARING', 'READY', ?, 'Order ready')", (o["order_id"], kitchen))

            # Invalid backward transition READY -> PLACED blocked
            with pytest.raises(sqlite3.DatabaseError, match="INVALID_ORDER_STATUS_TRANSITION"):
                conn.execute("UPDATE orders SET status = 'PLACED' WHERE id = ?", (o["order_id"],))

            collect_order(conn, o["order_id"], pay["qr_secret"], kitchen)
            hist_states = [
                r["to_status"]
                for r in conn.execute(
                    "SELECT to_status FROM order_status_history WHERE order_id = ? ORDER BY id",
                    (o["order_id"],),
                ).fetchall()
            ]
            assert hist_states == ["PLACED", "SLOT_HELD", "CONFIRMED", "PREPARING", "READY", "COLLECTED"]


def test_role_to_lane_validation_and_offline_pos_policy() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "role_lane.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = int(conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"])
            staff01 = int(conn.execute("SELECT id FROM users WHERE email = 'staff01@demo.local'").fetchone()["id"])
            kitchen = int(conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"])
            admin = int(conn.execute("SELECT id FROM users WHERE email = 'admin01@demo.local'").fetchone()["id"])
            dosa_id = int(conn.execute("SELECT id FROM menu_items WHERE name = 'Dosa'").fetchone()["id"])

            inv_before = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?", (dosa_id,)).fetchone()
            orders_before = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]

            # 1. Valid STUDENT -> STUDENT & STAFF -> STAFF
            o_st = create_order(conn, s01, "STUDENT", [{"menu_item_id": dosa_id, "qty": 1}], "rl-st-ok")
            assert o_st["lane"] == "STUDENT"
            o_sf = create_order(conn, staff01, "STAFF", [{"menu_item_id": dosa_id, "qty": 1}], "rl-sf-ok")
            assert o_sf["lane"] == "STAFF"

            # 2. Invalid STUDENT -> STAFF, STUDENT -> OFFLINE (no POS), STAFF -> STUDENT, STAFF -> OFFLINE (no POS)
            for uid, bad_lane, key, pos_id in (
                (s01, "STAFF", "rl-bad-1", None),
                (s01, "OFFLINE", "rl-bad-2", None),
                (staff01, "STUDENT", "rl-bad-3", None),
                (staff01, "OFFLINE", "rl-bad-4", None),
                (s01, "OFFLINE", "rl-bad-5", staff01),  # STAFF is not an authorized POS operator
                (s01, "STUDENT", "rl-bad-6", kitchen),  # pos_actor_id forbidden on non-OFFLINE lane
            ):
                with pytest.raises(SmartCanteenDBError) as exc:
                    create_order(conn, uid, bad_lane, [{"menu_item_id": dosa_id, "qty": 1}], key, pos_actor_id=pos_id)
                assert exc.value.code == "FORBIDDEN"

            # Verify failed validations left inventory & order count strictly unchanged (+2 from o_st and o_sf only)
            inv_after = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?", (dosa_id,)).fetchone()
            assert int(inv_after["on_hand"]) == int(inv_before["on_hand"])
            assert int(inv_after["reserved"]) == int(inv_before["reserved"]) + 2
            assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == orders_before + 2

            # 3. Authorized OFFLINE / POS workflows succeed
            o_pos_self = create_order(conn, kitchen, "OFFLINE", [{"menu_item_id": dosa_id, "qty": 1}], "rl-pos-1")
            assert o_pos_self["lane"] == "OFFLINE"
            o_pos_attr = create_order(conn, s01, "OFFLINE", [{"menu_item_id": dosa_id, "qty": 1}], "rl-pos-2", pos_actor_id=admin)
            assert o_pos_attr["lane"] == "OFFLINE"
            assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action = 'POS_OFFLINE_ORDER' AND entity_id = ?", (str(o_pos_attr["order_id"]),)).fetchone()[0] == 1
            assert reconcile_inventory(conn) == []
            assert reconcile_slot_occupancy(conn) == []
