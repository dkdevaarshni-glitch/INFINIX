"""Authentication and RBAC tests."""

from __future__ import annotations

from datetime import timedelta

import jwt
from fastapi.testclient import TestClient

from app.config import get_settings
from app.utils.datetime_utils import utc_now


def test_valid_login(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "student01@demo.local", "password": "demo123"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "access_token" in body and len(body["access_token"]) > 20
    assert body["role"] == "STUDENT"
    assert body["user"]["email"] == "student01@demo.local"
    assert "password_hash" not in body["user"]


def test_invalid_password_returns_401(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "student01@demo.local", "password": "wrong-password"},
    )
    assert resp.status_code == 401
    err = resp.json()["error"]
    assert err["code"] == "UNAUTHORIZED"
    assert err["request_id"].startswith("r_")


def test_inactive_account_rejected(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@demo.local", "password": "demo123"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"


def test_missing_jwt_returns_401(client: TestClient) -> None:
    resp = client.get("/api/v1/menu")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"


def test_expired_jwt_returns_401(client: TestClient, test_db_path) -> None:
    settings = get_settings()
    expired_time = int((utc_now() - timedelta(minutes=5)).timestamp())
    token = jwt.encode(
        {
            "sub": "1",
            "user_id": 1,
            "role": "STUDENT",
            "iat": expired_time - 60,
            "exp": expired_time,
        },
        settings.SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    resp = client.get("/api/v1/menu", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"


def test_rbac_enforcement(client: TestClient, auth_headers) -> None:
    student_hdrs = auth_headers("student01@demo.local")
    kitchen_hdrs = auth_headers("kitchen01@demo.local")
    admin_hdrs = auth_headers("admin01@demo.local")

    # Student accessing kitchen board -> 403
    r1 = client.get("/api/v1/kitchen/board", headers=student_hdrs)
    assert r1.status_code == 403
    assert r1.json()["error"]["code"] == "FORBIDDEN"

    # Kitchen user accessing admin config -> 403
    r2 = client.get("/api/v1/admin/config", headers=kitchen_hdrs)
    assert r2.status_code == 403
    assert r2.json()["error"]["code"] == "FORBIDDEN"

    # Admin accessing admin endpoints -> 200
    r3 = client.get("/api/v1/admin/config", headers=admin_hdrs)
    assert r3.status_code == 200
    r4 = client.get("/api/v1/admin/analytics/summary", headers=admin_hdrs)
    assert r4.status_code == 200
