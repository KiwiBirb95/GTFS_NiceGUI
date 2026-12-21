"""Assemble the application: static files, theme, API routes, the page and background cleanup."""
import asyncio
import logging

from nicegui import app, background_tasks, ui

from gtfs_app.api import router
from gtfs_app.guardrails import evict_idle_sessions
from gtfs_app.paths import resource_path
from gtfs_app.state import SESSIONS
from gtfs_app.ui.page import index_page

logger = logging.getLogger(__name__)

STYLESHEETS = ("app.css", "map.css", "route_diff.css", "schedule.css")
# map_common.js first: the scripts after it use its helpers.
SCRIPTS = ("map_common.js", "map.js", "route_diff_map.js", "schedule.js", "app.js")
VENDOR_HEAD_HTML = """
<link href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css" rel="stylesheet" />
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<script src="https://unpkg.com/deck.gl@9.4.2/dist.min.js"></script>
"""


async def _idle_reaper_loop():
    while True:
        await asyncio.sleep(60)
        try:
            evict_idle_sessions(SESSIONS)
        except Exception:
            logger.exception("Idle session cleanup failed; retrying on the next pass")


def _start_idle_reaper():
    background_tasks.create(_idle_reaper_loop(), name="gtfs-idle-reaper")


def create_app() -> None:
    """Register everything on NiceGUI's global app. Call once, before ui.run()."""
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
    for name in STYLESHEETS:
        ui.add_css(assets_dir / name, shared=True)
    scripts = "\n".join(f'<script src="/assets/{name}"></script>' for name in SCRIPTS)
    ui.add_head_html(VENDOR_HEAD_HTML + scripts, shared=True)

    app.include_router(router)
    app.on_startup(_start_idle_reaper)
    ui.page("/")(index_page)
