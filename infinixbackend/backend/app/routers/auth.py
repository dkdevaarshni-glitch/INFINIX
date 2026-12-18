"""Authentication router."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.dependencies import get_db
from app.schemas.auth import LoginRequest, LoginResponse
from app.services.auth_service import login_user

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, conn: sqlite3.Connection = Depends(get_db)) -> LoginResponse:
    return login_user(conn, email=payload.email, password=payload.password)
