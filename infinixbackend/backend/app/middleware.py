"""Request ID context and HTTP middleware."""

from __future__ import annotations

import contextvars
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="r_unknown")


def get_request_id(request: Request | None = None) -> str:
    """Return the active request ID from request state or context var."""
    if request is not None and hasattr(request.state, "request_id"):
        return str(request.state.request_id)
    return request_id_ctx.get()


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Attach a unique request_id to every request and response."""

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = request.headers.get("X-Request-ID", "").strip()
        if incoming and len(incoming) <= 64 and incoming.replace("_", "").replace("-", "").isalnum():
            req_id = incoming
        else:
            req_id = f"r_{uuid.uuid4().hex[:12]}"

        request.state.request_id = req_id
        token = request_id_ctx.set(req_id)
        try:
            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)
        response.headers["X-Request-ID"] = req_id
        return response
