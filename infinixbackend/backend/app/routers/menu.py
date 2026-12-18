"""Menu router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query

from app.dependencies import get_db, require_roles
from app.schemas.menu import MenuItemResponse
from app.security.rbac import AuthenticatedUser
from app.services.menu_service import list_menu_items

router = APIRouter(prefix="/menu", tags=["Menu"])


@router.get("", response_model=list[MenuItemResponse])
def get_menu(
    q: str | None = Query(default=None, max_length=100),
    _: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF", "KITCHEN", "ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> list[MenuItemResponse]:
    return list_menu_items(conn, query=q)
