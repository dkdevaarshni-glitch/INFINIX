"""Break-Aware Intelligent Token Allocation (BITA) multi-stage decision engine."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.utils.datetime_utils import parse_utc_iso, utc_now, utc_now_iso


@dataclass(frozen=True)
class BitaDecision:
    feasible: bool
    remaining_slack_min: float
    priority_score: float
    is_estimated: bool
    expected_wait_min: float
    rejection_reason: str | None
    reasoning: str


def evaluate_bita_for_booking(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    order_id: int,
    slot: sqlite3.Row,
    order_prep_min: float,
    existing_prep_min: float,
    existing_counter_sec: float,
    order_created_at: str,
    cfg: dict[str, Any],
    capacity_passed: bool = True,
    capacity_rejection_reason: str | None = None,
) -> BitaDecision:
    """Execute the 5-stage BITA decision pipeline.

    Stage 1 (Inputs): Resolve user timetable/walk times or documented defaults (`is_estimated`).
    Stage 2 (Feasibility): Compute remaining_slack = break_end - ref_time - walk_to - wait - walk_back - buffer.
    Stage 3 (Capacity Gate): Combine temporal feasibility with kitchen/station/counter capacity outcome.
    Stage 4 (Priority): Bounded score = 50 + urgency(0..30 if feasible) + reliability(-10..10) + aging(0..5).
    Stage 5 (Audit): Produce structured human-readable reasoning for `bita_decision_logs`.
    """
    user_row = conn.execute(
        """
        SELECT role, reliability_score, walk_to_canteen_min, walk_back_min, break_start_utc, break_end_utc
        FROM users
        WHERE id = ?
        """,
        (user_id,),
    ).fetchone()

    role = str(user_row["role"]) if user_row else "STUDENT"
    reliability = float(user_row["reliability_score"]) if user_row else 100.0

    # Stage 1: Resolve walking & timetable inputs
    is_estimated = False
    if user_row and user_row["walk_to_canteen_min"] is not None:
        walk_to = float(user_row["walk_to_canteen_min"])
    else:
        walk_to = float(cfg["default_walk_to_canteen_min"])
        is_estimated = True

    if user_row and user_row["walk_back_min"] is not None:
        walk_back = float(user_row["walk_back_min"])
    else:
        walk_back = float(cfg["default_walk_back_min"])
        is_estimated = True

    now = utc_now()
    slot_start = parse_utc_iso(str(slot["starts_at"]))
    slot_end = parse_utc_iso(str(slot["ends_at"]))

    if user_row and user_row["break_end_utc"]:
        break_end = parse_utc_iso(str(user_row["break_end_utc"]))
    else:
        break_end = max(now, slot_end) + timedelta(minutes=float(cfg["default_break_duration_min"]))
        is_estimated = True

    safety_buffer = float(cfg["bita_safety_buffer_min"])
    handover_min = float(cfg["handover_min"])
    counters = max(1, int(cfg["counters"]))

    # Stage 2: Expected prep + pickup wait and remaining slack
    counter_wait_min = (existing_counter_sec / 60.0) / counters
    expected_prep_and_pickup_wait = max(order_prep_min, counter_wait_min) + handover_min

    effective_pickup_start = max(now, slot_start)
    minutes_until_break_end = (break_end - effective_pickup_start).total_seconds() / 60.0

    remaining_slack = (
        minutes_until_break_end
        - walk_to
        - expected_prep_and_pickup_wait
        - walk_back
        - safety_buffer
    )
    temporal_feasible = remaining_slack >= 0.0

    # Stage 3: Combined feasibility + rejection classification
    feasible = temporal_feasible and capacity_passed
    rejection_reason: str | None = None
    if not capacity_passed:
        rejection_reason = capacity_rejection_reason or "CAPACITY_OR_WORKLOAD_EXCEEDED"
    elif not temporal_feasible:
        rejection_reason = "INSUFFICIENT_BREAK_SLACK"

    # Stage 4: Bounded priority calculation (never boost an impossible pickup)
    base_score = 50.0
    urgency_bonus = min(30.0, max(0.0, 30.0 - remaining_slack)) if temporal_feasible else 0.0
    min_rel = float(cfg.get("min_reliability_for_priority", 50.0))
    reliability_adj = max(-10.0, min(10.0, (reliability - min_rel) * 0.2))
    order_age_min = max(0.0, (now - parse_utc_iso(order_created_at)).total_seconds() / 60.0)
    aging_bonus = min(5.0, order_age_min * 0.5)

    priority_score = round(base_score + urgency_bonus + reliability_adj + aging_bonus, 2)

    # Stage 5: Structured human-readable reasoning
    est_tag = "estimated timetable/walk defaults" if is_estimated else "user timetable/walk profile"
    reasoning = (
        f"BITA ({est_tag}): lane={role}, slack={remaining_slack:.2f}m, "
        f"temporal_feasible={temporal_feasible}, capacity_passed={capacity_passed}, "
        f"wait={expected_prep_and_pickup_wait:.2f}m, walk={walk_to:.1f}+{walk_back:.1f}m, "
        f"buffer={safety_buffer:.1f}m, reliability={reliability:.1f}, priority={priority_score:.2f}."
    )
    if rejection_reason:
        reasoning += f" Rejection={rejection_reason}."

    return BitaDecision(
        feasible=feasible,
        remaining_slack_min=round(remaining_slack, 2),
        priority_score=priority_score,
        is_estimated=is_estimated,
        expected_wait_min=round(expected_prep_and_pickup_wait, 2),
        rejection_reason=rejection_reason,
        reasoning=reasoning,
    )


def log_bita_decision(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    user_id: int,
    slot_id: int,
    user_category: str,
    decision: BitaDecision,
) -> None:
    """Persist BITA allocation decision and human-readable reasoning."""
    conn.execute(
        """
        INSERT INTO bita_decision_logs (
            order_id, user_id, slot_id, user_category, feasible,
            remaining_slack_min, priority_score, is_estimated, reasoning, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            order_id,
            user_id,
            slot_id,
            user_category,
            1 if decision.feasible else 0,
            decision.remaining_slack_min,
            decision.priority_score,
            1 if decision.is_estimated else 0,
            decision.reasoning,
            utc_now_iso(),
        ),
    )
