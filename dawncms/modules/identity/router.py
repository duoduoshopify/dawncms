"""Identity, Auth, RBAC, and API Key REST endpoints."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.core.security.csrf import get_or_create_csrf_token
from dawncms.core.security.rate_limit import get_client_ip
from dawncms.modules.identity.models import ApiKey, AuditLog, User
from dawncms.modules.identity.rbac import AuthPrincipal, build_user_out_dict, require_auth, require_perm
from dawncms.modules.identity.schemas import (
    ApiKeyCreateIn,
    ApiKeyOut,
    LoginIn,
    PasswordChangeIn,
    UserCreateIn,
    UserOut,
)
from dawncms.modules.identity.service import IdentityService, verify_totp

router = APIRouter(tags=["identity"])


@router.post("/api/v1/auth/login", response_model=UserOut)
async def api_login(
    body: LoginIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    ip = get_client_ip(request, container.settings.trusted_proxy_set)
    ua = request.headers.get("user-agent", "")
    svc = IdentityService(db, container.settings)

    if await container.rate_limiter.is_blocked("admin_login", ip, limit=5):
        await svc.log_audit("auth.login", actor_name=body.username, ip=ip, user_agent=ua, ok=False, detail="rate_limited")
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again later.")

    ok, msg, user = await svc.authenticate_user(body.username, body.password)
    if not ok or not user:
        await container.rate_limiter.check_and_hit("admin_login", ip, limit=5, window_seconds=900)
        await svc.log_audit("auth.login", actor_name=body.username, ip=ip, user_agent=ua, ok=False, detail=msg)
        raise HTTPException(status_code=401, detail="Invalid username or password")

    if user.totp_enabled:
        if not body.totp_code or not verify_totp(user.totp_secret, body.totp_code):
            await container.rate_limiter.check_and_hit("admin_login", ip, limit=5, window_seconds=900)
            raise HTTPException(status_code=401, detail="TOTP verification required or invalid")

    await container.rate_limiter.reset("admin_login", ip)
    days = container.settings.session_remember_days if body.remember else container.settings.session_days
    request.session.clear()
    request.session["user_id"] = user.id
    request.session["user_pv"] = user.password_version
    request.session["user_exp"] = int(time.time()) + days * 86400
    get_or_create_csrf_token(request)

    await svc.log_audit("auth.login", actor_id=user.id, actor_name=user.username, ip=ip, user_agent=ua, ok=True)
    return UserOut(**build_user_out_dict(user))


@router.post("/api/v1/auth/logout")
async def api_logout(request: Request):
    request.session.clear()
    return {"ok": True}


@router.get("/api/v1/auth/me", response_model=UserOut)
async def api_me(principal: AuthPrincipal = Depends(require_auth)):
    return UserOut(**build_user_out_dict(principal.user))


@router.post("/api/v1/auth/change-password")
async def api_change_password(
    body: PasswordChangeIn,
    request: Request,
    principal: AuthPrincipal = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = IdentityService(db, container.settings)
    ok, msg, new_pv = await svc.change_password(principal.user.id, body.old_password, body.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    if principal.auth_via == "session":
        request.session["user_pv"] = new_pv
    return {"ok": True, "message": msg}


@router.get("/api/v1/admin/users", response_model=list[UserOut])
async def list_users(
    _principal: AuthPrincipal = Depends(require_perm("user:manage")),
    db: AsyncSession = Depends(get_db),
):
    users = (await db.execute(select(User).order_by(User.id.asc()))).scalars().all()
    return [UserOut(**build_user_out_dict(u)) for u in users]


@router.post("/api/v1/admin/users", response_model=UserOut, status_code=201)
async def create_user(
    body: UserCreateIn,
    _principal: AuthPrincipal = Depends(require_perm("user:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = IdentityService(db, container.settings)
    try:
        user = await svc.create_user(
            body.username, body.password, email=body.email, display_name=body.display_name, role=body.role
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return UserOut(**build_user_out_dict(user))


@router.get("/api/v1/admin/api-keys", response_model=list[ApiKeyOut])
async def list_api_keys(
    principal: AuthPrincipal = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(select(ApiKey).where(ApiKey.user_id == principal.user.id).order_by(ApiKey.id.desc()))
    ).scalars().all()
    return [ApiKeyOut.model_validate(r) for r in rows]


@router.post("/api/v1/admin/api-keys", response_model=ApiKeyOut, status_code=201)
async def create_api_key(
    body: ApiKeyCreateIn,
    principal: AuthPrincipal = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = IdentityService(db, container.settings)
    rec, secret = await svc.create_api_key(principal.user.id, body.name, body.scopes)
    out = ApiKeyOut.model_validate(rec)
    out.secret = secret
    return out


@router.get("/api/v1/admin/audit-logs")
async def list_audit_logs(
    limit: int = 50,
    _principal: AuthPrincipal = Depends(require_perm("audit:read")),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 200)))).scalars().all()
    return [
        {
            "id": r.id,
            "actor_name": r.actor_name,
            "action": r.action,
            "target": r.target,
            "ip": r.ip,
            "ok": r.ok,
            "detail": r.detail,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]
