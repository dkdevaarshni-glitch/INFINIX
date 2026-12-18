"""Administration analytics and operational configuration router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.dependencies import get_db, require_roles
from app.schemas.admin import (
    AdminConfigResponse,
    AdminConfigUpdateRequest,
    AnalyticsSummaryResponse,
    OperationalAnalyticsResponse,
)
from app.security.rbac import AuthenticatedUser
from app.services.analytics_service import get_analytics_summary, get_operational_analytics
from app.services.config_service import get_admin_config, update_admin_config

router = APIRouter(prefix="/admin", tags=["Administration"])


@router.get("/analytics/summary", response_model=AnalyticsSummaryResponse)
def get_admin_analytics_summary(
    _: AuthenticatedUser = Depends(require_roles("ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> AnalyticsSummaryResponse:
    return get_analytics_summary(conn)


@router.get("/analytics/operational", response_model=OperationalAnalyticsResponse)
def get_admin_analytics_operational(
    _: AuthenticatedUser = Depends(require_roles("ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> OperationalAnalyticsResponse:
    return get_operational_analytics(conn)


@router.get("/config", response_model=AdminConfigResponse)
def get_config(
    _: AuthenticatedUser = Depends(require_roles("ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> AdminConfigResponse:
    return AdminConfigResponse(**get_admin_config(conn))


@router.patch("/config", response_model=AdminConfigResponse)
def patch_config(
    payload: AdminConfigUpdateRequest,
    admin: AuthenticatedUser = Depends(require_roles("ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> AdminConfigResponse:
    updated = update_admin_config(
        conn,
        admin_user_id=admin.id,
        updates=payload.model_dump(exclude_none=True),
    )
    return AdminConfigResponse(**updated)
