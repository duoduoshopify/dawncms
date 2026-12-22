"""Open-source SEO/GEO plugin demonstrating EventBus + HookRegistry + Schema UI."""

from __future__ import annotations

from html import escape

from dawncms.core.events import EntryPublished
from dawncms.core.logging import get_logger
from dawncms.plugin_sdk.context import PluginContext
from dawncms.plugin_sdk.ui_schema import AdminPageSchema, FormFieldSchema

log = get_logger("dawncms.plugin.seo_basic")


def setup(ctx: PluginContext) -> None:
    async def on_entry_published(ev: EntryPublished) -> None:
        await ctx.cache.delete_prefix(f"site:{ev.site_id}:feeds:")
        log.info("seo_basic.sitemap_cache_invalidated", entry_id=ev.entry_id, slug=ev.slug)

    def head_extra(*, site_settings: dict[str, str], **_kw) -> str:
        tags: list[str] = []
        gsc = (site_settings.get(ctx.setting_key("gsc_token")) or "").strip()
        if gsc:
            tags.append(f'<meta name="google-site-verification" content="{escape(gsc, quote=True)}">')
        bing = (site_settings.get(ctx.setting_key("bing_token")) or "").strip()
        if bing:
            tags.append(f'<meta name="msvalidate.01" content="{escape(bing, quote=True)}">')
        return "\n".join(tags)

    ctx.on_event(EntryPublished, on_entry_published)
    ctx.register_hook("head_extra", head_extra, priority=50)
    ctx.register_admin_schema(
        AdminPageSchema(
            plugin_id=ctx.plugin_id,
            title="基础 SEO / GEO",
            description="配置站长验证码，并在文章发布时自动失效 Sitemap 缓存。",
            icon="🔍",
            fields=[
                FormFieldSchema(name="gsc_token", label="Google Search Console Token", type="text", placeholder="google-site-verification content"),
                FormFieldSchema(name="bing_token", label="Bing Webmaster Token", type="text", placeholder="msvalidate.01 content"),
            ],
        )
    )
