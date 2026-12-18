"""Smart buffer pickup-slot generation, listing, and atomic BEGIN IMMEDIATE booking."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from app.db import immediate_transaction
from app.exceptions import (
    ForbiddenError,
    InvalidSlotConfigError,
    InvalidStatusTransitionError,
    NotFoundError,
    ReliabilityRestrictionError,
    SlotFullError,
    TimetableInfeasibleError,
    ValidationAppError,
)
from app.schemas.slots import BookSlotResponse, SlotResponse
from app.security.rbac import AuthenticatedUser
from app.services.bita_service import evaluate_bita_for_booking, log_bita_decision
from app.services.capacity_service import (
    OrderWorkload,
    check_slot_capacity_and_workload,
    compute_order_workload,
    record_workload_reservation,
)
from app.services.config_service import get_typed_config
from app.services.inventory_service import reserve_inventory_for_order
from app.services.notification_service import notify_user
from app.utils.datetime_utils import parse_utc_iso, to_utc_iso, utc_now, utc_now_iso
from app.utils.idempotency import check_idempotency, compute_request_hash, save_idempotency

SLOT_LANES = ("STUDENT", "STAFF", "OFFLINE")


def compute_slot_capacity(counters: int, slot_minutes: int | float, handover_min: float) -> int:
    """Compute per-slot capacity using counters * floor(slot_minutes / handover_min)."""
    if counters <= 0 or slot_minutes <= 0 or handover_min <= 0:
        raise InvalidSlotConfigError(
            "counters, slot_minutes, and handover_min must all be positive.",
            {"counters": counters, "slot_minutes": slot_minutes, "handover_min": handover_min},
        )
    per_counter = math.floor(float(slot_minutes) / float(handover_min))
    if per_counter < 1:
        raise InvalidSlotConfigError(
            "handover_min cannot exceed slot_minutes (slot capacity would be zero).",
            {"slot_minutes": slot_minutes, "handover_min": handover_min},
        )
    return int(counters) * int(per_counter)


def _parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise InvalidSlotConfigError("Break window time must be in HH:MM format.", {"value": value})
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        return time(hour=hour, minute=minute)
    except ValueError as exc:
        raise InvalidSlotConfigError("Invalid HH:MM break window time.", {"value": value}) from exc


def _parse_break_windows(raw_windows: str) -> list[tuple[time, time]]:
    stripped = raw_windows.strip()
    if not stripped:
        raise InvalidSlotConfigError("break_windows configuration cannot be empty.")

    windows: list[tuple[time, time]] = []
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise InvalidSlotConfigError("Invalid JSON in break_windows configuration.") from exc
        if not isinstance(parsed, list) or not parsed:
            raise InvalidSlotConfigError("break_windows JSON must be a non-empty list.")
        for entry in parsed:
            if not isinstance(entry, dict) or "start" not in entry or "end" not in entry:
                raise InvalidSlotConfigError("Each break window entry must have 'start' and 'end'.")
            windows.append((_parse_hhmm(str(entry["start"])), _parse_hhmm(str(entry["end"]))))
    else:
        for chunk in stripped.split(","):
            item = chunk.strip()
            if not item:
                continue
            bounds = item.split("-")
            if len(bounds) != 2:
                raise InvalidSlotConfigError(
                    "Each break window must be formatted as HH:MM-HH:MM.",
                    {"window": item},
                )
            windows.append((_parse_hhmm(bounds[0]), _parse_hhmm(bounds[1])))

    if not windows:
        raise InvalidSlotConfigError("At least one valid break window is required.")
    return windows


def generate_today_slots(
    conn: sqlite3.Connection,
    *,
    target_date: date | None = None,
) -> int:
    """Idempotently generate today's pickup_slots for STUDENT, STAFF, and OFFLINE lanes."""
    cfg = get_typed_config(conn)
    slot_minutes = int(cfg["slot_minutes"])
    counters = int(cfg["counters"])
    handover_min = float(cfg["handover_min"])
    min_final_slot_min = int(cfg["min_final_slot_min"])
    campus_offset_min = int(cfg["campus_tz_offset_minutes"])

    if slot_minutes <= 0:
        raise InvalidSlotConfigError("slot_minutes must be positive.", {"slot_minutes": slot_minutes})
    if min_final_slot_min <= 0 or min_final_slot_min >= slot_minutes:
        raise InvalidSlotConfigError(
            "min_final_slot_min must be > 0 and < slot_minutes.",
            {"min_final_slot_min": min_final_slot_min, "slot_minutes": slot_minutes},
        )

    slot_capacity = compute_slot_capacity(counters, slot_minutes, handover_min)
    windows = _parse_break_windows(str(cfg["break_windows"]))

    day = target_date if target_date is not None else utc_now().date()
    campus_tz = timezone(timedelta(minutes=campus_offset_min))

    planned_windows: list[tuple[str, str, int]] = []
    for start_t, end_t in windows:
        win_start = datetime.combine(day, start_t, tzinfo=campus_tz)
        win_end = datetime.combine(day, end_t, tzinfo=campus_tz)
        if win_end <= win_start:
            raise InvalidSlotConfigError(
                "Break window end time must be after start time.",
                {"start": start_t.strftime("%H:%M"), "end": end_t.strftime("%H:%M")},
            )
        total_min = int((win_end - win_start).total_seconds() // 60)
        if total_min < slot_minutes:
            raise InvalidSlotConfigError(
                "Break window duration is shorter than slot_minutes (cannot produce equal non-final slots).",
                {"window_minutes": total_min, "slot_minutes": slot_minutes},
            )

        full_count = total_min // slot_minutes
        remainder = total_min % slot_minutes

        for i in range(full_count):
            s_dt = win_start + timedelta(minutes=i * slot_minutes)
            e_dt = s_dt + timedelta(minutes=slot_minutes)
            planned_windows.append((to_utc_iso(s_dt), to_utc_iso(e_dt), 0))

        if remainder >= min_final_slot_min:
            s_dt = win_start + timedelta(minutes=full_count * slot_minutes)
            planned_windows.append((to_utc_iso(s_dt), to_utc_iso(win_end), 1))

    inserted = 0
    with immediate_transaction(conn):
        for lane in SLOT_LANES:
            for starts_at, ends_at, is_final in planned_windows:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO pickup_slots (
                        lane, starts_at, ends_at, capacity, booked, offline_booked,
                        status, is_exceptional_final
                    ) VALUES (?, ?, ?, ?, 0, 0, 'OPEN', ?)
                    """,
                    (lane, starts_at, ends_at, slot_capacity, is_final),
                )
                inserted += int(cur.rowcount)
    return inserted


def _to_slot_response(row: sqlite3.Row, offline_pct: int) -> SlotResponse:
    capacity = int(row["capacity"])
    booked = int(row["booked"])
    offline_floor = math.ceil(capacity * (offline_pct / 100.0))
    online_limit = max(0, capacity - offline_floor)
    remaining = max(0, online_limit - booked)
    return SlotResponse(
        id=int(row["id"]),
        starts_at=str(row["starts_at"]),
        ends_at=str(row["ends_at"]),
        capacity=capacity,
        booked=booked,
        remaining=remaining,
        is_exceptional_final=bool(row["is_exceptional_final"]),
    )


def list_slots(conn: sqlite3.Connection, *, lane: str) -> list[SlotResponse]:
    """Return active OPEN pickup slots for a lane with server-computed remaining capacity."""
    normalized_lane = lane.strip().upper()
    if normalized_lane not in SLOT_LANES:
        raise ValidationAppError("lane must be STUDENT, STAFF, or OFFLINE.", {"lane": lane})

    cfg = get_typed_config(conn)
    now_iso = utc_now_iso()
    rows = conn.execute(
        """
        SELECT id, lane, starts_at, ends_at, capacity, booked, status, is_exceptional_final
        FROM pickup_slots
        WHERE lane = ?
          AND status = 'OPEN'
          AND ends_at > ?
        ORDER BY starts_at ASC, id ASC
        """,
        (normalized_lane, now_iso),
    ).fetchall()
    return [_to_slot_response(r, cfg["offline_pct"]) for r in rows]


def _find_alternative_slots(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    order_id: int,
    order_created_at: str,
    lane: str,
    target_slot: sqlite3.Row,
    workload: OrderWorkload,
    cfg: dict[str, Any],
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Rank and return up to 3 feasible alternative slots using BITA feasibility + Smart Buffer load balancing."""
    now_iso = utc_now_iso()
    target_start = parse_utc_iso(str(target_slot["starts_at"]))
    excluded_slot_id = int(target_slot["id"])

    candidates = conn.execute(
        """
        SELECT *
        FROM pickup_slots
        WHERE lane = ?
          AND id != ?
          AND status = 'OPEN'
          AND ends_at > ?
        ORDER BY starts_at ASC, id ASC
        """,
        (lane, excluded_slot_id, now_iso),
    ).fetchall()

    scored_alternatives: list[tuple[tuple[int, float, float, int], dict[str, Any]]] = []
    for cand in candidates:
        ok, _, check_details = check_slot_capacity_and_workload(
            conn,
            slot=cand,
            workload=workload,
            cfg=cfg,
        )
        if not ok:
            continue

        decision = evaluate_bita_for_booking(
            conn,
            user_id=user_id,
            order_id=order_id,
            slot=cand,
            order_prep_min=workload.prep_load_min,
            existing_prep_min=float(check_details.get("existing_prep_min", 0.0)),
            existing_counter_sec=float(check_details.get("existing_counter_sec", 0.0)),
            order_created_at=order_created_at,
            cfg=cfg,
            capacity_passed=True,
        )
        slot_resp = _to_slot_response(cand, cfg["offline_pct"])
        online_limit = max(1, slot_resp.booked + slot_resp.remaining)
        occupancy_ratio = slot_resp.booked / online_limit
        prep_ratio = float(check_details.get("existing_prep_min", 0.0)) / max(
            1.0, float(cfg["prep_workload_capacity_min"])
        )
        load_score = (occupancy_ratio + prep_ratio) / 2.0
        time_diff_min = abs((parse_utc_iso(slot_resp.starts_at) - target_start).total_seconds()) / 60.0

        sort_key = (0 if decision.feasible else 1, round(load_score, 3), round(time_diff_min, 2), slot_resp.id)
        payload = slot_resp.model_dump()
        payload["bita_feasible"] = decision.feasible
        scored_alternatives.append((sort_key, payload))

    scored_alternatives.sort(key=lambda pair: pair[0])
    return [item for _, item in scored_alternatives[:limit]]


def book_slot_for_order(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    order_id: int,
    slot_id: int,
    idempotency_key: str,
    full_prepay: bool = True,
) -> BookSlotResponse:
    """Atomically validate reliability/capacity/BITA, reserve inventory, hold slot, and log BITA decision."""
    request_hash = compute_request_hash(
        {"order_id": order_id, "slot_id": slot_id, "full_prepay": full_prepay}
    )
    scope = f"book_slot:{order_id}"
    timetable_error: TimetableInfeasibleError | None = None
    response: BookSlotResponse | None = None

    with immediate_transaction(conn):
        # 1-3. Idempotency check inside write transaction
        existing = check_idempotency(
            conn,
            user_id=user.id,
            scope=scope,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            _, cached_body = existing
            return BookSlotResponse(**cached_body)

        # 4. Verify order ownership
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None:
            raise NotFoundError("Order not found.", {"order_id": order_id})
        if int(order["user_id"]) != user.id:
            raise ForbiddenError("You can only book slots for your own orders.")

        # 5. Verify order is eligible for slot booking
        if order["status"] != "PLACED":
            raise InvalidStatusTransitionError(
                f"Order in status '{order['status']}' is not eligible for slot booking.",
                {"order_id": order_id, "status": order["status"]},
            )

        # 6-7. Verify slot exists, is open, hasn't ended, and matches order lane
        slot = conn.execute("SELECT * FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
        if slot is None:
            raise NotFoundError("Pickup slot not found.", {"slot_id": slot_id})
        if str(slot["lane"]) != str(order["lane"]):
            raise ForbiddenError(
                "Slot lane does not match order lane.",
                {"order_lane": order["lane"], "slot_lane": slot["lane"]},
            )

        now = utc_now()
        now_iso = to_utc_iso(now)
        if str(slot["ends_at"]) <= now_iso:
            raise InvalidStatusTransitionError(
                "Selected pickup slot window has already ended.",
                {"slot_id": slot_id, "ends_at": slot["ends_at"]},
            )

        cfg = get_typed_config(conn)

        # Reliability policy enforcement
        user_row = conn.execute(
            "SELECT reliability_score FROM users WHERE id = ?",
            (user.id,),
        ).fetchone()
        reliability_score = float(user_row["reliability_score"]) if user_row else user.reliability_score
        reliability_threshold = float(cfg["reliability_threshold"])
        if reliability_score < reliability_threshold:
            qty_row = conn.execute(
                "SELECT COALESCE(SUM(qty), 0) AS total_qty FROM order_items WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            total_qty = int(qty_row["total_qty"]) if qty_row else 0
            max_items_qty = 2
            if (not full_prepay) or total_qty > max_items_qty:
                raise ReliabilityRestrictionError(
                    "Low reliability score restricts booking to full prepayment and a maximum of 2 items.",
                    {
                        "policy": {
                            "requires_full_prepay": True,
                            "max_items_qty": max_items_qty,
                            "reliability_threshold": reliability_threshold,
                        },
                        "reliability_score": reliability_score,
                        "order_total_qty": total_qty,
                        "full_prepay": full_prepay,
                    },
                )

        workload = compute_order_workload(conn, order_id)

        # 8-12. Recalculate occupancy, offline floor, prep workload, station workload, counter workload
        ok, reason_msg, check_details = check_slot_capacity_and_workload(
            conn,
            slot=slot,
            workload=workload,
            cfg=cfg,
        )
        if not ok:
            alternatives = _find_alternative_slots(
                conn,
                user_id=user.id,
                order_id=order_id,
                order_created_at=str(order["created_at"]),
                lane=str(order["lane"]),
                target_slot=slot,
                workload=workload,
                cfg=cfg,
                limit=3,
            )
            raise SlotFullError(
                reason_msg or "The selected pickup slot is full.",
                {**check_details, "alternatives": alternatives},
            )

        # Evaluate BITA BEFORE mutating slot/inventory so infeasible breaks log BITA decision without partial booking
        bita_decision = evaluate_bita_for_booking(
            conn,
            user_id=user.id,
            order_id=order_id,
            slot=slot,
            order_prep_min=workload.prep_load_min,
            existing_prep_min=float(check_details.get("existing_prep_min", 0.0)),
            existing_counter_sec=float(check_details.get("existing_counter_sec", 0.0)),
            order_created_at=str(order["created_at"]),
            cfg=cfg,
            capacity_passed=True,
        )
        if bita_decision.rejection_reason == "INSUFFICIENT_BREAK_SLACK":
            alternatives = _find_alternative_slots(
                conn,
                user_id=user.id,
                order_id=order_id,
                order_created_at=str(order["created_at"]),
                lane=str(order["lane"]),
                target_slot=slot,
                workload=workload,
                cfg=cfg,
                limit=3,
            )
            log_bita_decision(
                conn,
                order_id=order_id,
                user_id=user.id,
                slot_id=slot_id,
                user_category=user.role,
                decision=bita_decision,
            )
            timetable_error = TimetableInfeasibleError(
                "Selected pickup slot is infeasible for your break timetable.",
                {
                    "rejection_reason": "INSUFFICIENT_BREAK_SLACK",
                    "remaining_slack_min": bita_decision.remaining_slack_min,
                    "alternatives": alternatives,
                },
            )
        else:
            offline_floor = math.ceil(int(slot["capacity"]) * (cfg["offline_pct"] / 100.0))
            cur = conn.execute(
                """
                UPDATE pickup_slots
                SET booked = booked + 1
                WHERE id = ?
                  AND status = 'OPEN'
                  AND booked < capacity - ?
                """,
                (slot_id, offline_floor),
            )
            if cur.rowcount == 0:
                alternatives = _find_alternative_slots(
                    conn,
                    user_id=user.id,
                    order_id=order_id,
                    order_created_at=str(order["created_at"]),
                    lane=str(order["lane"]),
                    target_slot=slot,
                    workload=workload,
                    cfg=cfg,
                    limit=3,
                )
                raise SlotFullError(
                    "The selected pickup slot is full.",
                    {"slot_id": slot_id, "alternatives": alternatives},
                )

            # 13. Reserve inventory conditionally (rolls back whole transaction on OUT_OF_STOCK)
            reserve_inventory_for_order(conn, order_id=order_id, actor_user_id=user.id)

            # 14. Create HELD reservation
            expires_iso = to_utc_iso(now + timedelta(minutes=int(cfg["reservation_hold_minutes"])))

            res_cur = conn.execute(
                """
                INSERT INTO slot_reservations (
                    order_id, slot_id, user_id, status, expires_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'HELD', ?, ?, ?)
                """,
                (order_id, slot_id, user.id, expires_iso, now_iso, now_iso),
            )
            reservation_id = int(res_cur.lastrowid)

            # 15. Record workload reservation
            record_workload_reservation(
                conn,
                reservation_id=reservation_id,
                order_id=order_id,
                slot_id=slot_id,
                lane=str(order["lane"]),
                workload=workload,
            )

            # 16. Update order to SLOT_HELD
            conn.execute(
                """
                UPDATE orders
                SET status = 'SLOT_HELD', slot_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (slot_id, now_iso, order_id),
            )
            conn.execute(
                """
                INSERT INTO order_status_history (
                    order_id, from_status, to_status, changed_by, reason, created_at
                ) VALUES (?, 'PLACED', 'SLOT_HELD', ?, 'Slot held for checkout', ?)
                """,
                (order_id, user.id, now_iso),
            )

            # 17. Log BITA decision & notification
            log_bita_decision(
                conn,
                order_id=order_id,
                user_id=user.id,
                slot_id=slot_id,
                user_category=user.role,
                decision=bita_decision,
            )
            notify_user(
                conn,
                user_id=user.id,
                event_type="SLOT_BOOKED",
                message=f"Pickup slot #{slot_id} held for order #{order_id} until {expires_iso}.",
            )

            updated_slot = conn.execute("SELECT * FROM pickup_slots WHERE id = ?", (slot_id,)).fetchone()
            response = BookSlotResponse(
                reservation_id=reservation_id,
                status="HELD",
                expires_at=expires_iso,
                slot=_to_slot_response(updated_slot, cfg["offline_pct"]),
            )
            save_idempotency(
                conn,
                user_id=user.id,
                scope=scope,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response_status=200,
                response_body=response.model_dump(),
            )

    if timetable_error is not None:
        raise timetable_error
    assert response is not None
    return response
