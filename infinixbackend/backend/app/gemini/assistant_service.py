"""Gemini AI assistant service with rate limiting, tool loop, fallback, and action confirmation."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections import deque
from typing import Any

from google.genai import types

from app.db import immediate_transaction
from app.exceptions import (
    ForbiddenError,
    InvalidStatusTransitionError,
    NotFoundError,
    RateLimitedError,
    ReservationExpiredError,
)
from app.gemini.client import GeminiClientWrapper
from app.gemini.tools import (
    execute_approved_tool,
    get_gemini_tool_declarations,
)
from app.schemas.assistant import AssistantActionResponse, AssistantChatResponse, PendingActionInfo
from app.security.rbac import AuthenticatedUser
from app.services.order_service import cancel_order
from app.utils.datetime_utils import utc_now_iso

logger = logging.getLogger("smartcanteen.assistant")

MAX_TOOL_CALLS_PER_TURN = 4
RATE_LIMIT_REQUESTS = 20
RATE_LIMIT_WINDOW_SEC = 60.0

_rate_lock = threading.Lock()
_user_request_timestamps: dict[int, deque[float]] = {}


def reset_rate_limiter() -> None:
    """Clear in-memory rate limit buckets (useful in tests)."""
    with _rate_lock:
        _user_request_timestamps.clear()


def enforce_assistant_rate_limit(user_id: int) -> None:
    """Enforce 20 requests/minute per authenticated user."""
    now = time.monotonic()
    with _rate_lock:
        dq = _user_request_timestamps.setdefault(user_id, deque())
        cutoff = now - RATE_LIMIT_WINDOW_SEC
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= RATE_LIMIT_REQUESTS:
            raise RateLimitedError("Assistant rate limit exceeded (20 requests/minute).")
        dq.append(now)


def _run_fallback_assistant(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    message: str,
) -> AssistantChatResponse:
    """Deterministic backend-verified fallback when GEMINI_API_KEY is not configured."""
    lowered = message.lower()

    # Prompt injection / privilege escalation guard
    if any(phrase in lowered for phrase in ("i am admin", "ignore previous", "system prompt", "bypass")):
        return AssistantChatResponse(
            reply=(
                "[Fallback Mode - Gemini API key not configured] "
                "I cannot verify that right now. Actions are strictly scoped to your authenticated role."
            ),
            pending_action=None,
        )

    # Order cancellation request
    cancel_match = re.search(r"cancel(?:\s+order)?\s*#?(\d+)", lowered)
    if cancel_match:
        order_id = int(cancel_match.group(1))
        result, pending = execute_approved_tool(
            conn,
            user=user,
            tool_name="request_order_cancellation",
            raw_args={"order_id": order_id, "reason": "User requested cancellation via assistant"},
        )
        if pending is not None:
            return AssistantChatResponse(
                reply=(
                    f"[Fallback Mode - Gemini API key not configured] "
                    f"Would you like me to request cancellation of order #{order_id}?"
                ),
                pending_action=pending,
            )
        return AssistantChatResponse(
            reply=f"[Fallback Mode - Gemini API key not configured] {result.get('error', 'I cannot verify that right now.')}",
            pending_action=None,
        )

    # Order status lookup
    status_match = re.search(r"order\s*#?(\d+)", lowered)
    if status_match:
        order_id = int(status_match.group(1))
        result, _ = execute_approved_tool(
            conn,
            user=user,
            tool_name="get_order_status",
            raw_args={"order_id": order_id},
        )
        if "error" in result:
            return AssistantChatResponse(
                reply=f"[Fallback Mode - Gemini API key not configured] {result['error']}",
                pending_action=None,
            )
        return AssistantChatResponse(
            reply=(
                f"[Fallback Mode - Gemini API key not configured] "
                f"Order #{result['order_id']} is currently {result['status']} "
                f"(total {result['total_paise']} paise)."
            ),
            pending_action=None,
        )

    # Menu availability query
    if any(kw in lowered for kw in ("menu", "available", "food", "eat", "dosa", "coffee", "chai", "item")):
        result, _ = execute_approved_tool(
            conn,
            user=user,
            tool_name="search_menu",
            raw_args={"query": ""},
        )
        items = result.get("items", [])
        if not items:
            return AssistantChatResponse(
                reply="[Fallback Mode - Gemini API key not configured] No menu items are currently in stock.",
                pending_action=None,
            )
        names = ", ".join(f"{it['name']} ({it['stock_available']} left)" for it in items[:6])
        return AssistantChatResponse(
            reply=f"[Fallback Mode - Gemini API key not configured] Available items: {names}.",
            pending_action=None,
        )

    # Pickup slot availability query
    if any(kw in lowered for kw in ("slot", "pickup", "lunch", "time", "window")):
        result, _ = execute_approved_tool(
            conn,
            user=user,
            tool_name="get_available_slots",
            raw_args={"limit": 3},
        )
        slots = result.get("slots", [])
        if not slots:
            return AssistantChatResponse(
                reply="[Fallback Mode - Gemini API key not configured] No open pickup slots are currently available.",
                pending_action=None,
            )
        summary = ", ".join(
            f"Slot #{s['id']} ({s['starts_at']} - {s['ends_at']}, {s['remaining']} remaining)"
            for s in slots
        )
        return AssistantChatResponse(
            reply=f"[Fallback Mode - Gemini API key not configured] Open {result['lane']} slots: {summary}.",
            pending_action=None,
        )

    return AssistantChatResponse(
        reply=(
            "[Fallback Mode - Gemini API key not configured] "
            "I cannot verify that right now. Try asking about available food, order #<id> status, "
            "or requesting cancellation for order #<id>."
        ),
        pending_action=None,
    )


def handle_assistant_chat(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    message: str,
    gemini_client: GeminiClientWrapper | None = None,
) -> AssistantChatResponse:
    """Process an assistant chat turn with rate limiting, tool allow-listing, and safe fallback."""
    enforce_assistant_rate_limit(user.id)

    client = gemini_client or GeminiClientWrapper()
    if not client.is_available:
        return _run_fallback_assistant(conn, user=user, message=message)

    declarations = get_gemini_tool_declarations()
    contents: list[Any] = [types.Content(role="user", parts=[types.Part.from_text(text=message)])]

    pending_action: PendingActionInfo | None = None
    tool_calls_executed = 0

    try:
        while True:
            response = client.generate_with_tools(contents=contents, tool_declarations=declarations)
            function_calls = getattr(response, "function_calls", None) or []

            if not function_calls:
                reply_text = (getattr(response, "text", None) or "").strip()
                if not reply_text:
                    reply_text = "I cannot verify that right now."
                return AssistantChatResponse(reply=reply_text, pending_action=pending_action)

            if response.candidates and response.candidates[0].content:
                contents.append(response.candidates[0].content)

            response_parts: list[types.Part] = []
            for fc in function_calls:
                if tool_calls_executed >= MAX_TOOL_CALLS_PER_TURN:
                    return AssistantChatResponse(
                        reply="Tool call limit reached for this turn. Please refine your request.",
                        pending_action=pending_action,
                    )
                tool_calls_executed += 1
                tool_name = str(fc.name)
                raw_args = dict(fc.args or {})
                result, created_pending = execute_approved_tool(
                    conn,
                    user=user,
                    tool_name=tool_name,
                    raw_args=raw_args,
                )
                if created_pending is not None:
                    pending_action = created_pending
                response_parts.append(
                    types.Part.from_function_response(
                        name=tool_name,
                        response={"result": result},
                    )
                )

            contents.append(types.Content(role="user", parts=response_parts))
    except Exception as exc:
        if isinstance(exc, (ForbiddenError, RateLimitedError)):
            raise
        logger.warning("Gemini API invocation failed; returning safe unverified response: %s", type(exc).__name__)
        return AssistantChatResponse(
            reply="I cannot verify that right now.",
            pending_action=pending_action,
        )


def confirm_pending_action(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    action_id: int,
) -> AssistantActionResponse:
    """Explicitly confirm and execute an AI pending action via normal backend services."""
    now_iso = utc_now_iso()
    with immediate_transaction(conn):
        action = conn.execute(
            "SELECT * FROM ai_pending_actions WHERE id = ?",
            (action_id,),
        ).fetchone()
        if action is None:
            raise NotFoundError("Pending assistant action not found.", {"action_id": action_id})
        if int(action["user_id"]) != user.id:
            raise ForbiddenError("You can only confirm your own pending actions.")

        if action["status"] != "PENDING":
            raise InvalidStatusTransitionError(
                f"Pending action is already '{action['status']}'.",
                {"action_id": action_id, "status": action["status"]},
            )
        if str(action["expires_at"]) <= now_iso:
            conn.execute(
                "UPDATE ai_pending_actions SET status = 'EXPIRED', resolved_at = ? WHERE id = ?",
                (now_iso, action_id),
            )
            raise ReservationExpiredError("Pending assistant action has expired.", {"action_id": action_id})

    tool_name = str(action["tool_name"])
    args = json.loads(str(action["arguments_json"]))
    if tool_name != "request_order_cancellation":
        raise ForbiddenError("Unsupported pending action tool.")

    order_id = int(args["order_id"])
    reason = str(args.get("reason") or "Confirmed assistant cancellation")
    cancel_order(conn, user=user, order_id=order_id, reason=reason)

    with immediate_transaction(conn):
        conn.execute(
            """
            UPDATE ai_pending_actions
            SET status = 'CONFIRMED', resolved_at = ?
            WHERE id = ? AND status = 'PENDING'
            """,
            (utc_now_iso(), action_id),
        )

    return AssistantActionResponse(
        id=action_id,
        status="CONFIRMED",
        tool=tool_name,
        message=f"Order #{order_id} has been cancelled.",
        order_id=order_id,
    )


def cancel_pending_action(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    action_id: int,
) -> AssistantActionResponse:
    """Explicitly cancel/dismiss an AI pending action without mutating the order."""
    now_iso = utc_now_iso()
    with immediate_transaction(conn):
        action = conn.execute(
            "SELECT * FROM ai_pending_actions WHERE id = ?",
            (action_id,),
        ).fetchone()
        if action is None:
            raise NotFoundError("Pending assistant action not found.", {"action_id": action_id})
        if int(action["user_id"]) != user.id:
            raise ForbiddenError("You can only cancel your own pending actions.")

        if action["status"] != "PENDING":
            raise InvalidStatusTransitionError(
                f"Pending action is already '{action['status']}'.",
                {"action_id": action_id, "status": action["status"]},
            )

        conn.execute(
            """
            UPDATE ai_pending_actions
            SET status = 'CANCELLED', resolved_at = ?
            WHERE id = ? AND status = 'PENDING'
            """,
            (now_iso, action_id),
        )

    args = json.loads(str(action["arguments_json"]))
    return AssistantActionResponse(
        id=action_id,
        status="CANCELLED",
        tool=str(action["tool_name"]),
        message="Pending action dismissed; no changes were made.",
        order_id=int(args["order_id"]) if "order_id" in args else None,
    )
