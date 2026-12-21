import json
import logging

from nicegui import background_tasks, run, ui

from gtfs_app.core.route_diff import compute_route_diff_bytes
from gtfs_app.state import AppState
from gtfs_app.ui.common import empty_state, run_js

logger = logging.getLogger(__name__)


class RouteSpatialDiffPanel:
    def __init__(self, state: AppState, on_open_feeds=None):
        self.state = state
        self.on_open_feeds = on_open_feeds

        self.compare_mode: str = "by_route"
        self.tolerance_m: int = 50
        self.split_by_direction: bool = False
        self.hide_unchanged: bool = False
        self.show_rail_ref: bool = False

        self._cache_key: tuple | None = None
        self._diff_seq: int = 0
        self._has_rendered_once: bool = False

        self.root = ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered")
        with self.root:
            with ui.row().classes("w-full items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("alt_route", color="primary").classes("text-xl")
                    ui.label("Route Spatial Diff").classes("text-base font-semibold")
                    self._loading_row = ui.row().classes("items-center gap-1.5 text-xs text-primary ml-2")
                    with self._loading_row:
                        ui.spinner(size="xs")
                        ui.label("Computing spatial diff...")
                    self._loading_row.visible = False

                self._header_actions = ui.row().classes("items-center gap-1")
                with self._header_actions:
                    ui.button(
                        "Sidebar",
                        icon="view_sidebar",
                        on_click=lambda: run_js(
                            self.root,
                            "window.toggleRouteDiffSidebar && window.toggleRouteDiffSidebar();"
                        ),
                    ).props("flat dense no-caps").tooltip("Show / Hide Route Diff Sidebar")
                    ui.button(
                        "Recenter",
                        icon="my_location",
                        on_click=lambda: run_js(
                            self.root,
                            "window.recenterRouteDiffMap && window.recenterRouteDiffMap();"
                        ),
                    ).props("flat dense no-caps").tooltip("Zoom to visible routes")

            self._controls_row = ui.row().classes("w-full items-center gap-4 flex-wrap")
            with self._controls_row:
                with ui.row().classes("items-center gap-1.5"):
                    ui.label("Match:").classes("text-xs font-medium text-slate-500 dark:text-slate-400")
                    ui.toggle(
                        {"by_route": "By Route", "whole_network": "Whole Network"},
                        value=self.compare_mode,
                        on_change=lambda e: self._set_compute_opt("compare_mode", e.value) if e.value else None,
                    ).props("dense no-caps unelevated toggle-color=primary")

                with ui.row().classes("items-center gap-1.5"):
                    ui.label("Tolerance:").classes("text-xs font-medium text-slate-500 dark:text-slate-400")
                    ui.toggle(
                        {25: "25m", 50: "50m", 100: "100m"},
                        value=self.tolerance_m,
                        on_change=lambda e: self._set_compute_opt("tolerance_m", int(e.value)) if e.value else None,
                    ).props("dense no-caps unelevated toggle-color=primary")

                self._split_dir_chk = ui.checkbox(
                    "Split by Direction",
                    value=self.split_by_direction,
                    on_change=lambda e: self._set_compute_opt("split_by_direction", bool(e.value)),
                ).props("dense")
                ui.checkbox(
                    "Hide Unchanged",
                    value=self.hide_unchanged,
                    on_change=lambda e: self._set_display_opt("hide_unchanged", bool(e.value)),
                ).props("dense")
                ui.checkbox(
                    "Metro Reference",
                    value=self.show_rail_ref,
                    on_change=lambda e: self._set_display_opt("show_rail_ref", bool(e.value)),
                ).props("dense")

            self._empty_card = ui.column().classes("w-full items-center text-center py-10 gap-3")
            with self._empty_card:
                empty_state(
                    "alt_route",
                    "Route Alignment Diff",
                    "Upload both Feed A and Feed B to compare route street alignments, extensions, and cutbacks "
                    "regardless of route_color or ID changes.",
                    self.on_open_feeds,
                )

            self._shell_container = ui.column().classes("w-full")
            with self._shell_container:
                ui.html(
                    """
                    <div id="gtfs-rdiff-shell">
                        <aside id="gtfs-rdiff-sidebar">
                            <div class="gtfs-rd-top">
                                <div class="gtfs-rd-summary" data-rd-summary></div>
                                <div class="gtfs-rd-filters" data-rd-filters></div>
                                <input type="search" class="gtfs-lp-search" placeholder="Search routes..." data-rd-search />
                                <div class="gtfs-rd-solo" data-rd-solo style="display:none;"></div>
                            </div>
                            <div class="gtfs-rd-list" data-rd-list>
                                <div class="gtfs-lp-empty">Upload both Feed A and Feed B to compare route alignments.</div>
                            </div>
                        </aside>
                        <div id="gtfs-rdiff-map-wrap">
                            <div id="gtfs-rdiff-map-container" style="position:absolute; inset:0;"></div>
                            <div id="gtfs-rdiff-legend">
                                <span><i style="background:#10B981;"></i>Added (Feed B)</span>
                                <span><i style="background:#EF4444;"></i>Removed (Feed A)</span>
                                <span><i style="background:#94A3B8;"></i>Unchanged</span>
                            </div>
                        </div>
                    </div>
                    """,
                    sanitize=False,
                ).classes("w-full")

        self.update_visibility()

    def _display_opts_dict(self) -> dict:
        return {
            "hide_unchanged": bool(self.hide_unchanged),
            "show_rail_ref": bool(self.show_rail_ref),
        }

    def update_visibility(self):
        both = bool(self.state.feed_a.tables and self.state.feed_b.tables)
        self._empty_card.visible = not both
        self._controls_row.visible = both
        self._shell_container.visible = both
        self._header_actions.visible = both

    def invalidate_cache(self):
        self._cache_key = None
        self.state.route_diff_bytes = b"{}"
        self.update_visibility()

    def _set_compute_opt(self, attr: str, val):
        if getattr(self, attr) == val:
            return
        setattr(self, attr, val)
        if attr == "compare_mode":
            self._split_dir_chk.set_enabled(self.compare_mode == "by_route")
        self._cache_key = None
        background_tasks.create(
            self.ensure_fresh(recenter=False),
            name="gtfs-route-diff-opt",
            context=self.root,
        )

    def _set_display_opt(self, attr: str, val: bool):
        setattr(self, attr, val)
        run_js(
            self.root,
            f"window.setRouteDiffDisplay && window.setRouteDiffDisplay({json.dumps(self._display_opts_dict())});"
        )

    async def ensure_fresh(self, recenter: bool = True):
        self.update_visibility()
        if not (self.state.feed_a.tables and self.state.feed_b.tables):
            return

        target_key = (
            self.state.feed_a.spatial_version,
            self.state.feed_b.spatial_version,
            self.tolerance_m,
            self.split_by_direction,
            self.compare_mode,
        )
        if self._cache_key == target_key and self.state.route_diff_bytes != b"{}":
            opts = self._display_opts_dict()
            if not self._has_rendered_once:
                opts["recenter"] = bool(recenter)
                self._has_rendered_once = True
                run_js(
                    self.root,
                    f"window.refreshRouteDiffMap && window.refreshRouteDiffMap({json.dumps(self.state.session_id)}, {json.dumps(opts)});"
                )
            else:
                run_js(
                    self.root,
                    f"window.setRouteDiffDisplay && window.setRouteDiffDisplay({json.dumps(opts)});"
                    "window.resizeRouteDiffMap && window.resizeRouteDiffMap();"
                )
            return

        self._diff_seq += 1
        seq = self._diff_seq
        if not self.root.client.is_deleted:
            self._loading_row.visible = True

        try:
            tables_a = dict(self.state.feed_a.tables)
            tables_b = dict(self.state.feed_b.tables)
            diff_bytes = await run.io_bound(
                compute_route_diff_bytes,
                tables_a,
                tables_b,
                self.tolerance_m,
                self.split_by_direction,
                self.compare_mode,
            )
            if seq != self._diff_seq:
                return
            self.state.route_diff_bytes = diff_bytes
            self._cache_key = target_key
            self._has_rendered_once = True
            self.state.touch()
            opts = self._display_opts_dict()
            opts["recenter"] = bool(recenter)
            run_js(
                self.root,
                f"window.refreshRouteDiffMap && window.refreshRouteDiffMap({json.dumps(self.state.session_id)}, {json.dumps(opts)});"
            )
        except Exception as exc:
            logger.exception("Failed to compute spatial route diff")
            if not self.root.client.is_deleted:
                with self.root:
                    ui.notify(f"Route spatial diff failed: {exc}", type="negative")
        finally:
            if seq == self._diff_seq and not self.root.client.is_deleted:
                self._loading_row.visible = False
