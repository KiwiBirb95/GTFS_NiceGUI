import asyncio
import contextlib
import logging
import multiprocessing
import os
import socket
import urllib.parse

from fastapi.responses import HTMLResponse, Response
from nicegui import app, background_tasks, run, ui

from catalog_component import FeedCatalogPanel
from diff_component import CrossFeedDiffPanel
from editor_component import FeedEditorPanel
from gtfs_core import (FeedLoadError, create_gtfs_zip_bytes,
                       get_gtfs_service_date_range, load_gtfs_tables_from_bytes)
from guardrails import (MAX_UPLOAD_BYTES, MAX_UPLOAD_MB, build_health_payload,
                        check_capacity_for_heavy_op, evict_idle_sessions)
from map_component import (MAP_HEAD_HTML, DualMapPanel,
                           get_metro_reference_bytes)
from route_diff_component import RouteSpatialDiffPanel
from schedule_component import (SchedulePanel, get_schedule_calendar_json,
                                get_schedule_day_json)
from state import (SCHEDULE_TABLES, SESSIONS, AppState, read_upload_event,
                   resource_path)

SPATIAL_FILES = {"shapes.txt", "stops.txt", "trips.txt", "routes.txt", "stop_times.txt"}
ASSETS_DIR = resource_path("assets")
logger = logging.getLogger(__name__)

app.add_static_files("/assets", ASSETS_DIR)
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
ui.add_css(ASSETS_DIR / "app.css", shared=True)
ui.add_css(ASSETS_DIR / "map.css", shared=True)
ui.add_css(ASSETS_DIR / "route_diff.css", shared=True)
ui.add_css(ASSETS_DIR / "schedule.css", shared=True)
ui.add_head_html(
    f'{MAP_HEAD_HTML}\n<script src="/assets/route_diff_map.js"></script>\n<script src="/assets/schedule.js"></script>\n<script src="/assets/app.js"></script>',
    shared=True,
)


async def _idle_reaper_loop():
    while True:
        await asyncio.sleep(60)
        try:
            evict_idle_sessions(SESSIONS)
        except Exception:
            logger.exception("Idle session cleanup failed; retrying on the next pass")


@app.on_startup
def _start_guardrail_tasks():
    background_tasks.create(_idle_reaper_loop(), name="gtfs-idle-reaper")


# ---------------------------------------------------------------------------
# FastAPI HTTP Endpoints (Health, Map JSON, ZIP Downloads, Reports)
# ---------------------------------------------------------------------------
@app.get("/api/health")
def api_health():
    return build_health_payload(SESSIONS)


@app.get("/api/gtfs-map/metro-reference")
def api_map_metro_reference():
    return Response(
        content=get_metro_reference_bytes(),
        media_type="application/json",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/gtfs-map/{session_id}/{prefix}")
def api_map_feed_data(session_id: str, prefix: str):
    state = SESSIONS.get(session_id)
    if not state or prefix not in ("feed_a", "feed_b"):
        return Response(status_code=404)
    state.touch()
    feed = state.get_feed(prefix)
    return Response(
        content=feed.map_payload_bytes or b"{}",
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/route-diff/{session_id}")
def api_route_diff_data(session_id: str):
    state = SESSIONS.get(session_id)
    if not state:
        return Response(content=b"{}", media_type="application/json")
    state.touch()
    return Response(
        content=state.route_diff_bytes,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/schedule/{session_id}/{prefix}/calendar")
def api_schedule_calendar(session_id: str, prefix: str):
    state = SESSIONS.get(session_id)
    if not state or prefix not in ("feed_a", "feed_b"):
        return Response(status_code=404)
    state.touch()
    feed = state.get_feed(prefix)
    return Response(
        content=get_schedule_calendar_json(feed),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/schedule/{session_id}/{prefix}/day")
def api_schedule_day(session_id: str, prefix: str, date: str = "", routes: str = ""):
    state = SESSIONS.get(session_id)
    if not state or prefix not in ("feed_a", "feed_b"):
        return Response(status_code=404)
    state.touch()
    feed = state.get_feed(prefix)
    return Response(
        content=get_schedule_day_json(feed, date, routes),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/gtfs-map/{session_id}")
def api_map_data(session_id: str):
    state = SESSIONS.get(session_id)
    if not state:
        return Response(content=b"{}", media_type="application/json")
    state.touch()
    return Response(content=state.map_json_bytes, media_type="application/json")


@app.get("/api/download-gtfs/{session_id}/{prefix}")
def api_download_gtfs(session_id: str, prefix: str):
    state = SESSIONS.get(session_id)
    if not state:
        return Response(status_code=404)
    state.touch()
    feed = state.get_feed(prefix)
    if not feed.tables:
        return Response(status_code=404)
    zip_bytes = create_gtfs_zip_bytes(feed.tables)
    fname = f"{feed.base_name}_modified.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        # RFC 5987 form: raw header values cannot hold non-Latin-1 characters or quotes.
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(fname, safe='')}"},
    )


@app.get("/api/validator-report/{session_id}/{prefix}")
def api_validator_report(session_id: str, prefix: str):
    state = SESSIONS.get(session_id)
    if not state:
        return HTMLResponse("Session not found.", status_code=404)
    state.touch()
    feed = state.get_feed(prefix)
    if not feed.validation_result or not feed.validation_result.get("html_content"):
        return HTMLResponse("No HTML report available.", status_code=404)
    return HTMLResponse(feed.validation_result["html_content"])


# ---------------------------------------------------------------------------
# Main Page
# ---------------------------------------------------------------------------
@ui.page("/")
def index_page():
    state = AppState()
    SESSIONS[state.session_id] = state
    client = ui.context.client
    client.on_delete(lambda: SESSIONS.pop(state.session_id, None))

    dark = ui.dark_mode(value=False)

    # --- Collapsible Left Drawer: Change Log & Undo / Redo (Closed by Default) ---
    history_feed_choice = {"prefix": "feed_a"}
    history_badge = None

    @ui.refreshable
    def render_history_list():
        has_a = bool(state.feed_a.tables)
        has_b = bool(state.feed_b.tables)

        with ui.column().classes("w-full gap-2"):
            if not has_a and not has_b:
                ui.label("No GTFS feeds loaded yet.").classes("text-sm text-slate-500 dark:text-slate-400")
                return

            if has_a and has_b:
                ui.toggle(
                    {"feed_a": "Feed A", "feed_b": "Feed B"},
                    value=history_feed_choice["prefix"],
                    on_change=lambda e: (
                        history_feed_choice.__setitem__("prefix", e.value),
                        render_history_list.refresh(),
                    )
                    if e.value
                    else None,
                ).props("dense no-caps unelevated toggle-color=primary")
                pfx = history_feed_choice["prefix"]
            elif has_a:
                pfx = "feed_a"
                ui.label("Feed A Active").classes("text-xs font-semibold")
            else:
                pfx = "feed_b"
                ui.label("Feed B Active").classes("text-xs font-semibold")

            feed = state.get_feed(pfx)
            can_undo = feed.history_idx >= 0
            can_redo = feed.history_idx < len(feed.history) - 1

            with ui.row().classes("w-full gap-2"):
                ui.button("Undo", icon="undo", on_click=lambda: state.undo(pfx)).classes("flex-1").props(
                    "outline dense no-caps"
                ).set_enabled(can_undo)
                ui.button("Redo", icon="redo", on_click=lambda: state.redo(pfx)).classes("flex-1").props(
                    "outline dense no-caps"
                ).set_enabled(can_redo)

            ui.separator()

            if not feed.history:
                ui.label("No changes recorded in this session.").classes(
                    "text-xs text-slate-500 dark:text-slate-400"
                )
            else:
                ui.label(f"History ({feed.history_idx + 1}/{len(feed.history)}):").classes(
                    "text-xs font-semibold tabular-nums"
                )
                for i in range(len(feed.history) - 1, -1, -1):
                    item = feed.history[i]
                    txt = f"[{item['timestamp']}] {item['filename']}: {item['description']}"
                    if i > feed.history_idx:
                        ui.label(txt).classes("text-xs text-slate-400 line-through")
                    elif i == feed.history_idx:
                        ui.label(f"▶ {txt}").classes("text-xs font-bold text-primary")
                    else:
                        ui.label(f"• {txt}").classes("text-xs")

    def refresh_history_drawer():
        if history_badge is not None:
            total_changes = len(state.feed_a.history) + len(state.feed_b.history)
            history_badge.text = str(total_changes)
            history_badge.set_visibility(total_changes > 0)
        render_history_list.refresh()

    with ui.left_drawer(value=False).classes("p-4 gap-2 border-r border-[var(--app-border)]") as drawer:
        ui.label("Change Log & Undo / Redo").classes("text-base font-semibold")
        render_history_list()

    # --- Workspace UI State ---
    editors: dict[str, FeedEditorPanel] = {}
    editor_view_mode = {"val": "split"}
    editor_split = {"pct": 50.0}
    editor_prefs: dict[str, dict] = {}

    # --- Top Sticky Frosted Header Bar ---
    async def on_workspace_tab_change(e):
        if e.value == "map":
            ui.timer(0.05, lambda: ui.run_javascript("window.resizeGtfsMap && window.resizeGtfsMap();"), once=True)
        elif e.value == "route_diff":
            ui.timer(0.04, route_diff_panel.ensure_fresh, once=True)
            ui.timer(0.08, lambda: ui.run_javascript("window.resizeRouteDiffMap && window.resizeRouteDiffMap();"), once=True)
        elif e.value == "schedule":
            ui.timer(0.03, schedule_panel.ensure_fresh, once=True)
        elif e.value == "compare":
            ui.timer(0.02, diff_panel.ensure_fresh, once=True)
        elif e.value == "catalog":
            ui.timer(0.03, catalog_panel.ensure_fresh, once=True)

    with ui.header(elevated=False).classes("app-header items-center justify-between px-4 py-1.5 gap-3"):
        with ui.row().classes("flex-1 min-w-0 items-center gap-2"):
            with ui.button(icon="history", on_click=drawer.toggle).props("flat round dense").tooltip(
                "Toggle Change Log & Undo/Redo"
            ):
                history_badge = ui.badge("0", color="primary").props("floating rounded")
                history_badge.set_visibility(False)
            ui.icon("directions_transit", color="primary").classes("text-2xl")
            ui.label("GTFS Workbench").classes("text-base font-bold tracking-tight")

        with ui.tabs(value="map", on_change=on_workspace_tab_change).props(
            "dense no-caps indicator-color=primary"
        ).classes("shrink-0").mark("workspace-tabs") as workspace_tabs:
            ui.tab("map", label="Map", icon="map")
            with ui.tab("route_diff", label="Route Diff", icon="alt_route"):
                route_diff_ready_badge = ui.badge("", color="positive").props("floating rounded")
                route_diff_ready_badge.set_visibility(False)
            ui.tab("schedule", label="Schedule", icon="calendar_month")
            with ui.tab("compare", label="Compare", icon="compare_arrows"):
                compare_ready_badge = ui.badge("", color="positive").props("floating rounded")
                compare_ready_badge.set_visibility(False)
            tab_editors = ui.tab("editors", label="Editors", icon="edit_note")
            ui.tab("catalog", label="Feeds", icon="cloud_download")

        with ui.row().classes("flex-1 min-w-0 items-center justify-end gap-2"):
            feeds_btn = ui.button(
                "Feeds (0/2)",
                icon="folder_zip",
                on_click=lambda: set_feeds_bar(not feeds_bar.visible),
            ).props("outline dense no-caps").tooltip("Show / Hide GTFS Feed Upload Bar").mark("feeds-toggle-btn")

            dark_btn = ui.button(
                icon="dark_mode",
                on_click=lambda: set_dark_mode(not bool(dark.value)),
            ).props("flat round dense").tooltip("Switch to Dark Mode").mark("dark-mode-btn")

    def set_dark_mode(is_dark: bool, save: bool = True):
        if is_dark:
            dark.enable()
        else:
            dark.disable()
        dark_btn.props(f"flat round dense icon={'light_mode' if is_dark else 'dark_mode'}")
        dark_btn.tooltip("Switch to Light Mode" if is_dark else "Switch to Dark Mode")
        if save:
            mode_str = "dark" if is_dark else "light"
            ui.run_javascript(f"try {{ localStorage.setItem('gtfs_theme', '{mode_str}'); }} catch (e) {{}}")

    async def restore_theme():
        with contextlib.suppress(Exception):
            saved = await ui.run_javascript("localStorage.getItem('gtfs_theme')")
            if saved == "dark" and not dark.value:
                set_dark_mode(True, save=False)

    ui.timer(0.05, restore_theme, once=True)

    # --- Full-Bleed Main Workspace ---
    with ui.column().classes("w-full px-3 py-2 gap-2"):
        # 1. Collapsible Compact Feed Upload Bar
        feeds_bar = ui.column().classes("w-full gap-2")

        def set_feeds_bar(open_state: bool):
            feeds_bar.visible = open_state

        def open_feeds_bar():
            set_feeds_bar(True)

        def update_header_indicators():
            has_a = bool(state.feed_a.tables)
            has_b = bool(state.feed_b.tables)
            loaded = int(has_a) + int(has_b)
            feeds_btn.text = f"Feeds ({loaded}/2)"
            compare_ready_badge.set_visibility(has_a and has_b)
            route_diff_ready_badge.set_visibility(has_a and has_b)
            tab_editors.label = f"Editors ({loaded})" if loaded else "Editors"

        download_btns: dict[str, ui.button] = {}
        service_badge_refreshers: dict[str, object] = {}

        def make_service_badge(prefix: str):
            @ui.refreshable
            def _badge():
                feed = state.get_feed(prefix)
                if prefix in download_btns:
                    download_btns[prefix].set_enabled(bool(feed.tables))
                if not feed.tables:
                    return
                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    ui.label(f"Loaded: {feed.filename} ({len(feed.tables)} files)").classes(
                        "app-pill text-xs bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20"
                    )
                    dr = get_gtfs_service_date_range(feed.tables)
                    if dr:
                        start_s, end_s, status = dr
                        status_cls = (
                            "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/20"
                            if status == "Active"
                            else (
                                "bg-amber-500/10 text-amber-700 dark:text-amber-300 border-amber-500/20"
                                if status == "Upcoming"
                                else "bg-slate-500/10 text-slate-600 dark:text-slate-400 border-[var(--app-border)]"
                            )
                        )
                        ui.label(f"Service: {start_s} – {end_s} ({status})").classes(
                            f"app-pill text-xs border {status_cls}"
                        )

            return _badge

        def render_service_badge(prefix: str):
            refresher = service_badge_refreshers.get(prefix)
            if refresher is not None:
                refresher.refresh()

        async def load_feed_bytes(p: str, fname: str, raw_bytes: bytes):
            state.touch()
            if len(raw_bytes) > MAX_UPLOAD_BYTES:
                ui.notify(f"{fname} exceeds the {MAX_UPLOAD_MB} MB upload limit.", type="warning")
                return
            allowed, reason = check_capacity_for_heavy_op(SESSIONS, state.session_id, "ZIP load")
            if not allowed:
                ui.notify(reason or "Server busy.", type="warning")
                return
            ui.notify(f"Parsing {fname}...", type="info")
            try:
                tables, non_utf8 = await run.io_bound(load_gtfs_tables_from_bytes, raw_bytes)
            except FeedLoadError as exc:
                ui.notify(f"Could not load {fname}: {exc}", type="negative")
                return
            except Exception:
                logger.exception("Unexpected error while loading a GTFS ZIP")
                ui.notify(f"Could not load {fname}: unexpected error while reading it.", type="negative")
                return
            if not tables:
                ui.notify(f"No valid .txt tables found in {fname}.", type="negative")
                return
            feed = state.get_feed(p)
            feed.clear()
            editor_prefs.pop(p, None)
            feed.filename = fname
            feed.raw_zip_bytes = raw_bytes
            feed.tables = tables
            feed.mark_spatial_dirty()

            render_service_badge(p)
            map_panel.reset_shape_selections(p)
            map_panel.rebuild_controls(prefer_overlay=True)
            map_panel.refresh_map(recenter=True, clear_highlight=True)
            diff_panel.invalidate_cache()
            diff_panel.rebuild()
            route_diff_panel.invalidate_cache()
            if workspace_tabs.value == "route_diff":
                ui.timer(0.02, route_diff_panel.ensure_fresh, once=True)
            schedule_panel.invalidate_cache(p)
            if workspace_tabs.value == "schedule":
                ui.timer(0.02, schedule_panel.ensure_fresh, once=True)
            rebuild_editors_panel()
            refresh_history_drawer()
            update_header_indicators()
            ui.notify(f"Loaded {fname} ({len(tables)} tables)", type="positive")
            if non_utf8:
                ui.notify(
                    f"Not valid UTF-8, read as Windows-1252: {', '.join(non_utf8)}. Check accented characters.",
                    type="warning",
                )

        def reset_feed_ui(p: str):
            """Bring every panel in line with a feed that has just been cleared."""
            editor_prefs.pop(p, None)
            render_service_badge(p)
            map_panel.reset_shape_selections(p)
            map_panel.rebuild_controls()
            map_panel.refresh_map(recenter=True, clear_highlight=True)
            diff_panel.invalidate_cache()
            diff_panel.rebuild()
            route_diff_panel.invalidate_cache()
            schedule_panel.invalidate_cache(p)
            if workspace_tabs.value == "schedule":
                ui.timer(0.02, schedule_panel.ensure_fresh, once=True)
            rebuild_editors_panel()
            refresh_history_drawer()
            update_header_indicators()

        with feeds_bar:
            with ui.row().classes("w-full gap-3 no-wrap items-stretch"):
                for pfx, title, dot_cls, card_cls, title_cls, dl_color, card_mark in [
                    (
                        "feed_a",
                        "Feed A",
                        "bg-feed-a",
                        "feed-card-a",
                        "text-blue-700 dark:text-blue-300",
                        "primary",
                        "feed-a-card",
                    ),
                    (
                        "feed_b",
                        "Feed B",
                        "bg-feed-b",
                        "feed-card-b",
                        "text-orange-700 dark:text-orange-300",
                        "deep-orange-7",
                        "feed-b-card",
                    ),
                ]:
                    with ui.card().classes(f"flex-1 min-w-0 app-card {card_cls} p-3 gap-2").props("flat bordered").mark(card_mark):
                        with ui.row().classes("w-full items-center justify-between gap-2"):
                            with ui.row().classes("items-center gap-2"):
                                ui.element("span").classes(f"inline-block w-2.5 h-2.5 rounded-full {dot_cls}")
                                ui.label(title).classes(f"text-sm font-semibold {title_cls}")

                            with ui.row().classes("items-center gap-1"):
                                dl_url = f"/api/download-gtfs/{state.session_id}/{pfx}"
                                dl_btn = (
                                    ui.button(
                                        "Download",
                                        icon="download",
                                        on_click=lambda u=dl_url: ui.download(u),
                                    )
                                    .props(f"flat dense no-caps color={dl_color}")
                                )
                                dl_btn.set_enabled(False)
                                download_btns[pfx] = dl_btn

                                def make_clear(p):
                                    def _clear():
                                        state.get_feed(p).clear()
                                        reset_feed_ui(p)
                                        ui.notify(f"Cleared {p.upper()}", type="info")

                                    return _clear

                                ui.button("Clear", icon="delete_outline", on_click=make_clear(pfx)).props(
                                    "flat dense no-caps color=negative"
                                )

                        async def handle_zip_upload(e, p=pfx):
                            fname, raw_bytes = await read_upload_event(e)
                            await load_feed_bytes(p, fname, raw_bytes)

                        ui.upload(
                            label=f"Upload {title} GTFS (.zip)",
                            auto_upload=True,
                            max_file_size=MAX_UPLOAD_BYTES,
                            on_upload=handle_zip_upload,
                        ).props("accept=.zip flat").classes("w-full app-upload")

                        badge_fn = make_service_badge(pfx)
                        service_badge_refreshers[pfx] = badge_fn
                        badge_fn()

        # 2. Workspace Tab Panels (Instant switch, Deck.gl kept alive)
        def _snapshot_editor_prefs():
            for pfx, panel in editors.items():
                editor_prefs[pfx] = {
                    "active_file": panel.active_file,
                    "page_num": panel.page_num,
                    "search_text": panel.search_text,
                    "filter_stop_times_enabled": panel.filter_stop_times_enabled,
                    "casc_mode": panel.casc_mode,
                    "casc_trip": panel.casc_trip,
                    "casc_route": panel.casc_route,
                    "casc_downstream": panel.casc_downstream,
                }

        def _mount_editor(pfx: str) -> FeedEditorPanel:
            panel = FeedEditorPanel(state, pfx)
            prefs = editor_prefs.get(pfx)
            if prefs and state.get_feed(pfx).tables:
                for k, v in prefs.items():
                    setattr(panel, k, v)
                panel.rebuild()
            editors[pfx] = panel
            return panel

        @ui.refreshable
        def render_editors_panel():
            has_a = bool(state.feed_a.tables)
            has_b = bool(state.feed_b.tables)

            with ui.column().classes("w-full gap-2"):
                if not has_a and not has_b:
                    with ui.card().classes("w-full app-card p-8 items-center text-center gap-3").props(
                        "flat bordered"
                    ):
                        ui.icon("edit_note", color="primary").classes("text-4xl opacity-80")
                        ui.label("GTFS Table Editors").classes("text-lg font-semibold")
                        ui.label(
                            "Upload a GTFS ZIP archive for Feed A or Feed B to inspect, edit, cascade stop times, and validate feeds."
                        ).classes("text-sm text-slate-500 dark:text-slate-400 max-w-xl")
                        ui.button(
                            "Open Feeds Bar",
                            icon="folder_zip",
                            color="primary",
                            on_click=open_feeds_bar,
                        ).props("unelevated no-caps dense")
                    return

                if has_a and has_b:
                    with ui.row().classes("w-full items-center justify-between gap-2 px-1"):
                        ui.label("Feed Editors").classes("text-sm font-semibold")
                        ui.toggle(
                            {"split": "Split View", "feed_a": "Feed A Full", "feed_b": "Feed B Full"},
                            value=editor_view_mode["val"],
                            on_change=lambda e: (
                                editor_view_mode.__setitem__("val", e.value),
                                rebuild_editors_panel(),
                            )
                            if e.value and e.value != editor_view_mode["val"]
                            else None,
                        ).props("dense no-caps unelevated toggle-color=primary")

                    if editor_view_mode["val"] == "split":
                        sp = ui.splitter(
                            value=editor_split["pct"],
                            limits=(25, 75),
                            on_change=lambda e: editor_split.__setitem__("pct", float(e.value)),
                        ).classes("w-full")
                        with sp.before:
                            with ui.column().classes("w-full min-w-0 pr-1.5"):
                                _mount_editor("feed_a")
                        with sp.after:
                            with ui.column().classes("w-full min-w-0 pl-1.5"):
                                _mount_editor("feed_b")
                    elif editor_view_mode["val"] == "feed_a":
                        _mount_editor("feed_a")
                    else:
                        _mount_editor("feed_b")
                elif has_a:
                    _mount_editor("feed_a")
                else:
                    _mount_editor("feed_b")

        def rebuild_editors_panel():
            _snapshot_editor_prefs()
            editors.clear()
            render_editors_panel.refresh()

        with ui.tab_panels(workspace_tabs, value="map", animated=False, keep_alive=True).classes(
            "w-full bg-transparent"
        ):
            with ui.tab_panel("map").classes("p-0"):
                map_panel = DualMapPanel(state)

            with ui.tab_panel("route_diff").classes("p-0"):
                route_diff_panel = RouteSpatialDiffPanel(state, on_open_feeds=open_feeds_bar)

            with ui.tab_panel("schedule").classes("p-0"):
                schedule_panel = SchedulePanel(state, on_open_feeds=open_feeds_bar)

            with ui.tab_panel("compare").classes("p-0"):
                diff_panel = CrossFeedDiffPanel(
                    state,
                    on_open_feeds=open_feeds_bar,
                )

            with ui.tab_panel("editors").classes("p-0"):
                render_editors_panel()

            with ui.tab_panel("catalog").classes("p-0"):
                catalog_panel = FeedCatalogPanel(state, on_load_feed_bytes=load_feed_bytes)

    # --- Event Sync Bus (Only refreshes what actually changed!) ---
    def on_feeds_evicted(reason: str | None):
        # Runs from the cleanup task or another visitor's request, so enter this page's own context.
        if client.is_deleted:
            return
        with client.content:
            for p in ("feed_a", "feed_b"):
                reset_feed_ui(p)
            why = "after a long idle period" if reason == "idle" else "to free server memory"
            ui.notify(
                f"Your feeds were cleared {why}, including unsaved edits. Upload them again to continue.",
                type="warning",
                timeout=0,
                close_button="OK",
            )

    def on_state_event(event_type: str, target: str | None):
        if event_type == "feeds_evicted":
            on_feeds_evicted(target)
            return
        refresh_history_drawer()
        pfx, fname = target.split(":", 1) if target and ":" in target else (None, None)

        if event_type == "history_changed" and pfx:
            if pfx in editors:
                editors[pfx].refresh_active_table()
            render_service_badge(pfx)
            if fname in SPATIAL_FILES:
                map_panel.refresh_map(recenter=False)
                route_diff_panel.invalidate_cache()
                if workspace_tabs.value == "route_diff":
                    ui.timer(0.02, lambda: route_diff_panel.ensure_fresh(recenter=False), once=True)
            if fname in SCHEDULE_TABLES:
                schedule_panel.invalidate_cache(pfx)
                if workspace_tabs.value == "schedule":
                    ui.timer(0.02, schedule_panel.ensure_fresh, once=True)
            diff_panel.invalidate_cache()
            diff_panel.rebuild()
        elif event_type == "table_mutated" and pfx:
            render_service_badge(pfx)
            if fname in SPATIAL_FILES:
                map_panel.refresh_map(recenter=False)
                route_diff_panel.invalidate_cache()
                if workspace_tabs.value == "route_diff":
                    ui.timer(0.02, lambda: route_diff_panel.ensure_fresh(recenter=False), once=True)
            if fname in SCHEDULE_TABLES:
                schedule_panel.invalidate_cache(pfx)
                if workspace_tabs.value == "schedule":
                    ui.timer(0.02, schedule_panel.ensure_fresh, once=True)
            diff_panel.invalidate_cache()
        elif event_type == "cell_edit" and pfx:
            if fname in {"calendar.txt", "calendar_dates.txt", "feed_info.txt"}:
                render_service_badge(pfx)
            if fname in SPATIAL_FILES:
                map_panel.refresh_map(recenter=False)
                route_diff_panel.invalidate_cache()
                if workspace_tabs.value == "route_diff":
                    ui.timer(0.02, lambda: route_diff_panel.ensure_fresh(recenter=False), once=True)
            if fname in SCHEDULE_TABLES:
                schedule_panel.invalidate_cache(pfx)
                if workspace_tabs.value == "schedule":
                    ui.timer(0.02, schedule_panel.ensure_fresh, once=True)
            diff_panel.invalidate_cache()

    state.subscribe(on_state_event)
    refresh_history_drawer()
    update_header_indicators()

    # Render initial Metro reference map once client finishes connecting
    ui.timer(0.25, lambda: map_panel.refresh_map(recenter=True), once=True)


def find_free_port(preferred_port: int = 8080) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred_port))
            return preferred_port
        except OSError:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s2:
                s2.bind(("", 0))
                return s2.getsockname()[1]


if __name__ in {"__main__", "__mp_main__"}:
    multiprocessing.freeze_support()
    run_host = os.environ.get("HOST", "127.0.0.1")
    port_raw = os.environ.get("PORT", "").strip()
    run_port = int(port_raw) if port_raw.isdigit() else find_free_port(8080)
    show_raw = os.environ.get("SHOW_BROWSER", "").strip().lower()
    run_show = True if not show_raw else show_raw in {"1", "true", "yes"}
    ui.run(
        title="GTFS Workbench",
        host=run_host,
        port=run_port,
        reload=False,
        show=run_show,  # Opens one browser tab automatically; switch to native=True for a desktop window
    )
