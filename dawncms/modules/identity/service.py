"""IdentityService: authentication, Argon2id rehash, TOTP, RBAC, API keys, audit logs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.config import Settings
from dawncms.core.security.password import hash_password, verify_password
from dawncms.modules.identity.models import ROLE_PERMISSIONS, ApiKey, AuditLog, Member, User


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def permissions_for_role(role: str) -> set[str]:
    return set(ROLE_PERMISSIONS.get(role, set()))


def has_permission(role: str, perm: str) -> bool:
    perms = ROLE_PERMISSIONS.get(role, set())
    return "*" in perms or perm in perms


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    clean = (code or "").strip().replace(" ", "")
    if not secret or not clean.isdigit():
        return False
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int(time.time()) // 30
    for drift in range(-window, window + 1):
        digest = hmac.new(key, struct.pack(">Q", counter + drift), hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        val = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
        if secrets.compare_digest(f"{val:06d}", clean.zfill(6)[-6:]):
            return True
    return False


class IdentityService:
    def __init__(self, db: AsyncSession, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    async def seed_initial_owner(self) -> User:
        existing = (await self.db.execute(select(User).order_by(User.id.asc()).limit(1))).scalar_one_or_none()
        if existing:
            return existing
        owner = User(
            site_id=1,
            username="admin",
            display_name=self.settings.default_author,
            password_hash=hash_password(self.settings.admin_initial_password),
            role="owner",
            is_active=True,
            is_initial_password=True,
        )
        self.db.add(owner)
        await self.db.commit()
        await self.db.refresh(owner)
        return owner

    async def authenticate_user(self, username: str, password: str) -> tuple[bool, str, User | None]:
        clean = (username or "").strip()
        user = (await self.db.execute(select(User).where(User.username == clean))).scalar_one_or_none()
        if not user or not user.is_active:
            return False, "Invalid credentials", None
        ok, needs_rehash = verify_password(password, user.password_hash)
        if not ok:
            return False, "Invalid credentials", None
        if needs_rehash:
            user.password_hash = hash_password(password)
        user.last_login_at = _utcnow()
        await self.db.commit()
        return True, "ok", user

    async def get_user_by_id(self, user_id: int) -> User | None:
        return await self.db.get(User, user_id)

    async def create_user(self, username: str, password: str, *, email: str = "", display_name: str = "", role: str = "editor", site_id: int = 1) -> User:
        exists = (await self.db.execute(select(User.id).where(User.username == username))).first()
        if exists:
            raise ValueError("Username already exists")
        user = User(
            site_id=site_id,
            username=username,
            email=email.strip().lower(),
            display_name=display_name.strip() or username,
            password_hash=hash_password(password),
            role=role,
            is_active=True,
        )
        self.db.add(user)
        await self.db.commit()
        await self.db.refresh(user)
        return user

    async def change_password(self, user_id: int, old_password: str, new_password: str) -> tuple[bool, str, int]:
        user = await self.db.get(User, user_id)
        if not user:
            return False, "User not found", 0
        ok, _ = verify_password(old_password, user.password_hash)
        if not ok:
            return False, "Current password is incorrect", 0
        user.password_hash = hash_password(new_password)
        user.password_version += 1
        user.is_initial_password = False
        await self.db.commit()
        return True, "Password updated", user.password_version

    async def reset_owner_password_cli(self, new_password: str) -> User:
        user = (await self.db.execute(select(User).order_by(User.id.asc()).limit(1))).scalar_one_or_none()
        if not user:
            user = User(
                site_id=1,
                username="admin",
                display_name=self.settings.default_author,
                password_hash=hash_password(new_password),
                role="owner",
                is_active=True,
                is_initial_password=False,
            )
            self.db.add(user)
        else:
            user.password_hash = hash_password(new_password)
            user.password_version += 1
            user.is_initial_password = False
            user.totp_enabled = False
            user.totp_secret = ""
        await self.db.commit()
        await self.db.refresh(user)
        return user

    async def create_api_key(self, user_id: int, name: str, scopes: str, site_id: int = 1) -> tuple[ApiKey, str]:
        raw_secret = f"dc_{secrets.token_urlsafe(32)}"
        prefix = raw_secret[:12]
        key_hash = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
        record = ApiKey(
            site_id=site_id,
            user_id=user_id,
            name=name.strip(),
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=scopes.strip(),
            is_active=True,
        )
        self.db.add(record)
        await self.db.commit()
        await self.db.refresh(record)
        return record, raw_secret

    async def verify_api_key(self, bearer_token: str) -> tuple[User, set[str]] | None:
        if not bearer_token or not bearer_token.startswith("dc_"):
            return None
        key_hash = hashlib.sha256(bearer_token.encode("utf-8")).hexdigest()
        rec = (
            await self.db.execute(select(ApiKey).where(ApiKey.key_hash == key_hash, ApiKey.is_active.is_(True)))
        ).scalar_one_or_none()
        if not rec:
            return None
        user = await self.db.get(User, rec.user_id)
        if not user or not user.is_active:
            return None
        rec.last_used_at = _utcnow()
        await self.db.commit()
        scopes = {s.strip() for s in rec.scopes.split(",") if s.strip()}
        return user, scopes

    async def log_audit(
        self,
        action: str,
        *,
        actor_id: int | None = None,
        actor_name: str = "",
        target: str = "",
        ip: str = "",
        user_agent: str = "",
        ok: bool = True,
        detail: str = "",
        site_id: int = 1,
    ) -> None:
        self.db.add(
            AuditLog(
                site_id=site_id,
                actor_id=actor_id,
                actor_name=actor_name[:80],
                action=action[:64],
                target=target[:128],
                ip=ip[:64],
                user_agent=user_agent[:255],
                ok=ok,
                detail=detail[:1000],
            )
        )
        await self.db.commit()

    # ---- Members ----

    async def register_member(self, email: str, password: str, name: str = "", site_id: int = 1) -> tuple[bool, str, Member | None]:
        clean = (email or "").strip().lower()
        if "@" not in clean or "." not in clean.split("@")[-1]:
            return False, "Invalid email address", None
        if len(password or "") < 6:
            return False, "Password must be at least 6 characters", None
        exists = (
            await self.db.execute(select(Member.id).where(Member.site_id == site_id, Member.email == clean))
        ).first()
        if exists:
            return False, "Email already registered", None
        member = Member(
            site_id=site_id,
            email=clean,
            name=(name or "").strip()[:80] or clean.split("@")[0],
            password_hash=hash_password(password),
            tier="free",
            is_active=True,
        )
        self.db.add(member)
        await self.db.commit()
        await self.db.refresh(member)
        return True, "Registered", member

    async def authenticate_member(self, email: str, password: str, site_id: int = 1) -> tuple[bool, str, Member | None]:
        clean = (email or "").strip().lower()
        member = (
            await self.db.execute(select(Member).where(Member.site_id == site_id, Member.email == clean))
        ).scalar_one_or_none()
        if not member or not member.is_active:
            return False, "Invalid email or password", None
        ok, needs_rehash = verify_password(password, member.password_hash)
        if not ok:
            return False, "Invalid email or password", None
        if needs_rehash:
            member.password_hash = hash_password(password)
        member.last_login_at = _utcnow()
        await self.db.commit()
        return True, "ok", member
