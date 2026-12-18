"""Operational configuration service with validation and audit logging."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.db import immediate_transaction
from app.exceptions import ValidationAppError
from app.utils.datetime_utils import utc_now_iso

DEFAULT_CONFIG: dict[str, str] = {
    "slot_minutes": "5",
    "counters": "3",
    "handover_min": "0.5",
    "offline_pct": "20",
    "prep_workload_capacity_min": "60",
    "counter_workload_capacity_sec": "480",
    "station_workload_capacity_min": "40",
    "reservation_hold_minutes": "5",
    "grace_min": "15",
    "max_hold_minutes": "45",
    "bita_safety_buffer_min": "2",
    "default_walk_to_canteen_min": "4",
    "default_walk_back_min": "4",
    "default_break_duration_min": "30",
    "no_show_reliability_penalty": "10",
    "min_reliability_for_priority": "50",
    "reliability_threshold": "60",
    "ai_pending_action_ttl_min": "10",
    "break_windows": "10:30-10:50,12:30-13:20",
    "min_final_slot_min": "3",
    "campus_tz_offset_minutes": "330",
}

EDITABLE_ADMIN_KEYS = frozenset(
    {
        "slot_minutes",
        "counters",
        "handover_min",
        "offline_pct",
        "prep_workload_capacity_min",
        "counter_workload_capacity_sec",
        "station_workload_capacity_min",
        "reservation_hold_minutes",
        "grace_min",
        "max_hold_minutes",
    }
)


def get_raw_config_map(conn: sqlite3.Connection) -> dict[str, str]:
    """Load system_config merged over defaults."""
    merged = dict(DEFAULT_CONFIG)
    rows = conn.execute("SELECT key, value FROM system_config").fetchall()
    for row in rows:
        merged[str(row["key"])] = str(row["value"])
    return merged


def get_typed_config(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return parsed operational configuration values."""
    raw = get_raw_config_map(conn)
    return {
        "slot_minutes": int(raw["slot_minutes"]),
        "counters": int(raw["counters"]),
        "handover_min": float(raw["handover_min"]),
        "offline_pct": int(raw["offline_pct"]),
        "prep_workload_capacity_min": float(raw["prep_workload_capacity_min"]),
        "counter_workload_capacity_sec": float(raw["counter_workload_capacity_sec"]),
        "station_workload_capacity_min": float(raw["station_workload_capacity_min"]),
        "reservation_hold_minutes": int(raw["reservation_hold_minutes"]),
        "grace_min": int(raw["grace_min"]),
        "max_hold_minutes": int(raw["max_hold_minutes"]),
        "bita_safety_buffer_min": float(raw["bita_safety_buffer_min"]),
        "default_walk_to_canteen_min": float(raw["default_walk_to_canteen_min"]),
        "default_walk_back_min": float(raw["default_walk_back_min"]),
        "default_break_duration_min": float(raw["default_break_duration_min"]),
        "no_show_reliability_penalty": float(raw["no_show_reliability_penalty"]),
        "min_reliability_for_priority": float(raw["min_reliability_for_priority"]),
        "reliability_threshold": float(raw["reliability_threshold"]),
        "ai_pending_action_ttl_min": int(raw["ai_pending_action_ttl_min"]),
        "break_windows": str(raw["break_windows"]),
        "min_final_slot_min": int(raw["min_final_slot_min"]),
        "campus_tz_offset_minutes": int(raw["campus_tz_offset_minutes"]),
    }


def get_admin_config(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return the admin-visible operational configuration subset."""
    cfg = get_typed_config(conn)
    return {k: cfg[k] for k in sorted(EDITABLE_ADMIN_KEYS)}


def update_admin_config(
    conn: sqlite3.Connection,
    *,
    admin_user_id: int,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Validate, persist, and audit administrative configuration changes."""
    filtered = {k: v for k, v in updates.items() if v is not None and k in EDITABLE_ADMIN_KEYS}
    if not filtered:
        raise ValidationAppError("At least one valid configuration field must be provided.")

    now_iso = utc_now_iso()
    with immediate_transaction(conn):
        current = get_typed_config(conn)
        projected = dict(current)
        projected.update(filtered)

        if projected["max_hold_minutes"] < projected["grace_min"]:
            raise ValidationAppError(
                "max_hold_minutes must be greater than or equal to grace_min.",
                {"grace_min": projected["grace_min"], "max_hold_minutes": projected["max_hold_minutes"]},
            )
        if projected["station_workload_capacity_min"] > projected["prep_workload_capacity_min"]:
            raise ValidationAppError(
                "station_workload_capacity_min cannot exceed prep_workload_capacity_min."
            )

        for key, new_val in filtered.items():
            old_row = conn.execute(
                "SELECT value FROM system_config WHERE key = ?",
                (key,),
            ).fetchone()
            old_str = str(old_row["value"]) if old_row is not None else DEFAULT_CONFIG.get(key)
            new_str = str(new_val)

            conn.execute(
                """
                INSERT INTO system_config (key, value, description, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, new_str, f"Updated by admin {admin_user_id}", now_iso),
            )
            conn.execute(
                """
                INSERT INTO config_audit_logs (config_key, old_value, new_value, changed_by, changed_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (key, old_str, new_str, admin_user_id, now_iso),
            )

    return get_admin_config(conn)
