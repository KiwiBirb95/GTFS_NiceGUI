import asyncio

from nicegui import app, background_tasks, ui

from gtfs_app.api import create_api_router
from gtfs_app.guardrails import evict_idle_sessions
from gtfs_app.paths import resource_path
from gtfs_app.state import SESSIONS
from gtfs_app.ui.page import index_page

HEAD_HTML = """
<link href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css" rel="stylesheet" />
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<script src="https://unpkg.com/deck.gl@9.4.2/dist.min.js"></script>
<script src="/assets/map_common.js"></script>
<script src="/assets/map.js"></script>
<script src="/assets/route_diff_map.js"></script>
<script src="/assets/schedule.js"></script>
<script src="/assets/app.js"></script>
"""

_configured = False


async def _idle_reaper_loop():
    while True:
        await asyncio.sleep(60)
        evict_idle_sessions(SESSIONS)


def create_app():
    """Configure NiceGUI assets, theme, API routes, startup tasks, and page routes once."""
    global _configured
    if _configured:
        return app

    assets_dir = resource_path("assets")
    app.add_static_files("/assets", assets_dir)
    app.colors(
        primary="#2563EB",
        secondary="#0D9488",
        accent="#6366F1",
        positive="#10B981",
        negative="#EF4444",
        warning="#F59E0B",
        info="#3B82F6",
        dark="#131924",
        dark_page="#0B0F17",
        feed_a="#2563EB",
        feed_b="#EA580C",
    )
    ui.add_css(assets_dir / "app.css", shared=True)
    ui.add_css(assets_dir / "map.css", shared=True)
    ui.add_css(assets_dir / "route_diff.css", shared=True)
    ui.add_css(assets_dir / "schedule.css", shared=True)
    ui.add_head_html(HEAD_HTML, shared=True)

    @app.on_startup
    def _start_guardrail_tasks():
        background_tasks.create(_idle_reaper_loop(), name="gtfs-idle-reaper")

    app.include_router(create_api_router())
    ui.page("/")(index_page)
    _configured = True
    return app
