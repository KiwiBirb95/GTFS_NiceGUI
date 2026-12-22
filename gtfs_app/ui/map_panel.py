import json
import logging

from nicegui import background_tasks, run, ui

from gtfs_app.core.spatial import build_feed_spatial_payload_bytes
from gtfs_app.state import AppState
from gtfs_app.ui.common import run_js

logger = logging.getLogger(__name__)


class DualMapPanel:
    def __init__(self, state: AppState):
        self.state = state
        self.map_mode: str | None = None
        self.overlay_top: str = "Feed A"
        self.show_rail_ref: bool = False
        self.show_stops: bool = False
        self.use_route_colors: bool = True
        self._feed_gen_a: int = 0
        self._feed_gen_b: int = 0
        self._refresh_seq: int = 0

        with ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered"):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("map", color="primary").classes("text-xl")
                    ui.label("Network Map").classes("text-base font-semibold")
                    self._loading_row = ui.row().classes("items-center gap-1.5 text-xs text-primary ml-2")
                    with self._loading_row:
                        ui.spinner(size="xs")
                        ui.label("Updating map...")
                    self._loading_row.visible = False
                with ui.row().classes("items-center gap-1"):
                    ui.button(
                        "Layers",
                        icon="layers",
                        on_click=lambda: run_js(
                            self.controls_container,
                            "window.toggleGtfsLayerPanel && window.toggleGtfsLayerPanel();",
                        ),
                    ).props("flat dense no-caps").tooltip("Show / Hide Route & Shape Layers")
                    ui.button(
                        "Recenter",
                        icon="my_location",
                        on_click=lambda: run_js(
                            self.controls_container,
                            "window.recenterGtfsVisible && window.recenterGtfsVisible();",
                        ),
                    ).props("flat dense no-caps").tooltip("Zoom to visible routes")

            self.controls_container = ui.column().classes("w-full gap-2")
            with self.controls_container:
                self._render_controls()

            ui.html(
                """
                <div id="gtfs-map-shell">
                    <aside id="gtfs-layer-panel" class="gtfs-lp-collapsed">
                        <div class="gtfs-lp-top" style="display:none;">
                            <div class="gtfs-lp-tabs" data-lp-tabs></div>
                            <div class="gtfs-lp-search-wrap">
                                <input type="search" class="gtfs-lp-search" placeholder="Search routes, headsigns, shapes..." data-lp-search />
                            </div>
                            <div class="gtfs-lp-bulk" data-lp-bulk></div>
                            <div class="gtfs-lp-solo" data-lp-solo style="display:none;"></div>
                        </div>
                        <div class="gtfs-lp-list" data-lp-list>
                            <div class="gtfs-lp-empty">Upload a GTFS ZIP to toggle routes and shapes.</div>
                        </div>
                    </aside>
                    <div id="gtfs-map-wrap">
                        <div id="gtfs-map-container" style="position:absolute; inset:0;"></div>
                        <div id="gtfs-map-hl-badge" style="display:none;"></div>
                    </div>
                </div>
                """,
                sanitize=False,
            ).classes("w-full")

    def reset_shape_selections(self, prefix: str | None = None):
        if prefix in (None, "feed_a"):
            self._feed_gen_a += 1
        if prefix in (None, "feed_b"):
            self._feed_gen_b += 1

    def _update_mode_options(self, prefer_overlay: bool = False) -> list[str]:
        has_a = bool(self.state.feed_a.tables)
        has_b = bool(self.state.feed_b.tables)

        mode_options = []
        if has_a:
            mode_options.append("Feed A")
        if has_b:
            mode_options.append("Feed B")
        if has_a and has_b:
            mode_options.append("Overlay Both")

        if prefer_overlay and has_a and has_b:
            self.map_mode = "Overlay Both"
        elif self.map_mode not in mode_options:
            self.map_mode = mode_options[-1] if mode_options else None
        return mode_options

    def rebuild_controls(self, prefer_overlay: bool = False):
        self._update_mode_options(prefer_overlay=prefer_overlay)
        self._render_controls.refresh()

    @ui.refreshable_method
    def _render_controls(self):
        mode_options = self._update_mode_options()

        with ui.row().classes("w-full items-center gap-4 flex-wrap"):
            if mode_options:
                ui.toggle(
                    mode_options,
                    value=self.map_mode,
                    on_change=lambda e: self._on_mode_change(e.value),
                ).props("dense no-caps unelevated toggle-color=primary")
            else:
                ui.label("System Reference. Upload a GTFS ZIP above to overlay routes and stops.").classes(
                    "text-sm text-slate-500 dark:text-slate-400"
                )

            ui.switch(
                "Metro System Reference",
                value=self.show_rail_ref,
                on_change=lambda e: self._set_toggle("show_rail_ref", e.value),
            ).props("dense")
            ui.switch(
                "Show Stops",
                value=self.show_stops,
                on_change=lambda e: self._set_toggle("show_stops", e.value),
            ).props("dense")
            ui.switch(
                "Route Colors",
                value=self.use_route_colors,
                on_change=lambda e: self._set_toggle("use_route_colors", e.value),
            ).props("dense")

            if self.map_mode == "Overlay Both":
                with ui.row().classes("items-center gap-2 ml-2"):
                    ui.label("Top Layer:").classes("text-xs font-medium text-slate-500 dark:text-slate-400")
                    ui.toggle(
                        ["Feed A", "Feed B"],
                        value=self.overlay_top,
                        on_change=lambda e: self._set_toggle("overlay_top", e.value) if e.value else None,
                    ).props("dense no-caps unelevated toggle-color=primary")

    def _on_mode_change(self, val: str | None):
        if not val or val == self.map_mode:
            return
        self.map_mode = val
        self._render_controls.refresh()
        self.refresh_map(recenter=False, clear_highlight=True)

    def _set_toggle(self, attr: str, val):
        setattr(self, attr, val)
        self.refresh_map(recenter=False)

    def refresh_map(self, recenter: bool = False, clear_highlight: bool = False):
        self._refresh_seq += 1
        seq = self._refresh_seq
        background_tasks.create(
            self._do_refresh_map(seq, recenter, clear_highlight),
            name="gtfs-map-refresh",
            context=self.controls_container,
        )

    async def _do_refresh_map(self, seq: int, recenter: bool, clear_highlight: bool):
        need_a = self.map_mode in ("Feed A", "Overlay Both") and bool(self.state.feed_a.tables)
        need_b = self.map_mode in ("Feed B", "Overlay Both") and bool(self.state.feed_b.tables)

        build_jobs = [
            (
                self.state.feed_a,
                "Feed A",
                [0, 114, 206],
                [0, 114, 206, 240],
                self._feed_gen_a,
            )
            for _ in (1,)
            if need_a
            and (
                self.state.feed_a.map_payload_bytes is None
                or self.state.feed_a.map_payload_version != self.state.feed_a.spatial_version
            )
        ] + [
            (
                self.state.feed_b,
                "Feed B",
                [235, 110, 30],
                [235, 110, 30, 240],
                self._feed_gen_b,
            )
            for _ in (1,)
            if need_b
            and (
                self.state.feed_b.map_payload_bytes is None
                or self.state.feed_b.map_payload_version != self.state.feed_b.spatial_version
            )
        ]

        if build_jobs and not self.controls_container.client.is_deleted:
            self._loading_row.visible = True

        try:
            for feed, label, rgb, stop_rgba, gen in build_jobs:
                ver = feed.spatial_version
                tables_snap = dict(feed.tables)
                payload_bytes, center_stats = await run.io_bound(
                    build_feed_spatial_payload_bytes,
                    tables_snap,
                    label,
                    rgb,
                    stop_rgba,
                    gen,
                )
                if feed.spatial_version == ver and feed.tables:
                    feed.map_payload_bytes = payload_bytes
                    feed.map_payload_center = center_stats
                    feed.map_payload_version = ver

            if seq != self._refresh_seq:
                return

            if need_a or need_b:
                self.state.touch()
            total_lat = 0.0
            total_lon = 0.0
            total_pts = 0
            for active, feed in ((need_a, self.state.feed_a), (need_b, self.state.feed_b)):
                if active and feed.map_payload_center:
                    ls, lo, cnt = feed.map_payload_center
                    total_lat += ls
                    total_lon += lo
                    total_pts += cnt

            sync_spec = {
                "session_id": self.state.session_id,
                "mode": self.map_mode,
                "overlay_top": self.overlay_top,
                "show_stops": bool(self.show_stops),
                "show_rail_ref": bool(self.show_rail_ref),
                "use_route_colors": bool(self.use_route_colors),
                "recenter": bool(recenter),
                "clear_highlight": bool(clear_highlight),
                "center_lat": (total_lat / total_pts) if total_pts > 0 else 34.0522,
                "center_lon": (total_lon / total_pts) if total_pts > 0 else -118.2437,
                "zoom": 10,
                "feeds": {
                    "feed_a": {
                        "active": need_a,
                        "loaded": bool(self.state.feed_a.tables),
                        "ver": self.state.feed_a.spatial_version,
                        "gen": self._feed_gen_a,
                    },
                    "feed_b": {
                        "active": need_b,
                        "loaded": bool(self.state.feed_b.tables),
                        "ver": self.state.feed_b.spatial_version,
                        "gen": self._feed_gen_b,
                    },
                },
            }
            run_js(
                self.controls_container,
                f"window.syncGtfsMap({json.dumps(sync_spec, separators=(',', ':'))});",
            )
        except Exception as exc:
            logger.exception("Failed to refresh map payload")
            if not self.controls_container.client.is_deleted:
                with self.controls_container:
                    ui.notify(f"Map update failed: {exc}", type="negative")
        finally:
            if seq == self._refresh_seq and not self.controls_container.client.is_deleted:
                self._loading_row.visible = False
