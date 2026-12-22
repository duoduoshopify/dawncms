"""Pydantic schemas for Identity & RBAC APIs."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    remember: bool = False
    totp_code: str | None = None


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    display_name: str
    role: str
    is_active: bool
    is_initial_password: bool
    totp_enabled: bool
    permissions: list[str] = Field(default_factory=list)
    last_login_at: datetime | None = None

    model_config = {"from_attributes": True}


class UserCreateIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[\w.\-]+$")
    password: str = Field(min_length=8, max_length=128)
    email: str = ""
    display_name: str = ""
    role: str = Field(default="editor", pattern="^(owner|admin|editor|author|viewer)$")


class PasswordChangeIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8, max_length=128)


class ApiKeyCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: str = "entry:read,entry:write"


class ApiKeyOut(BaseModel):
    id: int
    name: str
    key_prefix: str
    scopes: str
    is_active: bool
    created_at: datetime
    secret: str | None = None  # Only returned once on creation

    model_config = {"from_attributes": True}
