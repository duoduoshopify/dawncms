"""Unified platform-level AI Gateway (no longer buried inside the i18n plugin)."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

AI_PROVIDER_PRESETS: list[dict[str, str | list[str]]] = [
    {"key": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "models": ["deepseek-chat", "deepseek-reasoner"]},
    {"key": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "models": ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1"]},
    {"key": "gemini", "label": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "models": ["gemini-2.5-flash", "gemini-2.5-pro"]},
    {"key": "qwen", "label": "Qwen DashScope", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "models": ["qwen-plus", "qwen-turbo", "qwen-max"]},
    {"key": "openrouter", "label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "models": ["openai/gpt-4o-mini", "deepseek/deepseek-chat"]},
    {"key": "ollama", "label": "Ollama (Local)", "base_url": "http://localhost:11434/v1", "models": ["qwen2.5:7b", "llama3.1:8b"]},
    {"key": "custom", "label": "Custom OpenAI-Compatible", "base_url": "", "models": []},
]


@dataclass(slots=True)
class AIConfig:
    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.model and (self.api_key or self.provider in ("ollama", "lmstudio")))


class AIGateway:
    """Shared OpenAI-compatible async client used by core and plugins (i18n, copilot, SEO)."""

    def __init__(self, timeout: float = 90.0) -> None:
        self._timeout = timeout

    async def chat(
        self,
        config: AIConfig,
        prompt: str,
        *,
        system: str = "",
        temperature: float = 0.3,
    ) -> str:
        if not config.is_configured:
            raise RuntimeError("AI Gateway is not configured (missing base_url, model, or api_key)")
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}
        ]
        url = config.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {config.api_key or 'local'}",
            "Content-Type": "application/json",
        }
        payload = {"model": config.model, "messages": messages, "temperature": temperature}
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code != 200:
                raise RuntimeError(f"AI upstream error HTTP {resp.status_code}: {resp.text[:240]}")
            data = resp.json()
        return (data["choices"][0]["message"]["content"] or "").strip()
