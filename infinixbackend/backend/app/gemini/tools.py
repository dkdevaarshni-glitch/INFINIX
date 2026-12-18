"""Allow-listed Gemini tool schemas and secure service-backed tool executor."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from typing import Any

from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from app.db import immediate_transaction
from app.exceptions import AppError, ForbiddenError, InvalidStatusTransitionError, NotFoundError, ValidationAppError
from app.schemas.assistant import PendingActionInfo
from app.security.rbac import AuthenticatedUser
from app.services.config_service import get_typed_config
from app.services.menu_service import check_item_availability, list_menu_items
from app.services.order_service import get_order_detail
from app.services.slot_service import list_slots
from app.utils.datetime_utils import to_utc_iso, utc_now

ALLOWED_TOOLS = frozenset(
    {
        "search_menu",
        "check_item_availability",
        "get_order_status",
        "get_available_slots",
        "request_order_cancellation",
    }
)


class SearchMenuArgs(BaseModel):
    query: str = Field(default="", max_length=100)


class CheckItemAvailabilityArgs(BaseModel):
    item_id: int = Field(..., gt=0)
    qty: int = Field(..., gt=0, le=50)


class GetOrderStatusArgs(BaseModel):
    order_id: int = Field(..., gt=0)


class GetAvailableSlotsArgs(BaseModel):
    limit: int = Field(default=6, ge=1, le=20)


class RequestOrderCancellationArgs(BaseModel):
    order_id: int = Field(..., gt=0)
    reason: str = Field(default="Requested via assistant", min_length=1, max_length=250)


def get_gemini_tool_declarations() -> list[types.FunctionDeclaration]:
    """Return Gemini function declarations (never exposing user_id)."""
    return [
        types.FunctionDeclaration(
            name="search_menu",
            description="Search available canteen menu items by keyword or category.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search keyword or empty string to list available items.",
                    }
                },
                "required": ["query"],
            },
        ),
        types.FunctionDeclaration(
            name="check_item_availability",
            description="Check whether a specific menu item has enough stock for the requested quantity.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "item_id": {"type": "integer", "description": "Menu item ID"},
                    "qty": {"type": "integer", "description": "Requested quantity"},
                },
                "required": ["item_id", "qty"],
            },
        ),
        types.FunctionDeclaration(
            name="get_order_status",
            description="Get current status, slot, and payment details for an order owned by the user.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "description": "Order ID"}
                },
                "required": ["order_id"],
            },
        ),
        types.FunctionDeclaration(
            name="get_available_slots",
            description="List upcoming open pickup slots for the authenticated user's service lane.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of slots to return"}
                },
            },
        ),
        types.FunctionDeclaration(
            name="request_order_cancellation",
            description=(
                "Create a pending cancellation request for an order owned by the user. "
                "Requires explicit user confirmation before the order is cancelled."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "description": "Order ID to cancel"},
                    "reason": {"type": "string", "description": "Cancellation reason"},
                },
                "required": ["order_id", "reason"],
            },
        ),
    ]


def execute_approved_tool(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    tool_name: str,
    raw_args: dict[str, Any],
) -> tuple[dict[str, Any], PendingActionInfo | None]:
    """Validate tool name and arguments, inject JWT user, and execute via backend services."""
    if tool_name not in ALLOWED_TOOLS:
        raise ForbiddenError(f"Tool '{tool_name}' is not allow-listed.")

    # Reject any injected user_id attempt explicitly
    if "user_id" in raw_args:
        raise ValidationAppError("Tool arguments must not specify user_id.")

    try:
        if tool_name == "search_menu":
            args = SearchMenuArgs(**raw_args)
            items = list_menu_items(conn, query=args.query, only_available=True)
            return {
                "items": [
                    {
                        "id": it.id,
                        "name": it.name,
                        "category": it.category,
                        "price_paise": it.price_paise,
                        "stock_available": it.stock_available,
                    }
                    for it in items
                ]
            }, None

        if tool_name == "check_item_availability":
            args = CheckItemAvailabilityArgs(**raw_args)
            try:
                result = check_item_availability(conn, item_id=args.item_id, qty=args.qty)
                return result, None
            except NotFoundError as exc:
                return {"error": exc.message}, None

        if tool_name == "get_order_status":
            args = GetOrderStatusArgs(**raw_args)
            try:
                detail = get_order_detail(conn, user=user, order_id=args.order_id)
                return {
                    "order_id": detail.id,
                    "status": detail.status,
                    "total_paise": detail.total_paise,
                    "slot": detail.slot.model_dump() if detail.slot else None,
                    "token": detail.token.model_dump() if detail.token else None,
                    "payment_status": detail.payment.status if detail.payment else None,
                }, None
            except (NotFoundError, ForbiddenError) as exc:
                return {"error": exc.message}, None

        if tool_name == "get_available_slots":
            args = GetAvailableSlotsArgs(**raw_args)
            lane = "STAFF" if user.role == "STAFF" else "STUDENT"
            slots = list_slots(conn, lane=lane)[: args.limit]
            return {
                "lane": lane,
                "slots": [s.model_dump() for s in slots],
            }, None

        if tool_name == "request_order_cancellation":
            args = RequestOrderCancellationArgs(**raw_args)
            try:
                detail = get_order_detail(conn, user=user, order_id=args.order_id)
            except (NotFoundError, ForbiddenError) as exc:
                return {"error": exc.message}, None

            if detail.status not in ("PLACED", "SLOT_HELD", "CONFIRMED"):
                return {
                    "error": f"Order #{args.order_id} is in status '{detail.status}' and cannot be cancelled."
                }, None

            cfg = get_typed_config(conn)
            now = utc_now()
            now_iso = to_utc_iso(now)
            expires_iso = to_utc_iso(now + timedelta(minutes=int(cfg["ai_pending_action_ttl_min"])))
            summary = f"Request cancellation of order #{args.order_id}"

            with immediate_transaction(conn):
                cur = conn.execute(
                    """
                    INSERT INTO ai_pending_actions (
                        user_id, tool_name, arguments_json, summary, status, expires_at, created_at
                    ) VALUES (?, 'request_order_cancellation', ?, ?, 'PENDING', ?, ?)
                    """,
                    (
                        user.id,
                        json.dumps({"order_id": args.order_id, "reason": args.reason}),
                        summary,
                        expires_iso,
                        now_iso,
                    ),
                )
                action_id = int(cur.lastrowid)

            pending = PendingActionInfo(
                id=action_id,
                tool="request_order_cancellation",
                summary=summary,
            )
            return {
                "pending_action_created": True,
                "action_id": action_id,
                "summary": summary,
                "requires_confirmation": True,
            }, pending

    except ValidationError as exc:
        raise ValidationAppError("Invalid tool arguments.", {"errors": exc.errors()}) from exc
    except AppError:
        raise

    raise ForbiddenError("Unsupported tool.")
