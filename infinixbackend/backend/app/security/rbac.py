"""Role-based access control helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fastapi import Depends

from app.exceptions import ForbiddenError

VALID_ROLES = frozenset({"STUDENT", "STAFF", "KITCHEN", "ADMIN"})


@dataclass(frozen=True)
class AuthenticatedUser:
    """Authenticated user context injected from verified JWT and DB lookup."""

    id: int
    name: str
    email: str
    role: str
    is_active: bool
    reliability_score: float


def build_role_checker(
    get_current_user_dep: Callable[..., AuthenticatedUser],
    *allowed_roles: str,
):
    """Return a FastAPI dependency enforcing membership in allowed_roles."""
    allowed = frozenset(allowed_roles)

    def _check_role(user: AuthenticatedUser = Depends(get_current_user_dep)) -> AuthenticatedUser:
        if user.role not in allowed:
            raise ForbiddenError("You do not have the required role to access this resource.")
        return user

    return _check_role
