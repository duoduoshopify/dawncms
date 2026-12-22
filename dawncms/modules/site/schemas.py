"""Pydantic schemas for site configuration and navigation APIs."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SiteInfoOut(BaseModel):
    site_id: int
    name: str
    tagline: str
    base_url: str
    active_theme: str
    layout_mode: str


class SiteSettingsUpdate(BaseModel):
    site_name: str | None = Field(default=None, max_length=120)
    site_tagline: str | None = Field(default=None, max_length=240)
    layout_mode: str | None = None
    custom_css: str | None = None
    custom_head_code: str | None = None
    custom_body_code: str | None = None
    extra: dict[str, str] = Field(default_factory=dict)


class NavLinkIn(BaseModel):
    location: str = Field(default="header", pattern="^(header|footer)$")
    label: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=500)
    sort_order: int = 0
    is_active: bool = True


class NavLinkOut(NavLinkIn):
    id: int

    model_config = {"from_attributes": True}
