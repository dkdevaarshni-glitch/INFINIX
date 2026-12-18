"""Food rescue offer atomic claims, expiry, and food-safety deadline tests."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

import pytest

DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    begin_immediate,
    claim_rescue_offer,
    cleanup_expired_reservations,
    confirm_payment,
    create_order,
    create_rescue_offer,
    hash_password,
    managed_conn,
    process_no_show,
    reserve_pickup_slot,
    utc_now_iso,
    withdraw_rescue_offer,
)
from seed import seed_database  # noqa: E402


def test_rescue_offer_atomic_claim_and_deadlines() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "rescue.db", reset=True)
        with managed_conn(db_path) as conn:
            offers = conn.execute("SELECT id, status, expires_at, safe_until FROM rescue_offers ORDER BY id").fetchall()
            assert len(offers) == 2
            assert all(o["status"] == "OPEN" for o in offers)

            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            staff01 = conn.execute("SELECT id FROM users WHERE email = 'staff01@demo.local'").fetchone()["id"]

            # Claim offer 1 -> succeeds
            claim = claim_rescue_offer(conn, offers[0]["id"], s01)
            assert claim["status"] == "CLAIMED"

            # Second claim on offer 1 -> OFFER_TAKEN
            with pytest.raises(SmartCanteenDBError) as exc_taken:
                claim_rescue_offer(conn, offers[0]["id"], staff01)
            assert exc_taken.value.code == "OFFER_TAKEN"

            # Claim offer 2 with timestamp past its expiry / safe_until -> OFFER_EXPIRED
            with pytest.raises(SmartCanteenDBError) as exc_exp:
                claim_rescue_offer(conn, offers[1]["id"], staff01, now_utc=utc_now_iso(7200))
            assert exc_exp.value.code == "OFFER_EXPIRED"

            # DB constraint rejects creating offer where expires_at > safe_until
            oi_id = conn.execute("SELECT id FROM order_items LIMIT 1").fetchone()["id"]
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO rescue_offers (order_item_id, item_name, qty, price_paise, safe_until, expires_at, status)
                    VALUES (?, 'Unsafe Item', 1, 1000, ?, ?, 'OPEN')
                    """,
                    (oi_id, utc_now_iso(600), utc_now_iso(1200)),
                )


def test_noshow_grace_period_trusted_rescue_and_50_concurrent_claims() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "rescue_50.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            samosa_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Samosa'").fetchone()["id"]
            slot = conn.execute(
                "SELECT id, ends_at FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at LIMIT 1"
            ).fetchone()

            o = create_order(conn, s01, "STUDENT", [{"menu_item_id": samosa_id, "qty": 1}], "ns-ord-1")
            reserve_pickup_slot(conn, o["order_id"], s01, slot["id"], "ns-sr-1")
            confirm_payment(conn, o["order_id"], s01, "ns-pay-1")
            with begin_immediate(conn):
                conn.execute("UPDATE orders SET status = 'PREPARING' WHERE id = ?", (o["order_id"],))
                conn.execute("UPDATE orders SET status = 'READY', updated_at = ? WHERE id = ?", (slot["ends_at"], o["order_id"]))

            # Too early (equal to slot.ends_at, before +10m grace_min) -> rejected
            with pytest.raises(SmartCanteenDBError) as exc_early:
                process_no_show(conn, o["order_id"], kitchen, now_utc=slot["ends_at"])
            assert exc_early.value.code == "VALIDATION_ERROR"

            # After grace period -> flagged and reliability reduced from 100 to 85 (D3 default -15)
            from datetime import datetime, timedelta, timezone
            after_grace = (
                datetime.strptime(slot["ends_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                + timedelta(minutes=11)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            ns = process_no_show(conn, o["order_id"], kitchen, now_utc=after_grace)
            assert ns["status"] == "FLAGGED"
            rel = conn.execute("SELECT score FROM user_reliability WHERE user_id = ?", (s01,)).fetchone()["score"]
            assert int(rel) == 85

            # Server-side create_rescue_offer computes safe_until from max_hold_minutes (45m for Samosa)
            oi_id = conn.execute("SELECT id FROM order_items WHERE order_id = ?", (o["order_id"],)).fetchone()["id"]
            offer = create_rescue_offer(conn, oi_id, 1500, kitchen, expires_in_min=30, now_utc=after_grace)
            assert offer["status"] == "OPEN"

            # Create 50 users and race them on the single rescue offer
            pw = hash_password("race123")
            claimers = []
            with begin_immediate(conn):
                for i in range(50):
                    uid = int(
                        conn.execute(
                            "INSERT INTO users (email, password_hash, name, role, is_active) VALUES (?, ?, ?, 'STUDENT', 1)",
                            (f"claimer_{i}@demo.local", pw, f"Claimer {i}"),
                        ).lastrowid
                    )
                    claimers.append(uid)

        barrier = threading.Barrier(50)
        results = []
        lock = threading.Lock()

        def worker(uid: int) -> None:
            barrier.wait()
            try:
                with managed_conn(db_path, timeout_ms=10000) as tconn:
                    claim_rescue_offer(tconn, offer["offer_id"], uid, now_utc=after_grace)
                with lock:
                    results.append("OK")
            except SmartCanteenDBError as exc:
                with lock:
                    results.append(exc.code)

        threads = [threading.Thread(target=worker, args=(u,)) for u in claimers]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert results.count("OK") == 1
        assert results.count("OFFER_TAKEN") == 49


def test_duplicate_active_rescue_offer_prevention_and_concurrency() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = seed_database(Path(tmp) / "rescue_dup.db", reset=True)
        with managed_conn(db_path) as conn:
            s01 = conn.execute("SELECT id FROM users WHERE email = 'student01@demo.local'").fetchone()["id"]
            s07 = conn.execute("SELECT id FROM users WHERE email = 'student07@demo.local'").fetchone()["id"]
            kitchen = conn.execute("SELECT id FROM users WHERE email = 'kitchen01@demo.local'").fetchone()["id"]
            samosa_id = conn.execute("SELECT id FROM menu_items WHERE name = 'Samosa'").fetchone()["id"]
            slot = conn.execute(
                "SELECT id, ends_at FROM pickup_slots WHERE lane = 'STUDENT' AND is_exceptional_final = 0 ORDER BY starts_at LIMIT 1"
            ).fetchone()

            o = create_order(conn, s01, "STUDENT", [{"menu_item_id": samosa_id, "qty": 2}], "rd-ord-1")
            reserve_pickup_slot(conn, o["order_id"], s01, slot["id"], "rd-sr-1")
            confirm_payment(conn, o["order_id"], s01, "rd-pay-1")
            with begin_immediate(conn):
                conn.execute("UPDATE orders SET status = 'PREPARING' WHERE id = ?", (o["order_id"],))
                conn.execute("UPDATE orders SET status = 'READY', updated_at = ? WHERE id = ?", (slot["ends_at"], o["order_id"]))

            from datetime import datetime, timedelta, timezone
            after_grace = (
                datetime.strptime(slot["ends_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                + timedelta(minutes=11)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            process_no_show(conn, o["order_id"], kitchen, now_utc=after_grace)
            oi_id = int(conn.execute("SELECT id FROM order_items WHERE order_id = ?", (o["order_id"],)).fetchone()["id"])

            # 1. First OPEN offer succeeds
            off1 = create_rescue_offer(conn, oi_id, 2000, kitchen, expires_in_min=5, now_utc=after_grace)
            assert off1["status"] == "OPEN"

            # 2. Second OPEN offer on same order_item_id rejected
            with pytest.raises(SmartCanteenDBError) as exc_dup1:
                create_rescue_offer(conn, oi_id, 1800, kitchen, expires_in_min=10, now_utc=after_grace)
            assert exc_dup1.value.code == "IDEMPOTENCY_CONFLICT"

            # 3. Withdrawn offer permits a new valid offer
            withdraw_rescue_offer(conn, off1["offer_id"], kitchen, "Reprice", now_utc=after_grace)
            off2 = create_rescue_offer(conn, oi_id, 1800, kitchen, expires_in_min=5, now_utc=after_grace)
            assert off2["status"] == "OPEN"

            # 4. Expired offer permits a new valid offer while still within safe_until
            after_exp = (
                datetime.strptime(after_grace, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                + timedelta(minutes=6)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            cleanup_expired_reservations(conn, now_utc=after_exp)
            assert conn.execute("SELECT status FROM rescue_offers WHERE id = ?", (off2["offer_id"],)).fetchone()["status"] == "EXPIRED"

            # 5. Concurrent attempts to create offers on same order_item_id: exactly 1 succeeds
        barrier = threading.Barrier(15)
        conc_outcomes: list[str] = []
        lock = threading.Lock()

        def creator_worker() -> None:
            barrier.wait()
            try:
                with managed_conn(db_path, timeout_ms=10000) as tconn:
                    create_rescue_offer(tconn, oi_id, 1500, kitchen, expires_in_min=10, now_utc=after_exp)
                with lock:
                    conc_outcomes.append("OK")
            except SmartCanteenDBError as exc:
                with lock:
                    conc_outcomes.append(exc.code)

        threads = [threading.Thread(target=creator_worker) for _ in range(15)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert conc_outcomes.count("OK") == 1
        assert conc_outcomes.count("IDEMPOTENCY_CONFLICT") == 14

        # 6. Claiming the active offer moves to CLAIMED and continues blocking new offers
        with managed_conn(db_path) as conn:
            active_id = int(conn.execute("SELECT id FROM rescue_offers WHERE order_item_id = ? AND status = 'OPEN'", (oi_id,)).fetchone()["id"])
            claim_rescue_offer(conn, active_id, s07, now_utc=after_exp)
            with pytest.raises(SmartCanteenDBError) as exc_claimed:
                create_rescue_offer(conn, oi_id, 1500, kitchen, expires_in_min=5, now_utc=after_exp)
            assert exc_claimed.value.code == "IDEMPOTENCY_CONFLICT"
