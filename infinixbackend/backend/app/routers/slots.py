"""Pickup slots router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query

from app.dependencies import get_db, require_roles
from app.schemas.slots import SlotResponse
from app.security.rbac import AuthenticatedUser
from app.services.slot_service import list_slots

router = APIRouter(prefix="/slots", tags=["Pickup Slots"])


@router.get("", response_model=list[SlotResponse])
def get_slots(
    lane: str = Query(..., description="Service lane: STUDENT or STAFF"),
    _: AuthenticatedUser = Depends(require_roles("STUDENT", "STAFF", "KITCHEN", "ADMIN")),
    conn: sqlite3.Connection = Depends(get_db),
) -> list[SlotResponse]:
    return list_slots(conn, lane=lane)
