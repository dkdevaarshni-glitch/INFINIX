"""
Copy-ready Python / FastAPI integration patterns using actual `database/db_helpers.py` functions.
These examples are syntax-checked and runnable via `integration_smoke_test.py`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Iterator

# Ensure database/ is importable from backend package
DB_DIR = Path(__file__).resolve().parents[1]
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (  # noqa: E402
    SmartCanteenDBError,
    backup_database,
    cancel_order,
    claim_rescue_offer,
    collect_order,
    confirm_and_execute_ai_action,
    confirm_payment,
    create_ai_pending_action,
    create_order,
    get_admin_analytics,
    get_available_slots,
    get_conn,
    get_menu_items,
    get_order,
    get_user_by_email,
    init_db,
    managed_conn,
    reserve_pickup_slot,
    update_last_login,
    update_order_status,
    validate_schema_version,
    verify_password,
)


def startup_initialize_database(db_path: str | None = None) -> Path:
    """
    Safe startup initialization & migration procedure.
    Respects SMARTCANTEEN_DB_PATH or DB_PATH env vars when db_path is None.
    """
    resolved = init_db(db_path=db_path or os.environ.get("SMARTCANTEEN_DB_PATH"), reset=False)
    with managed_conn(resolved) as conn:
        validate_schema_version(conn)
    return resolved


def fastapi_db_dependency() -> Iterator[Any]:
    """Per-request FastAPI dependency (`Depends(fastapi_db_dependency)`)."""
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


def map_db_error_to_http(exc: SmartCanteenDBError, request_id: str = "r_1") -> tuple[int, dict[str, Any]]:
    """Map SmartCanteenDBError to HTTP status code + standard /api/v1 error body."""
    status_map = {
        "UNAUTHORIZED": 401,
        "FORBIDDEN": 403,
        "RELIABILITY_RESTRICTION": 403,
        "ORDER_NOT_FOUND": 404,
        "INVALID_QR_TOKEN": 400,
        "PAYMENT_FAILED": 402,
        "SLOT_FULL": 409,
        "OUT_OF_STOCK": 409,
        "OFFER_TAKEN": 409,
        "WORKLOAD_LIMIT_EXCEEDED": 409,
        "INVALID_ORDER_STATUS": 409,
        "IDEMPOTENCY_CONFLICT": 409,
        "OFFER_EXPIRED": 410,
        "RESERVATION_EXPIRED": 410,
        "VALIDATION_ERROR": 422,
        "TIMETABLE_INFEASIBLE": 422,
        "INVALID_SLOT_CONFIG": 422,
        "RATE_LIMITED": 429,
    }
    return status_map.get(exc.code, 400), exc.to_api_error(request_id=request_id)


def example_login_flow(db_path: str | Path, email: str, password: str) -> dict[str, Any]:
    with managed_conn(db_path) as conn:
        user = get_user_by_email(conn, email, include_password_hash=True)
        if user is None or not verify_password(password, user["password_hash"]):
            raise SmartCanteenDBError("UNAUTHORIZED", "Invalid email or password.")
        if int(user["is_active"]) != 1:
            raise SmartCanteenDBError("FORBIDDEN", "Account is inactive.")
        update_last_login(conn, int(user["id"]))
        return {
            "id": user["id"],
            "email": user["email"],
            "name": user["name"],
            "role": user["role"],
            "reliability_score": user["reliability_score"],
        }


def example_full_order_checkout_flow(
    db_path: str | Path,
    student_id: int,
    kitchen_id: int,
    service_date: str,
) -> dict[str, Any]:
    with managed_conn(db_path) as conn:
        menu = get_menu_items(conn, only_available=True)
        first_item = menu[0]
        slots = get_available_slots(conn, service_date=service_date, lane="STUDENT")
        chosen_slot = slots[-1]

        order = create_order(
            conn,
            user_id=student_id,
            lane="STUDENT",
            items=[{"menu_item_id": int(first_item["id"]), "qty": 1}],
            idempotency_key=f"ex-ord-{student_id}-{chosen_slot['id']}",
        )
        hold = reserve_pickup_slot(
            conn,
            order_id=order["order_id"],
            user_id=student_id,
            slot_id=int(chosen_slot["id"]),
            idempotency_key=f"ex-slot-{order['order_id']}",
        )
        receipt = confirm_payment(
            conn,
            order_id=order["order_id"],
            user_id=student_id,
            idempotency_key=f"ex-pay-{order['order_id']}",
        )
        update_order_status(conn, order["order_id"], "PREPARING", kitchen_id, "Prep started")
        update_order_status(conn, order["order_id"], "READY", kitchen_id, "Ready at counter")
        collected = collect_order(conn, order["order_id"], receipt["qr_secret"], kitchen_id)
        detail = get_order(conn, order["order_id"], user_id=student_id)
        return {
            "order": order,
            "hold": hold,
            "token_no": receipt["token_no"],
            "collected": collected,
            "final_status": detail["status"],
        }


def example_ai_cancel_flow(db_path: str | Path, student_id: int, order_id: int) -> dict[str, Any]:
    with managed_conn(db_path) as conn:
        pending = create_ai_pending_action(
            conn,
            user_id=student_id,
            tool="cancel_order",
            args_dict={"order_id": order_id, "reason": "Confirmed via Gemini assistant"},
        )

        def executor(c: Any, uid: int, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
            if tool_name != "cancel_order":
                raise SmartCanteenDBError("VALIDATION_ERROR", f"Unsupported tool: {tool_name}")
            return cancel_order(c, int(args["order_id"]), uid, str(args.get("reason", "AI cancel")))

        return confirm_and_execute_ai_action(conn, pending["pending_action_id"], student_id, executor)


def example_safe_backup(db_path: str | Path, backup_path: str | Path) -> dict[str, Any]:
    return backup_database(db_path=db_path, backup_path=backup_path, checkpoint_wal=True)
