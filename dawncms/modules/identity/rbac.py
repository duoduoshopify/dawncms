"""FastAPI auth & RBAC dependencies (supports both Session Cookie and Bearer API Key)."""

from __future__ import annotations

import time
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.identity.models import User
from dawncms.modules.identity.service import IdentityService, has_permission, permissions_for_role


@dataclass(slots=True)
class AuthPrincipal:
    user: User
    auth_via: str  # "session" | "api_key"
    scopes: set[str] | None = None

    def can(self, perm: str) -> bool:
        if not has_permission(self.user.role, perm):
            return False
        if self.scopes is not None:
            return "*" in self.scopes or perm in self.scopes
        return True


async def get_optional_principal(
    request: Request,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
) -> AuthPrincipal | None:
    # 1. Bearer API Key (for Headless / Pro SPA / Automation)
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        svc = IdentityService(db, container.settings)
        verified = await svc.verify_api_key(token)
        if verified:
            user, scopes = verified
            return AuthPrincipal(user=user, auth_via="api_key", scopes=scopes)
        return None

    # 2. Signed Session Cookie
    session = request.session
    user_id = session.get("user_id")
    if not user_id:
        return None
    exp = session.get("user_exp", 0)
    if exp and int(time.time()) > int(exp):
        session.clear()
        return None
    user = await db.get(User, int(user_id))
    if not user or not user.is_active or user.password_version != session.get("user_pv"):
        session.clear()
        return None
    return AuthPrincipal(user=user, auth_via="session")


async def require_auth(principal: AuthPrincipal | None = Depends(get_optional_principal)) -> AuthPrincipal:
    if not principal:
        raise HTTPException(status_code=401, detail="Authentication required")
    return principal


def require_perm(perm: str):
    async def _checker(principal: AuthPrincipal = Depends(require_auth)) -> AuthPrincipal:
        if not principal.can(perm):
            raise HTTPException(status_code=403, detail=f"Missing permission: {perm}")
        return principal

    return _checker


def build_user_out_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "is_active": user.is_active,
        "is_initial_password": user.is_initial_password,
        "totp_enabled": user.totp_enabled,
        "permissions": sorted(permissions_for_role(user.role)),
        "last_login_at": user.last_login_at,
    }
