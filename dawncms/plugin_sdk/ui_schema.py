"""Schema-Driven UI declarations so plugins get both HTMX and Pro SPA admin screens with zero frontend code."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class FormFieldSchema(BaseModel):
    name: str
    label: str
    type: Literal["text", "textarea", "password", "number", "toggle", "select", "url"] = "text"
    default: Any = ""
    placeholder: str = ""
    help_text: str = ""
    required: bool = False
    options: list[dict[str, str]] = Field(default_factory=list)  # [{"value": "...", "label": "..."}]


class AdminPageSchema(BaseModel):
    plugin_id: str
    title: str
    description: str = ""
    icon: str = "🧩"
    fields: list[FormFieldSchema] = Field(default_factory=list)
    actions: list[dict[str, str]] = Field(default_factory=list)  # [{"label": "...", "method": "POST", "url": "..."}]
