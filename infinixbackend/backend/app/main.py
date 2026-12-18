"""SmartCanteen FastAPI application entrypoint."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import ensure_schema, get_connection
from app.exceptions import register_exception_handlers
from app.middleware import RequestIDMiddleware
from app.routers import (
    admin,
    assistant,
    auth,
    kitchen,
    menu,
    notifications,
    orders,
    payments,
    rescue,
    slots,
)
from app.services.scheduler_service import start_scheduler, stop_scheduler
from app.services.slot_service import generate_today_slots

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    ensure_schema(settings.resolved_db_path)
    conn = get_connection(settings.resolved_db_path)
    try:
        generate_today_slots(conn)
    finally:
        conn.close()
    if settings.SCHEDULER_ENABLED:
        start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


def create_app() -> FastAPI:
    """Create and configure the SmartCanteen FastAPI application."""
    settings = get_settings()

    application = FastAPI(
        title="SmartCanteen Backend API",
        version="1.0.0",
        description="Campus Canteen Pre-Ordering with Smart Pickup Slots, BITA, Kitchen Ops, Food Rescue & AI Assistant",
        lifespan=lifespan,
    )

    application.add_middleware(RequestIDMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )

    register_exception_handlers(application)

    api_prefix = "/api/v1"
    application.include_router(auth.router, prefix=api_prefix)
    application.include_router(menu.router, prefix=api_prefix)
    application.include_router(orders.router, prefix=api_prefix)
    application.include_router(slots.router, prefix=api_prefix)
    application.include_router(payments.router, prefix=api_prefix)
    application.include_router(kitchen.router, prefix=api_prefix)
    application.include_router(rescue.router, prefix=api_prefix)
    application.include_router(assistant.router, prefix=api_prefix)
    application.include_router(notifications.router, prefix=api_prefix)
    application.include_router(admin.router, prefix=api_prefix)

    @application.get("/health", tags=["Health"])
    def health_check() -> dict[str, str]:
        return {"status": "ok", "service": "smartcanteen_backend"}

    return application


app = create_app()
