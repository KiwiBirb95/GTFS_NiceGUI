import json

import pandas as pd
from nicegui import background_tasks, run, ui

from gtfs_core import (GTFS_FALLBACK_KEYS, GTFS_PRIMARY_KEYS,
                       build_text_diff_html, compute_table_diff_duckdb,
                       sort_gtfs_filenames)
from state import AppState

PAGE_SIZE = 2000


class CrossFeedDiffPanel:
    def __init__(self, state: AppState, on_open_feeds=None):
        self.state = state
        self.on_open_feeds = on_open_feeds

        self.selected_file: str | None = None
        # self.diff_filter: str = "Only Diffs (Added / Removed / Modified)"
        self.diff_filter: str = "All Rows"
        self.match_key_choice: str = "auto"
        self.ignore_surrogate_ids: bool = True
        self.dedup_keys: bool = False
        self.page_num: int = 1
        self.grid_height: str = "auto"
        self.sync_scroll: bool = True
        self.active_tab: str = "grid"
        self.splitter_pct: float = 50.0

        # Cached DuckDB result for the currently selected table
        self._cached_file: str | None = None
        self._cached_key: tuple | None = None
        self._merged_df: pd.DataFrame | None = None
        self._df_a: pd.DataFrame | None = None
        self._df_b: pd.DataFrame | None = None
        self._summary: dict | None = None
        self._display_df: pd.DataFrame | None = None
        self._missing_state: tuple[bool, bool] | None = None
        self._diff_error: str | None = None
        self._grid_seq: int = 0
        self._match_select = None

        # Jump cursors & UI handles
        self._jump_cursors = {"ADDED": -1, "MODIFIED": -1, "REMOVED": -1}
        self._pending_scroll_idx: int | None = None
        self._pending_jump_note: str | None = None
        self._grid_a = None
        self._grid_b = None
        self._splitter = None
        self._status_label = None
        self._loading_row = None
        self._loading_label = None

        # Lazy text diff state
        self.text_file: str | None = None
        self.text_split: bool = True
        self.text_max_rows = 500
        self._text_diff_html: str | None = None
        self._text_diff_dirty: bool = True
        self._text_diff_seq: int = 0
        self._text_loading_row = None

        self.outer_container = ui.column().classes("w-full")
        with self.outer_container:
            self._render_outer()

    def invalidate_cache(self):
        self._cached_file = None
        self._cached_key = None
        self._merged_df = None
        self._summary = None
        self._diff_error = None
        self._missing_state = None
        self._text_diff_dirty = True
        self._text_diff_html = None

    def _current_cache_key(self) -> tuple:
        return (self.selected_file, self.match_key_choice, self.ignore_surrogate_ids, self.dedup_keys)

    def _get_match_options(self, filename: str | None) -> dict[str, str]:
        opts: dict[str, str] = {"auto": "Auto (Smart)"}
        tables_a = self.state.feed_a.tables
        tables_b = self.state.feed_b.tables
        if not filename or filename not in tables_a or filename not in tables_b:
            return opts
        cols_a = list(tables_a[filename].columns)
        cols_b = list(tables_b[filename].columns)
        common_cols = [c for c in cols_a if c in cols_b]
        common_set = set(common_cols)

        pks = [k for k in GTFS_PRIMARY_KEYS.get(filename, []) if k in common_set]
        if pks:
            opts[",".join(pks)] = f"{' + '.join(pks)} (Primary)"

        for cand in GTFS_FALLBACK_KEYS.get(filename, []):
            if all(c in common_set for c in cand):
                val = ",".join(cand)
                if val not in opts:
                    opts[val] = f"{' + '.join(cand)} (Preset)"

        for c in common_cols:
            if c not in opts:
                opts[c] = c
        return opts

    def _grid_height_css(self) -> str:
        if str(self.grid_height) == "auto":
            return "calc(100vh - 285px)"
        return f"{int(self.grid_height)}px"

    def _text_diff_height_css(self) -> str:
        return "calc(100vh - 265px)"

    def _sync_scroll_js(self, force_disable: bool = False):
        enabled = False if force_disable else (self.sync_scroll and self.active_tab == "grid")
        self._run_js(f"window.setupGtfsDiffScrollSync({str(enabled).lower()});")

    async def ensure_fresh(self):
        if self.state.feed_a.tables and self.state.feed_b.tables:
            if self.active_tab == "grid":
                if self._cached_key != self._current_cache_key() or (
                    self._merged_df is None and self._missing_state is None and self._diff_error is None
                ):
                    await self._ensure_diff_computed()
                elif self._grid_a is not None and self._grid_b is not None:
                    self._sync_scroll_js()
            elif self._text_diff_dirty or self._text_diff_html is None:
                await self._ensure_text_diff_computed()

    def rebuild(self):
        self._render_outer.refresh()

    @ui.refreshable_method
    def _render_outer(self):
        self._grid_a = None
        self._grid_b = None
        self._splitter = None
        self._loading_row = None
        self._loading_label = None
        self._text_loading_row = None
        self._match_select = None

        tables_a = self.state.feed_a.tables
        tables_b = self.state.feed_b.tables
        if not tables_a or not tables_b:
            self._sync_scroll_js(force_disable=True)
            self._render_empty_state(bool(tables_a), bool(tables_b))
            return

        all_files = sort_gtfs_filenames(set(tables_a.keys()) | set(tables_b.keys()))
        if self.selected_file not in all_files:
            self.selected_file = all_files[0]
        if self.text_file not in all_files:
            self.text_file = all_files[0]

        with ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered"):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                with ui.row().classes("items-center gap-3 flex-wrap"):
                    with ui.row().classes("items-center gap-2"):
                        ui.icon("compare_arrows", color="primary").classes("text-xl")
                        ui.label("Cross-Feed Comparison").classes("text-base font-semibold")

                    with ui.tabs(
                        value=self.active_tab,
                        on_change=self._on_subtab_change,
                    ).props("dense no-caps indicator-color=primary") as tabs:
                        t_grid = ui.tab("grid", label="Table Diff", icon="table_chart")
                        t_text = ui.tab("text", label="Text Diff", icon="difference")

                with ui.row().classes("items-center gap-1"):
                    ui.button(
                        "Refresh",
                        icon="refresh",
                        on_click=self._force_recompute,
                    ).props("flat dense no-caps")

            with ui.tab_panels(tabs, value=self.active_tab, animated=False).classes(
                "w-full bg-transparent"
            ):
                with ui.tab_panel(t_grid).classes("p-0 pt-2 gap-2"):
                    with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                        ui.select(
                            options=all_files,
                            value=self.selected_file,
                            label="GTFS Table",
                            on_change=self._on_file_change,
                        ).classes("w-48").props("outlined dense")

                        match_opts = self._get_match_options(self.selected_file)
                        if self.match_key_choice not in match_opts:
                            self.match_key_choice = "auto"
                        self._match_select = (
                            ui.select(
                                options=match_opts,
                                value=self.match_key_choice,
                                label="Match By",
                                on_change=self._on_match_change,
                            )
                            .classes("w-52")
                            .props("outlined dense")
                            .mark("compare-match-by")
                        )

                        ui.switch(
                            "Ignore IDs",
                            value=self.ignore_surrogate_ids,
                            on_change=self._on_ignore_ids_change,
                        ).props("dense").tooltip(
                            "Ignore primary ID column(s) when matching by another column"
                        ).mark("compare-ignore-ids")

                        ui.switch(
                            "Deduplicate",
                            value=self.dedup_keys,
                            on_change=self._on_dedup_change,
                        ).props("dense").tooltip(
                            "Keep only the first occurrence of duplicate match keys"
                        ).mark("compare-dedup")

                        ui.toggle(
                            {
                                "Only Diffs (Added / Removed / Modified)": "Diffs",
                                "Modified Only": "Modified",
                                "Added / Removed Only": "Add / Del",
                                "All Rows": "All",
                            },
                            value=self.diff_filter,
                            on_change=lambda e: self._on_filter_change(e) if e.value else None,
                        ).props("dense no-caps unelevated toggle-color=primary")

                        ui.select(
                            options={
                                "auto": "Auto (Fill View)",
                                "650": "Compact (650px)",
                                "900": "Tall (900px)",
                                "1200": "Extra Tall (1200px)",
                            },
                            value=str(self.grid_height),
                            label="Height",
                            on_change=self._on_height_change,
                        ).classes("w-40").props("outlined dense")

                        ui.switch(
                            "Sync Scroll",
                            value=self.sync_scroll,
                            on_change=self._on_sync_scroll_change,
                        ).props("dense").mark("compare-sync-scroll")

                        with ui.row().classes("items-center gap-1 ml-auto"):
                            ui.button(
                                "Export CSV",
                                icon="download",
                                on_click=self._export_diff_csv,
                            ).props("flat dense no-caps").tooltip("Download filtered diff rows as CSV")
                            ui.button(
                                "Auto-Size Cols",
                                icon="view_column",
                                on_click=self._autosize_columns,
                            ).props("flat dense no-caps").tooltip("Fit column widths to content")
                            ui.button(
                                "Reset Split",
                                icon="vertical_split",
                                on_click=self._reset_split,
                            ).props("flat dense no-caps").tooltip("Reset 50/50 split")

                    self._loading_row = ui.row().classes("items-center gap-2 py-2")
                    with self._loading_row:
                        ui.spinner(size="sm")
                        self._loading_label = ui.label(f"Running DuckDB diff on {self.selected_file}...").classes(
                            "text-sm text-slate-500 dark:text-slate-400"
                        )
                    self._loading_row.visible = False

                    self.grid_diff_body = ui.column().classes("w-full gap-2")
                    with self.grid_diff_body:
                        self._render_grid_body()

                with ui.tab_panel(t_text).classes("p-0 pt-2 gap-2"):
                    with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                        ui.select(
                            options=all_files,
                            value=self.text_file,
                            label="Table",
                            on_change=lambda e: self._update_text_diff(file=e.value),
                        ).classes("w-52").props("outlined dense")

                        ui.toggle(
                            ["Split (Side-by-Side)", "Unified (Inline)"],
                            value="Split (Side-by-Side)" if self.text_split else "Unified (Inline)",
                            on_change=lambda e: self._update_text_diff(
                                split=(e.value == "Split (Side-by-Side)")
                            )
                            if e.value
                            else None,
                        ).props("dense no-caps unelevated toggle-color=primary")

                        ui.select(
                            options=[100, 500, 1000, 5000, "All"],
                            value=self.text_max_rows,
                            label="Max Rows",
                            on_change=lambda e: self._update_text_diff(max_rows=e.value),
                        ).classes("w-36").props("outlined dense")

                    self._text_loading_row = ui.row().classes("items-center gap-2 py-2")
                    with self._text_loading_row:
                        ui.spinner(size="sm")
                        ui.label("Computing text diff...").classes("text-sm text-slate-500 dark:text-slate-400")
                    self._text_loading_row.visible = False

                    self.text_diff_body = ui.column().classes("w-full").style(
                        f"--text-diff-max-h: {self._text_diff_height_css()};"
                    )
                    with self.text_diff_body:
                        self._render_text_diff_view()

        ui.timer(0.05, self._ensure_diff_computed, once=True)
        if self.active_tab == "text" and (self._text_diff_dirty or self._text_diff_html is None):
            background_tasks.create(
                self._ensure_text_diff_computed(),
                name="gtfs-text-diff",
                context=self.outer_container,
            )

    def _render_empty_state(self, has_a: bool, has_b: bool):
        with ui.card().classes("w-full app-card p-8 items-center text-center gap-3").props("flat bordered"):
            ui.icon("compare_arrows", color="primary").classes("text-4xl opacity-80")
            ui.label("Cross-Feed Comparison").classes("text-lg font-semibold")
            ui.label(
                "Load both Feed A and Feed B GTFS archives to compare schema changes, added/removed records, and field-level diffs side by side."
            ).classes("text-sm text-slate-500 dark:text-slate-400 max-w-xl")
            with ui.row().classes("items-center gap-3 flex-wrap justify-center mt-1"):
                for label, ok in [("Feed A", has_a), ("Feed B", has_b)]:
                    cls = (
                        "app-pill bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20"
                        if ok
                        else "app-pill bg-slate-500/10 text-slate-600 dark:text-slate-400 border border-[var(--app-border)]"
                    )
                    with ui.row().classes(f"items-center gap-1.5 {cls}"):
                        ui.icon("check_circle" if ok else "radio_button_unchecked").classes("text-sm")
                        ui.label(f"{label}: {'Loaded' if ok else 'Pending'}").classes("text-xs font-medium")
            if self.on_open_feeds:
                ui.button(
                    "Open Feeds Bar",
                    icon="folder_zip",
                    color="primary",
                    on_click=self.on_open_feeds,
                ).props("unelevated no-caps dense").classes("mt-1")

    def _autosize_columns(self):
        if self._grid_a is not None:
            self._grid_a.run_grid_method("autoSizeAllColumns")
        if self._grid_b is not None:
            self._grid_b.run_grid_method("autoSizeAllColumns")

    def _reset_split(self):
        self.splitter_pct = 50.0
        if self._splitter is not None:
            self._splitter.value = 50.0

    def _run_js(self, code: str):
        client = self.outer_container.client
        if not client.is_deleted:
            client.run_javascript(code)

    def _on_subtab_change(self, e):
        self.active_tab = e.value
        self._sync_scroll_js()
        if self.active_tab == "grid":
            if self._cached_file != self.selected_file or (
                self._merged_df is None and self._missing_state is None and self._diff_error is None
            ):
                background_tasks.create(
                    self._ensure_diff_computed(),
                    name="gtfs-table-diff",
                    context=self.outer_container,
                )
        elif self._text_diff_dirty or self._text_diff_html is None:
            background_tasks.create(
                self._ensure_text_diff_computed(),
                name="gtfs-text-diff",
                context=self.outer_container,
            )

    def _on_sync_scroll_change(self, e):
        self.sync_scroll = bool(e.value)
        self._sync_scroll_js()

    async def _force_recompute(self):
        self.invalidate_cache()
        await self._ensure_diff_computed()
        if self.active_tab == "text":
            await self._ensure_text_diff_computed()

    async def _on_file_change(self, e):
        self.selected_file = e.value
        self.match_key_choice = "auto"
        if self._match_select is not None:
            self._match_select.options = self._get_match_options(self.selected_file)
            self._match_select.value = "auto"
            self._match_select.update()
        self.page_num = 1
        self._jump_cursors = {"ADDED": -1, "MODIFIED": -1, "REMOVED": -1}
        self._cached_file = None
        self._cached_key = None
        self._merged_df = None
        self._summary = None
        self._diff_error = None
        self._missing_state = None
        await self._ensure_diff_computed()

    async def _on_match_change(self, e):
        val = e.value or "auto"
        if val == self.match_key_choice:
            return
        self.match_key_choice = val
        self.page_num = 1
        self._jump_cursors = {"ADDED": -1, "MODIFIED": -1, "REMOVED": -1}
        self._cached_key = None
        await self._ensure_diff_computed()

    async def _on_ignore_ids_change(self, e):
        self.ignore_surrogate_ids = bool(e.value)
        self.page_num = 1
        self._jump_cursors = {"ADDED": -1, "MODIFIED": -1, "REMOVED": -1}
        self._cached_key = None
        await self._ensure_diff_computed()

    async def _on_dedup_change(self, e):
        self.dedup_keys = bool(e.value)
        self.page_num = 1
        self._jump_cursors = {"ADDED": -1, "MODIFIED": -1, "REMOVED": -1}
        self._cached_key = None
        await self._ensure_diff_computed()

    def _export_diff_csv(self):
        if self._display_df is None or self._display_df.empty:
            ui.notify("No diff rows to export.", type="warning")
            return
        max_export = 50_000
        truncated = len(self._display_df) > max_export
        export_df = self._display_df.head(max_export).drop(columns=["_occ"], errors="ignore")
        csv_bytes = export_df.to_csv(index=False).encode("utf-8-sig")
        base = (self.selected_file or "gtfs_table").rsplit(".", 1)[0]
        ui.download(csv_bytes, filename=f"{base}_diff.csv")
        if truncated:
            ui.notify(f"Exported first {max_export:,} rows (filtered total: {len(self._display_df):,}).", type="info")

    def _on_filter_change(self, e):
        self.diff_filter = e.value
        self.page_num = 1
        self._jump_cursors = {"ADDED": -1, "MODIFIED": -1, "REMOVED": -1}
        self._render_grid_body.refresh()

    def _on_height_change(self, e):
        self.grid_height = str(e.value)
        if self._grid_a is not None and self._grid_b is not None:
            h_css = self._grid_height_css()
            self._grid_a.style(f"height: {h_css}; min-height: 580px; width: 100%;")
            self._grid_b.style(f"height: {h_css}; min-height: 580px; width: 100%;")
        else:
            self._render_grid_body.refresh()

    async def _ensure_diff_computed(self):
        if not self.selected_file:
            return
        tables_a = self.state.feed_a.tables
        tables_b = self.state.feed_b.tables
        if not tables_a or not tables_b:
            return

        self._missing_state = None
        self._diff_error = None

        in_a = self.selected_file in tables_a
        in_b = self.selected_file in tables_b
        if not in_a or not in_b:
            self._merged_df = None
            self._missing_state = (in_a, in_b)
            self._render_grid_body.refresh()
            return

        target_key = self._current_cache_key()
        if self._cached_key == target_key and self._merged_df is not None:
            self._render_grid_body.refresh()
            return

        self._grid_seq += 1
        seq = self._grid_seq
        target_file = self.selected_file
        df_a_in = tables_a[target_file]
        df_b_in = tables_b[target_file]
        explicit_keys = (
            None
            if self.match_key_choice == "auto"
            else [k for k in self.match_key_choice.split(",") if k]
        )
        ignore_ids = self.ignore_surrogate_ids
        dedup_flag = self.dedup_keys
        auto_fb = self.match_key_choice == "auto"

        if self._loading_label is not None:
            self._loading_label.set_text(f"Running DuckDB diff on {target_file}...")
        if self._loading_row is not None:
            self._loading_row.visible = True
        try:
            merged_df, df_a, df_b, summary, err = await run.io_bound(
                compute_table_diff_duckdb,
                df_a_in,
                df_b_in,
                target_file,
                match_keys=explicit_keys,
                ignore_surrogate_ids=ignore_ids,
                dedup=dedup_flag,
                auto_fallback=auto_fb,
            )
        finally:
            if self._loading_row is not None:
                self._loading_row.visible = False

        if seq != self._grid_seq:
            return

        if err:
            self._merged_df = None
            self._diff_error = err["error"]
            self._render_grid_body.refresh()
            return

        self._cached_file = target_file
        self._cached_key = target_key
        self._merged_df = merged_df
        self._df_a = df_a
        self._df_b = df_b
        self._summary = summary
        self._render_grid_body.refresh()

    def _get_filtered_df(self) -> pd.DataFrame:
        m = self._merged_df
        if self.diff_filter == "Only Diffs (Added / Removed / Modified)":
            sub = m[m["_diff_status"].isin(["ADDED", "REMOVED", "MODIFIED"])]
        elif self.diff_filter == "Modified Only":
            sub = m[m["_diff_status"] == "MODIFIED"]
        elif self.diff_filter == "Added / Removed Only":
            sub = m[m["_diff_status"].isin(["ADDED", "REMOVED"])]
        else:
            sub = m
        return sub.reset_index(drop=True)

    @ui.refreshable_method
    def _render_grid_body(self):
        scroll_to_local_idx = self._pending_scroll_idx
        jump_note = self._pending_jump_note
        self._pending_scroll_idx = None
        self._pending_jump_note = None

        self._grid_a = None
        self._grid_b = None
        self._splitter = None

        if self._missing_state is not None:
            in_a, _in_b = self._missing_state
            self._sync_scroll_js(force_disable=True)
            if not in_a:
                ui.label(f"`{self.selected_file}` is missing from Feed A (all rows added in Feed B).").classes(
                    "text-amber-600 dark:text-amber-400 font-medium text-sm"
                )
            else:
                ui.label(f"`{self.selected_file}` is missing from Feed B (all rows removed in Feed B).").classes(
                    "text-amber-600 dark:text-amber-400 font-medium text-sm"
                )
            return

        if self._diff_error:
            self._sync_scroll_js(force_disable=True)
            ui.label(self._diff_error).classes("text-red-600 dark:text-red-400 text-sm")
            return

        if self._merged_df is None or self._summary is None:
            return

        summary = self._summary
        display_df = self._get_filtered_df()
        self._display_df = display_df
        total_rows = len(display_df)
        total_pages = max(1, (total_rows - 1) // PAGE_SIZE + 1)
        self.page_num = max(1, min(self.page_num, total_pages))

        added_idx = display_df.index[display_df["_diff_status"] == "ADDED"].tolist()
        mod_idx = display_df.index[display_df["_diff_status"] == "MODIFIED"].tolist()
        rem_idx = display_df.index[display_df["_diff_status"] == "REMOVED"].tolist()

        # Auto-match notice banner
        if summary.get("auto_note"):
            ui.label(f"Smart Match: {summary['auto_note']}").classes(
                "w-full text-xs font-medium bg-amber-500/10 text-amber-800 dark:text-amber-300 border border-amber-500/30 px-3 py-1.5 rounded-lg"
            ).mark("compare-auto-note")

        # Schema differences banner
        if summary["added_cols"] or summary["removed_cols"]:
            notes = []
            if summary["added_cols"]:
                notes.append(f"Added cols in Feed B: {', '.join(summary['added_cols'])}")
            if summary["removed_cols"]:
                notes.append(f"Missing cols in Feed B: {', '.join(summary['removed_cols'])}")
            ui.label(" | ".join(notes)).classes(
                "w-full text-xs bg-blue-500/10 text-blue-700 dark:text-blue-300 border border-blue-500/20 px-3 py-1.5 rounded-lg"
            )

        # Metrics + Quick Jump + Pagination Strip
        start_idx = (self.page_num - 1) * PAGE_SIZE
        end_idx = min(start_idx + PAGE_SIZE, total_rows)
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            ui.label(f"Keys: {', '.join(summary['keys'])}").classes(
                "app-pill text-xs bg-slate-500/10 text-slate-700 dark:text-slate-300 border border-[var(--app-border)]"
            )
            if summary.get("ignored_cols"):
                ui.label(f"Ignoring: {', '.join(summary['ignored_cols'])}").classes(
                    "app-pill text-xs bg-slate-500/10 text-slate-500 dark:text-slate-400 border border-[var(--app-border)]"
                ).mark("compare-ignored-pill")
            ui.label(f"+{summary['added']:,} Added").classes(
                "app-pill tabular-nums text-xs bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20"
            )
            ui.label(f"-{summary['removed']:,} Removed").classes(
                "app-pill tabular-nums text-xs bg-red-500/10 text-red-700 dark:text-red-300 border border-red-500/20"
            )
            ui.label(f"~{summary['modified']:,} Modified").classes(
                "app-pill tabular-nums text-xs bg-amber-500/10 text-amber-700 dark:text-amber-300 border border-amber-500/20"
            )
            ui.label(f"={summary['unchanged']:,} Same").classes(
                "app-pill tabular-nums text-xs bg-slate-500/10 text-slate-600 dark:text-slate-400 border border-[var(--app-border)]"
            )

            if added_idx or mod_idx or rem_idx:
                ui.separator().props("vertical").classes("h-5 mx-1")
                ui.button(
                    f"Next Added ({len(added_idx):,})",
                    on_click=lambda: self._jump_to("ADDED", added_idx),
                ).props("outline dense no-caps color=positive").set_enabled(bool(added_idx))
                ui.button(
                    f"Next Modified ({len(mod_idx):,})",
                    on_click=lambda: self._jump_to("MODIFIED", mod_idx),
                ).props("outline dense no-caps color=warning").set_enabled(bool(mod_idx))
                ui.button(
                    f"Next Removed ({len(rem_idx):,})",
                    on_click=lambda: self._jump_to("REMOVED", rem_idx),
                ).props("outline dense no-caps color=negative").set_enabled(bool(rem_idx))

            if total_rows > 0:
                with ui.row().classes("items-center gap-2 ml-auto"):
                    if total_pages > 1:
                        ui.button("Prev", on_click=lambda: self._goto_page(self.page_num - 1)).props(
                            "flat dense no-caps"
                        ).set_enabled(self.page_num > 1)
                        ui.number(
                            label=f"Page / {total_pages:,}",
                            value=self.page_num,
                            min=1,
                            max=total_pages,
                            step=1,
                            on_change=lambda e: self._goto_page(int(e.value)) if e.value else None,
                        ).classes("w-28").props("outlined dense")
                        ui.button("Next", on_click=lambda: self._goto_page(self.page_num + 1)).props(
                            "flat dense no-caps"
                        ).set_enabled(self.page_num < total_pages)

                    status_text = (
                        jump_note
                        if jump_note
                        else f"Rows {start_idx + 1:,}–{end_idx:,} of {total_rows:,}"
                    )
                    self._status_label = ui.label(status_text).classes(
                        "text-xs text-slate-500 dark:text-slate-400 tabular-nums"
                    )

        if total_rows == 0:
            self._sync_scroll_js(force_disable=True)
            ui.label("No rows match the selected filter.").classes(
                "text-sm text-slate-500 dark:text-slate-400 mt-2"
            )
            return

        # Slice page and build AG Grid rows
        page_df = display_df.iloc[start_idx:end_idx]
        keys = summary["keys"]
        compare_cols = summary["compare_cols"]
        a_cols_orig = [c for c in self._df_a.columns if c not in keys]
        b_cols_orig = [c for c in self._df_b.columns if c not in keys]

        rows_a, rows_b = self._build_aggrid_rows(page_df, keys, compare_cols, a_cols_orig, b_cols_orig)
        col_defs_a = self._build_col_defs(keys + a_cols_orig, compare_cols, keys)
        col_defs_b = self._build_col_defs(keys + b_cols_orig, compare_cols, keys)
        h_css = self._grid_height_css()

        grid_common = {
            "suppressFieldDotNotation": True,
            "animateRows": False,
            "rowHeight": 32,
            "headerHeight": 36,
            "defaultColDef": {
                "resizable": True,
                "sortable": True,
                "filter": True,
                "minWidth": 115,
                "width": 150,
            },
        }

        self._splitter = ui.splitter(
            value=self.splitter_pct,
            limits=(20, 80),
            on_change=lambda e: setattr(self, "splitter_pct", float(e.value)),
        ).classes("w-full")

        with self._splitter.before:
            with ui.column().classes("w-full min-w-0 pr-1.5 gap-1"):
                with ui.row().classes("w-full items-center justify-between px-1"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.element("span").classes("inline-block w-2 h-2 rounded-full bg-feed-a")
                        ui.label("Feed A").classes("text-xs font-semibold")
                    ui.label(f"{len(rows_a):,} rows on page").classes(
                        "text-xs text-slate-500 dark:text-slate-400 tabular-nums"
                    )
                self._grid_a = (
                    ui.aggrid(
                        {
                            **grid_common,
                            "columnDefs": col_defs_a,
                            "rowData": rows_a,
                            "rowClassRules": {
                                "diff-removed": 'data.__status === "REMOVED"',
                                "diff-placeholder": 'data.__status === "ADDED"',
                            },
                        },
                        auto_size_columns=False,
                    )
                    .classes("diff-grid-a w-full")
                    .style(f"height: {h_css}; min-height: 580px; width: 100%;")
                )
                self._grid_a.on("gridReady", lambda: self._sync_scroll_js())

        with self._splitter.after:
            with ui.column().classes("w-full min-w-0 pl-1.5 gap-1"):
                with ui.row().classes("w-full items-center justify-between px-1"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.element("span").classes("inline-block w-2 h-2 rounded-full bg-feed-b")
                        ui.label("Feed B").classes("text-xs font-semibold")
                    ui.label(f"{len(rows_b):,} rows on page").classes(
                        "text-xs text-slate-500 dark:text-slate-400 tabular-nums"
                    )
                self._grid_b = (
                    ui.aggrid(
                        {
                            **grid_common,
                            "columnDefs": col_defs_b,
                            "rowData": rows_b,
                            "rowClassRules": {
                                "diff-added": 'data.__status === "ADDED"',
                                "diff-placeholder": 'data.__status === "REMOVED"',
                            },
                        },
                        auto_size_columns=False,
                    )
                    .classes("diff-grid-b w-full")
                    .style(f"height: {h_css}; min-height: 580px; width: 100%;")
                )
                self._grid_b.on("gridReady", lambda: self._sync_scroll_js())

        self._sync_scroll_js()
        if scroll_to_local_idx is not None:
            ui.timer(0.15, lambda idx=scroll_to_local_idx: self._scroll_both(idx), once=True)

    def _build_col_defs(
        self,
        cols: list[str],
        compare_cols: list[str],
        keys: list[str] | None = None,
    ) -> list[dict]:
        compare_set = set(compare_cols)
        key_set = set(keys or [])
        pin_keys = len(cols) > 3
        defs = []
        for c in cols:
            col_def: dict = {"headerName": c, "field": c}
            if pin_keys and c in key_set:
                col_def["pinned"] = "left"
            if c in compare_set:
                needle = json.dumps(f"|{c}|")
                col_def["cellClassRules"] = {
                    "diff-modified": f'data.__status === "MODIFIED" && data.__changed && data.__changed.includes({needle})'
                }
            defs.append(col_def)
        return defs

    def _build_aggrid_rows(
        self,
        page_df: pd.DataFrame,
        keys: list[str],
        compare_cols: list[str],
        a_cols: list[str],
        b_cols: list[str],
    ):
        rows_a = []
        rows_b = []
        statuses = page_df["_diff_status"].tolist()

        # Vectorized extraction for speed
        key_data = {k: page_df[k].fillna("").astype(str).tolist() for k in keys}
        a_data = {c: page_df[f"a_{c}"].fillna("— [Not in Feed A] —").astype(str).tolist() for c in a_cols}
        b_data = {c: page_df[f"b_{c}"].fillna("— [Removed in Feed B] —").astype(str).tolist() for c in b_cols}
        raw_a = {c: page_df[f"a_{c}"].tolist() for c in compare_cols}
        raw_b = {c: page_df[f"b_{c}"].tolist() for c in compare_cols}

        for i, st_val in enumerate(statuses):
            changed_str = ""
            if st_val == "MODIFIED":
                diff_cols = [c for c in compare_cols if raw_a[c][i] != raw_b[c][i]]
                if diff_cols:
                    changed_str = "|" + "|".join(diff_cols) + "|"

            ra = {"__status": st_val, "__changed": changed_str}
            rb = {"__status": st_val, "__changed": changed_str}
            for k in keys:
                ra[k] = key_data[k][i]
                rb[k] = key_data[k][i]
            for c in a_cols:
                ra[c] = a_data[c][i]
            for c in b_cols:
                rb[c] = b_data[c][i]
            rows_a.append(ra)
            rows_b.append(rb)

        return rows_a, rows_b

    def _goto_page(self, new_page: int):
        if new_page != self.page_num:
            self.page_num = new_page
            self._render_grid_body.refresh()

    def _scroll_both(self, local_idx: int):
        if self._grid_a is not None:
            self._grid_a.run_grid_method("ensureIndexVisible", local_idx, "middle")
        if self._grid_b is not None:
            self._grid_b.run_grid_method("ensureIndexVisible", local_idx, "middle")

    def _jump_to(self, status_type: str, indices: list[int]):
        if not indices:
            return
        cur = (self._jump_cursors[status_type] + 1) % len(indices)
        self._jump_cursors[status_type] = cur
        target_global = indices[cur]
        target_page = (target_global // PAGE_SIZE) + 1
        local_idx = target_global % PAGE_SIZE
        note = f"Jumped to {status_type} #{cur + 1:,}/{len(indices):,} (Row {target_global + 1:,}, Page {target_page:,})"

        if target_page != self.page_num:
            self.page_num = target_page
            self._pending_scroll_idx = local_idx
            self._pending_jump_note = note
            self._render_grid_body.refresh()
        else:
            if self._status_label is not None:
                self._status_label.text = note
            self._scroll_both(local_idx)

    # --- Lazy Text Diff Tab ---
    def _update_text_diff(self, file=None, split=None, max_rows=None):
        if file is not None:
            self.text_file = file
        if split is not None:
            self.text_split = split
        if max_rows is not None:
            self.text_max_rows = max_rows
        self._text_diff_dirty = True
        self._text_diff_html = None
        if self.active_tab == "text":
            background_tasks.create(
                self._ensure_text_diff_computed(),
                name="gtfs-text-diff",
                context=self.outer_container,
            )

    async def _ensure_text_diff_computed(self):
        if not self.text_file or not hasattr(self, "text_diff_body"):
            return
        tables_a = self.state.feed_a.tables
        tables_b = self.state.feed_b.tables
        if not tables_a or not tables_b:
            return

        self._text_diff_seq += 1
        seq = self._text_diff_seq
        snap_a = dict(tables_a)
        snap_b = dict(tables_b)
        target_file = self.text_file
        split_view = self.text_split
        max_rows = self.text_max_rows

        if self._text_loading_row is not None:
            self._text_loading_row.visible = True
        try:
            diff_html = await run.io_bound(
                build_text_diff_html,
                snap_a,
                snap_b,
                target_file,
                split_view=split_view,
                max_rows=max_rows,
            )
        finally:
            if self._text_loading_row is not None:
                self._text_loading_row.visible = False

        if seq != self._text_diff_seq:
            return
        self._text_diff_html = diff_html
        self._text_diff_dirty = False
        self.text_diff_body.style(f"--text-diff-max-h: {self._text_diff_height_css()};")
        self._render_text_diff_view.refresh()

    @ui.refreshable_method
    def _render_text_diff_view(self):
        if self._text_diff_html:
            ui.html(self._text_diff_html, sanitize=False).classes("w-full")
