"""
Fair deterministic SmartCanteen vs. Baseline discrete-event queueing simulator.
Both systems process the EXACT same generated scenario (same students, service times,
abandonment threshold, no-show flags, and waste formula). All records carry label='SIMULATED'.

Usage:
    python database/simulator.py --students 500 --seed 42
"""
from __future__ import annotations

import argparse
import heapq
import json
import random
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from db_helpers import begin_immediate, init_db, managed_conn, resolve_db_path, utc_now_iso

MAX_WAIT_MIN = 12.0
WASTE_DEFINITION = "(abandoned_orders + unrescued_no_shows) / total_orders"


def generate_scenario(
    seed: int,
    student_count: int,
    window_min: int = 50,
    slot_minutes: int = 5,
    no_show_prob: float = 0.04,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    num_slots = window_min // slot_minutes
    scenario: list[dict[str, Any]] = []
    for idx in range(student_count):
        roll = rng.random()
        lane = "STUDENT" if roll < 0.74 else ("STAFF" if roll < 0.84 else "OFFLINE")
        base_handover = 0.75 if lane == "STAFF" else 0.5
        scenario.append({
            "student_id": idx,
            "lane": lane,
            "surge_arrival_min": round(window_min * rng.betavariate(1.4, 5.0), 3),
            "preferred_slot": rng.randrange(num_slots),
            "slot_offset_frac": rng.random(),
            "service_time_min": round(max(0.25, rng.normalvariate(base_handover, base_handover * 0.15)), 4),
            "is_no_show": rng.random() < no_show_prob,
            "rescue_roll": rng.random(),
        })
    return scenario


def _simulate_baseline(scenario: list[dict[str, Any]], window_min: int = 50, counters: int = 5) -> dict[str, Any]:
    ordered = sorted(scenario, key=lambda c: c["surge_arrival_min"])
    free_at = [0.0] * counters
    heapq.heapify(free_at)
    waits: list[float] = []
    events: list[tuple[float, float]] = []
    abandoned = served = no_shows = 0
    busy_min = last_finish = 0.0

    for cust in ordered:
        arr = cust["surge_arrival_min"]
        earliest = heapq.heappop(free_at)
        start_t = max(arr, earliest)
        wait = start_t - arr
        if wait > MAX_WAIT_MIN:
            abandoned += 1
            events.append((arr, arr + MAX_WAIT_MIN))
            heapq.heappush(free_at, earliest)
            continue
        if cust["is_no_show"]:
            no_shows += 1
            heapq.heappush(free_at, earliest)
            continue
        finish_t = start_t + cust["service_time_min"]
        heapq.heappush(free_at, finish_t)
        waits.append(wait)
        events.append((arr, start_t))
        served += 1
        busy_min += cust["service_time_min"]
        last_finish = max(last_finish, finish_t)

    horizon = max(float(window_min), last_finish)
    samples = [t * 0.5 for t in range(int(horizon * 2) + 1)]
    q_lens = [sum(1 for a, s in events if a <= t < s) for t in samples]
    total = len(scenario)
    wasted = abandoned + no_shows  # Baseline has 0% rescue recovery
    return {
        "students_simulated": total,
        "orders_served": served,
        "abandoned_orders": abandoned,
        "no_shows": no_shows,
        "rescued_orders": 0,
        "overproduction_pct": 0.0,
        "waste_definition": WASTE_DEFINITION,
        "avg_wait_min": round(sum(waits) / len(waits), 3) if waits else 0.0,
        "avg_queue_len": round(sum(q_lens) / len(q_lens), 3) if q_lens else 0.0,
        "orders_per_min": round(served / horizon, 3) if horizon > 0 else 0.0,
        "food_waste_pct": round((wasted / total) * 100.0, 2) if total > 0 else 0.0,
        "utilization_pct": round(min(100.0, (busy_min / (counters * horizon)) * 100.0), 2) if horizon > 0 else 0.0,
    }


def _simulate_smart(
    scenario: list[dict[str, Any]],
    window_min: int = 50,
    slot_minutes: int = 5,
    student_counters: int = 3,
    staff_counters: int = 1,
    offline_counters: int = 1,
    rescue_recovery_rate: float = 0.75,
) -> dict[str, Any]:
    num_slots = window_min // slot_minutes
    caps = {
        "STUDENT": student_counters * int(slot_minutes / 0.5),
        "STAFF": staff_counters * int(slot_minutes / 0.75),
        "OFFLINE": offline_counters * int(slot_minutes / 0.5),
    }
    lane_buckets: dict[str, list[list[dict[str, Any]]]] = {
        lane: [[] for _ in range(num_slots)] for lane in caps
    }
    overflow_slot = num_slots
    for cust in scenario:
        lane = cust["lane"]
        cand = sorted(range(num_slots), key=lambda s: (len(lane_buckets[lane][s]), abs(s - cust["preferred_slot"])))
        placed = False
        for s_idx in cand:
            if len(lane_buckets[lane][s_idx]) < caps[lane]:
                lane_buckets[lane][s_idx].append(cust)
                placed = True
                break
        if not placed:
            # Never drop demand: queue into overflow slot on same lane
            while len(lane_buckets[lane]) <= overflow_slot:
                lane_buckets[lane].append([])
            lane_buckets[lane][overflow_slot].append(cust)

    lane_counters = {"STUDENT": student_counters, "STAFF": staff_counters, "OFFLINE": offline_counters}
    waits: list[float] = []
    events: list[tuple[float, float]] = []
    abandoned = served = no_shows = rescued = 0
    busy_min = last_finish = 0.0

    for lane, counters in lane_counters.items():
        free_at = [0.0] * counters
        heapq.heapify(free_at)
        for s_idx, bucket in enumerate(lane_buckets[lane]):
            s_start = s_idx * slot_minutes
            arrivals = sorted(
                ((s_start + c["slot_offset_frac"] * slot_minutes, c) for c in bucket),
                key=lambda x: x[0],
            )
            for arr, cust in arrivals:
                if cust["is_no_show"]:
                    no_shows += 1
                    if cust["rescue_roll"] < rescue_recovery_rate:
                        rescued += 1
                    continue
                earliest = heapq.heappop(free_at)
                start_t = max(arr, earliest)
                wait = start_t - arr
                if wait > MAX_WAIT_MIN:
                    abandoned += 1
                    events.append((arr, arr + MAX_WAIT_MIN))
                    heapq.heappush(free_at, earliest)
                    continue
                finish_t = start_t + cust["service_time_min"]
                heapq.heappush(free_at, finish_t)
                waits.append(wait)
                events.append((arr, start_t))
                served += 1
                busy_min += cust["service_time_min"]
                last_finish = max(last_finish, finish_t)

    total_counters = student_counters + staff_counters + offline_counters
    horizon = max(float(window_min), last_finish)
    samples = [t * 0.5 for t in range(int(horizon * 2) + 1)]
    q_lens = [sum(1 for a, s in events if a <= t < s) for t in samples]
    total = len(scenario)
    wasted = abandoned + max(0, no_shows - rescued)
    return {
        "students_simulated": total,
        "orders_served": served,
        "abandoned_orders": abandoned,
        "no_shows": no_shows,
        "rescued_orders": rescued,
        "overproduction_pct": 0.0,
        "waste_definition": WASTE_DEFINITION,
        "avg_wait_min": round(sum(waits) / len(waits), 3) if waits else 0.0,
        "avg_queue_len": round(sum(q_lens) / len(q_lens), 3) if q_lens else 0.0,
        "orders_per_min": round(served / horizon, 3) if horizon > 0 else 0.0,
        "food_waste_pct": round((wasted / total) * 100.0, 2) if total > 0 else 0.0,
        "utilization_pct": round(min(100.0, (busy_min / (total_counters * horizon)) * 100.0), 2) if horizon > 0 else 0.0,
    }


def run_simulation(students: int = 500, seed: int = 42, db_path: str | Path | None = None) -> dict[str, Any]:
    resolved = init_db(db_path=db_path, reset=False)
    scenario = generate_scenario(seed=seed, student_count=students)
    started_at = utc_now_iso()
    baseline_metrics = _simulate_baseline(scenario)
    smart_metrics = _simulate_smart(scenario)
    completed_at = utc_now_iso()

    params = {
        "students": students, "seed": seed, "window_min": 50, "slot_minutes": 5,
        "counters_student": 3, "counters_staff": 1, "counters_offline": 1,
        "shared_scenario": True, "waste_definition": WASTE_DEFINITION,
    }
    with managed_conn(resolved) as conn:
        with begin_immediate(conn):
            run_id = int(conn.execute(
                "INSERT INTO simulation_runs (seed, student_count, parameters_json, started_at, completed_at, status) "
                "VALUES (?, ?, ?, ?, ?, 'COMPLETED')",
                (seed, students, json.dumps(params, sort_keys=True), started_at, completed_at),
            ).lastrowid)
            for sys_name, metrics in (("BASELINE", baseline_metrics), ("SMART", smart_metrics)):
                conn.execute(
                    "INSERT INTO simulation_records (run_id, system, metrics_json, label, created_at) "
                    "VALUES (?, ?, ?, 'SIMULATED', ?)",
                    (run_id, sys_name, json.dumps(metrics, sort_keys=True), completed_at),
                )
    return {"run_id": run_id, "seed": seed, "students": students, "label": "SIMULATED",
            "BASELINE": baseline_metrics, "SMART": smart_metrics}


def main() -> int:
    parser = argparse.ArgumentParser(description="Run fair SmartCanteen BASELINE vs SMART simulation.")
    parser.add_argument("--students", type=int, default=500)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--db-path", type=str, default=None)
    args = parser.parse_args()
    print(json.dumps(run_simulation(students=args.students, seed=args.seed, db_path=resolve_db_path(args.db_path)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
