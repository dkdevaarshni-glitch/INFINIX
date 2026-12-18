"""Inventory constraints, atomic reservations, release, consumption, and reconciliation tests."""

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
    adjust_inventory,
    begin_immediate,
    cancel_order,
    cleanup_expired_reservations,
    collect_order,
    confirm_payment,
    create_order,
    managed_conn,
    mark_order_wasted,
    reconcile_inventory,
    record_payment_failure,
    reserve_pickup_slot,
    utc_now_iso,
)
from seed import seed_database  # noqa: E402


def test_seeded_inventory_and_veg_puff_two_units() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "inv.db", reset=True)
        with managed_conn(db_path) as conn:
            missing = conn.execute(
                "SELECT mi.name FROM menu_items mi LEFT JOIN inventory inv ON inv.menu_item_id = mi.id WHERE inv.menu_item_id IS NULL"
            ).fetchall()
            assert missing == []
            menu_count = conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0]
            assert menu_count >= 12
            puff = conn.execute(
                "SELECT inv.on_hand, inv.reserved FROM inventory inv JOIN menu_items mi ON mi.id = inv.menu_item_id WHERE mi.name = 'Veg Puff'"
            ).fetchone()
            assert int(puff["on_hand"]) == 2
            assert int(puff["reserved"]) == 0


def test_inventory_oversell_prevention_and_lifecycle() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "inv_life.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            puff_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Veg Puff'").fetchone()["id"]
            slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND status = 'OPEN' ORDER BY starts_at DESC LIMIT 1"
            ).fetchone()["id"]

            # Direct constraint checks
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE inventory SET reserved = 99 WHERE menu_item_id = ?", (puff_id,))
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE inventory SET on_hand = -1 WHERE menu_item_id = ?", (puff_id,))

            # Reserve 2 units (all stock)
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": puff_id, "qty": 2}], "inv-o1")
            # Next order must fail with OUT_OF_STOCK
            with pytest.raises(SmartCanteenDBError) as exc:
                create_order(conn, s01, "STUDENT", [{"menu_item_id": puff_id, "qty": 1}], "inv-o2")
            assert exc.value.code == "OUT_OF_STOCK"

            # Cancel o1 -> stock released back to available
            cancel_order(conn, o1["order_id"], s01, "Changed mind")
            inv_after_cancel = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?", (puff_id,)).fetchone()
            assert int(inv_after_cancel["on_hand"]) == 2
            assert int(inv_after_cancel["reserved"]) == 0

            # Now reserve 1, hold slot, pay, mark READY, and collect -> consumes 1 on_hand & 1 reserved
            o3 = create_order(conn, s01, "STUDENT", [{"menu_item_id": puff_id, "qty": 1}], "inv-o3")
            reserve_pickup_slot(conn, o3["order_id"], s01, slot_id, "inv-res-3")
            pay = confirm_payment(conn, o3["order_id"], s01, "inv-pay-3")
            with begin_immediate(conn):
                conn.execute("UPDATE orders SET status = 'PREPARING' WHERE id = ?", (o3["order_id"],))
                conn.execute("UPDATE orders SET status = 'READY' WHERE id = ?", (o3["order_id"],))
            collect_order(conn, o3["order_id"], pay["qr_secret"], kitchen)

            inv_after_collect = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?", (puff_id,)).fetchone()
            assert int(inv_after_collect["on_hand"]) == 1
            assert int(inv_after_collect["reserved"]) == 0
            assert reconcile_inventory(conn) == []


def test_inventory_expiration_cleanup() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "inv_exp.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            puff_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Veg Puff'").fetchone()["id"]
            slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND status = 'OPEN' ORDER BY starts_at DESC LIMIT 1"
            ).fetchone()["id"]

            t0 = utc_now_iso(offset_seconds=0)
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": puff_id, "qty": 2}], "exp-o1", hold_ttl_sec=60, now_utc=t0)
            reserve_pickup_slot(conn, o1["order_id"], s01, slot_id, "exp-s1", hold_ttl_sec=60, now_utc=t0)

            released = cleanup_expired_reservations(conn, now_utc=utc_now_iso(offset_seconds=120))
            assert released == 1
            inv = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?", (puff_id,)).fetchone()
            assert int(inv["on_hand"]) == 2
            assert int(inv["reserved"]) == 0
            assert reconcile_inventory(conn) == []


def test_inventory_adjustment_payment_failure_and_waste() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "inv_phase2.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            admin = conn.execute("SELECT id FROM users WHERE email = 'admin01@demo.local'").fetchone()["id"]
            puff_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Veg Puff'").fetchone()["id"]
            slot_id = conn.execute(
                "SELECT id FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 LIMIT 1"
            ).fetchone()["id"]

            # Reserve 2 puffs
            o1 = create_order(conn, s01, "STUDENT", [{"menu_item_id": puff_id, "qty": 2}], "p2-ord-1")
            reserve_pickup_slot(conn, o1["order_id"], s01, slot_id, "p2-sr-1")

            # Payment failure preserves hold without minting token
            fail = record_payment_failure(conn, o1["order_id"], s01, "p2-fail-1")
            assert fail["status"] == "FAILED"
            assert conn.execute("SELECT COUNT(*) FROM tokens WHERE order_id = ?", (o1["order_id"],)).fetchone()[0] == 0

            # Admin cannot adjust on_hand below reserved (2)
            with pytest.raises(SmartCanteenDBError) as exc_adj:
                adjust_inventory(conn, puff_id, -1, admin, "Invalid reduction below reserved")
            assert exc_adj.value.code == "OUT_OF_STOCK"

            # Admin restocks +3 -> on_hand becomes 5
            adj_ok = adjust_inventory(conn, puff_id, 3, admin, "Fresh tray baked", movement_type="RESTOCK")
            assert adj_ok["on_hand"] == 5 and adj_ok["reserved"] == 2

            # Retry payment succeeds, move to READY, then mark_order_wasted consumes 2 units cleanly
            confirm_payment(conn, o1["order_id"], s01, "p2-pay-ok")
            with begin_immediate(conn):
                conn.execute("UPDATE orders SET status = 'PREPARING' WHERE id = ?", (o1["order_id"],))
                conn.execute("UPDATE orders SET status = 'READY' WHERE id = ?", (o1["order_id"],))
            w = mark_order_wasted(conn, o1["order_id"], kitchen, "Past hold limit")
            assert w["status"] == "WASTED"

            inv = conn.execute("SELECT on_hand, reserved FROM inventory WHERE menu_item_id = ?", (puff_id,)).fetchone()
            assert int(inv["on_hand"]) == 3 and int(inv["reserved"]) == 0
            assert reconcile_inventory(conn) == []
