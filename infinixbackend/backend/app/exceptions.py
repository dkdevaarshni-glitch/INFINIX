"""Domain exceptions and global FastAPI exception handlers."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.middleware import get_request_id
from app.utils.response import build_error_payload

logger = logging.getLogger("smartcanteen.errors")


class AppError(Exception):
    """Base application error mapped directly to the shared error contract."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


class UnauthorizedError(AppError):
    def __init__(self, message: str = "Authentication required.", details: dict[str, Any] | None = None):
        super().__init__("UNAUTHORIZED", message, status.HTTP_401_UNAUTHORIZED, details)


class ForbiddenError(AppError):
    def __init__(self, message: str = "You do not have permission for this action.", details: dict[str, Any] | None = None):
        super().__init__("FORBIDDEN", message, status.HTTP_403_FORBIDDEN, details)


class ValidationAppError(AppError):
    def __init__(self, message: str = "Validation failed.", details: dict[str, Any] | None = None):
        super().__init__("VALIDATION_ERROR", message, 422, details)


class NotFoundError(AppError):
    def __init__(self, message: str = "Resource not found.", details: dict[str, Any] | None = None):
        super().__init__("NOT_FOUND", message, status.HTTP_404_NOT_FOUND, details)


class SlotFullError(AppError):
    def __init__(self, message: str = "The selected pickup slot is full.", details: dict[str, Any] | None = None):
        super().__init__("SLOT_FULL", message, status.HTTP_409_CONFLICT, details)


class OutOfStockError(AppError):
    def __init__(self, message: str = "One or more requested items are out of stock.", details: dict[str, Any] | None = None):
        super().__init__("OUT_OF_STOCK", message, status.HTTP_409_CONFLICT, details)


class OfferTakenError(AppError):
    def __init__(self, message: str = "This rescue offer has already been claimed.", details: dict[str, Any] | None = None):
        super().__init__("OFFER_TAKEN", message, status.HTTP_409_CONFLICT, details)


class OfferExpiredError(AppError):
    def __init__(self, message: str = "This rescue offer has expired or is no longer safe to serve.", details: dict[str, Any] | None = None):
        super().__init__("OFFER_EXPIRED", message, status.HTTP_409_CONFLICT, details)


class ReservationExpiredError(AppError):
    def __init__(self, message: str = "The slot reservation has expired.", details: dict[str, Any] | None = None):
        super().__init__("RESERVATION_EXPIRED", message, status.HTTP_409_CONFLICT, details)


class InvalidStatusTransitionError(AppError):
    def __init__(self, message: str = "Invalid status transition.", details: dict[str, Any] | None = None):
        super().__init__("INVALID_STATUS_TRANSITION", message, status.HTTP_409_CONFLICT, details)


class IdempotencyConflictError(AppError):
    def __init__(self, message: str = "Idempotency-Key reused with a different request payload.", details: dict[str, Any] | None = None):
        super().__init__("IDEMPOTENCY_CONFLICT", message, status.HTTP_409_CONFLICT, details)


class RateLimitedError(AppError):
    def __init__(self, message: str = "Rate limit exceeded. Please try again later.", details: dict[str, Any] | None = None):
        super().__init__("RATE_LIMITED", message, status.HTTP_429_TOO_MANY_REQUESTS, details)


class InvalidSlotConfigError(AppError):
    def __init__(self, message: str = "Invalid slot generation configuration.", details: dict[str, Any] | None = None):
        super().__init__("INVALID_SLOT_CONFIG", message, 422, details)


class ReliabilityRestrictionError(AppError):
    def __init__(self, message: str = "Order violates low-reliability booking policy.", details: dict[str, Any] | None = None):
        super().__init__("RELIABILITY_RESTRICTION", message, status.HTTP_403_FORBIDDEN, details)


class TimetableInfeasibleError(AppError):
    def __init__(self, message: str = "Pickup slot is infeasible for the user's break timetable.", details: dict[str, Any] | None = None):
        super().__init__("TIMETABLE_INFEASIBLE", message, 422, details)


def _error_response(
    request: Request,
    code: str,
    message: str,
    status_code: int,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    req_id = get_request_id(request)
    payload = build_error_payload(code=code, message=message, request_id=req_id, details=details)
    return JSONResponse(status_code=status_code, content=payload, headers={"X-Request-ID": req_id})


def register_exception_handlers(app: FastAPI) -> None:
    """Register global exception handlers enforcing the standard error schema."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return _error_response(request, exc.code, exc.message, exc.status_code, exc.details)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": [str(part) for part in err.get("loc", [])],
                "msg": str(err.get("msg", "Invalid input")),
                "type": str(err.get("type", "validation_error")),
            }
            for err in exc.errors()
        ]
        return _error_response(
            request,
            "VALIDATION_ERROR",
            "Request validation failed.",
            422,
            {"errors": sanitized_errors},
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        code_map = {
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            409: "INVALID_STATUS_TRANSITION",
            422: "VALIDATION_ERROR",
            429: "RATE_LIMITED",
        }
        code = code_map.get(exc.status_code, "INTERNAL_ERROR" if exc.status_code >= 500 else "VALIDATION_ERROR")
        message = str(exc.detail) if exc.status_code < 500 else "An internal error occurred."
        return _error_response(request, code, message, exc.status_code)

    @app.exception_handler(sqlite3.Error)
    async def handle_sqlite_error(request: Request, exc: sqlite3.Error) -> JSONResponse:
        logger.exception("SQLite error [request_id=%s]", get_request_id(request))
        return _error_response(
            request,
            "INTERNAL_ERROR",
            "A database error occurred while processing the request.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error [request_id=%s]", get_request_id(request))
        return _error_response(
            request,
            "INTERNAL_ERROR",
            "An unexpected internal error occurred.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
