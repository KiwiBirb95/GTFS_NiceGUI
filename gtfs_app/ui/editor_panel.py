import pandas as pd
from nicegui import run, ui

from gtfs_app.core.common import parse_time_sec
from gtfs_app.core.editing import (cascade_frequencies_all, cascade_frequencies_band, cascade_stop_times_inter,
                                   cascade_stop_times_intra)
from gtfs_app.core.feed_io import reload_single_table_from_bytes, sort_gtfs_filenames
from gtfs_app.state import AppState
from gtfs_app.ui.validator_panel import render_validator_section

EDITOR_PAGE_SIZE = 1000


class FeedEditorPanel:
    def __init__(self, state: AppState, prefix: str):
        self.state = state
        self.prefix = prefix
        self.active_file: str | None = None
        self.page_num: int = 1
        self.search_text: str = ""

        # Stop-times cascader filter state
        self.filter_stop_times_enabled: bool = True
        self.filtered_trip_ids: list[str] | None = None
        self.casc_mode: str = "Single Trip (Stop-to-Stop)"
        self.casc_trip: str | None = None
        self.casc_route: str | None = None
        self.casc_downstream: bool = True

        # Active AG Grid reference & refresh state
        self._grid = None
        self._table_mounted: bool = False

        self.root = ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered")
        with self.root:
            self._render_panel()

    def rebuild(self):
        self._render_panel.refresh()

    @ui.refreshable_method
    def _render_panel(self):
        self._grid = None
        self._table_mounted = False
        feed = self.state.get_feed(self.prefix)
        dot_cls = "bg-feed-a" if self.prefix == "feed_a" else "bg-feed-b"

        with ui.row().classes("w-full items-center justify-between gap-2"):
            with ui.row().classes("items-center gap-2"):
                ui.element("span").classes(f"inline-block w-2.5 h-2.5 rounded-full {dot_cls}")
                ui.label(f"{feed.label} Editor").classes("text-base font-semibold")
            if feed.tables:
                ui.label(f"{len(feed.tables)} files").classes(
                    "app-pill tabular-nums text-xs bg-slate-500/10 text-slate-600 dark:text-slate-300 border border-[var(--app-border)]"
                )

        if not feed.tables:
            ui.label(f"Upload a GTFS ZIP for {feed.label} above to inspect and edit tables.").classes(
                "text-sm text-slate-500 dark:text-slate-400"
            )
            return

        sorted_files = sort_gtfs_filenames(feed.tables.keys())
        if self.active_file not in sorted_files:
            self.active_file = sorted_files[0]
            self.page_num = 1
            self.search_text = ""

        # Validator panel
        render_validator_section(self.state, self.prefix)

        # File selector tabs (lazy: only active file grid is mounted!)
        with ui.tabs(
            value=self.active_file,
            on_change=lambda e: self._switch_file(e.value),
        ).classes("w-full").props("dense no-caps outside-arrows mobile-arrows align=left"):
            for fname in sorted_files:
                ui.tab(fname)

        with ui.column().classes("w-full gap-2 mt-1"):
            self._render_active_table()
        self._table_mounted = True

        ui.separator().classes("my-1")
        dl_url = f"/api/download-gtfs/{self.state.session_id}/{self.prefix}"
        ui.button(
            f"Download Updated GTFS ZIP ({self.prefix.upper()})",
            icon="download",
            color="primary",
            on_click=lambda: ui.download(dl_url),
        ).classes("w-full").props("no-caps unelevated")

    def _switch_file(self, filename: str):
        if filename != self.active_file:
            self.active_file = filename
            self.page_num = 1
            self.search_text = ""
            self._render_active_table.refresh()

    def refresh_active_table(self):
        if self._table_mounted:
            self._render_active_table.refresh()

    @ui.refreshable_method
    def _render_active_table(self):
        feed = self.state.get_feed(self.prefix)
        filename = self.active_file
        if not filename or filename not in feed.tables:
            return

        df = feed.tables[filename]

        # --- Toolbar: Info, Clear Column, Reset, Add/Delete Row ---
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            ui.label(f"{filename} — {len(df):,} rows × {len(df.columns)} cols").classes(
                "text-sm font-mono text-slate-600 dark:text-slate-300 mr-auto tabular-nums"
            )

            if len(df.columns) > 0:
                col_select = ui.select(
                    options=df.columns.tolist(),
                    value=df.columns[0],
                    label="Column",
                ).classes("w-44").props("outlined dense")

                ui.button(
                    "Clear Col",
                    on_click=lambda: self._clear_column(filename, col_select.value),
                ).props("outline dense no-caps")

            ui.button("Reset Table", on_click=lambda: self._reset_table(filename)).props(
                "outline dense no-caps color=warning"
            )
            ui.button("+ Row", on_click=lambda: self._add_row(filename)).props(
                "outline dense no-caps color=positive"
            )
            ui.button("Delete Selected", on_click=lambda: self._delete_selected(filename)).props(
                "outline dense no-caps color=negative"
            )
            ui.button(
                "Fit Cols",
                icon="view_column",
                on_click=self._fit_columns,
            ).props("flat dense no-caps").tooltip("Auto-size columns to content")

        # --- Inline Cascaders ---
        self.filtered_trip_ids = None
        if filename == "stop_times.txt":
            self._render_stop_times_cascader(feed)
        elif filename == "frequencies.txt":
            self._render_frequencies_cascader(feed)

        # --- Prepare Slice (Filtered / Searched / Paginated) ---
        working_df = feed.tables[filename]

        if (
            filename == "stop_times.txt"
            and self.filter_stop_times_enabled
            and self.filtered_trip_ids is not None
            and "trip_id" in working_df.columns
        ):
            working_df = working_df[working_df["trip_id"].isin(self.filtered_trip_ids)]
            if "stop_sequence" in working_df.columns and not working_df.empty:
                seq_sort = pd.to_numeric(working_df["stop_sequence"], errors="coerce")
                working_df = working_df.assign(_s=seq_sort).sort_values(["trip_id", "_s"]).drop(columns=["_s"])

        # Search bar + pagination controls
        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
            search_inp = ui.input(
                placeholder="Filter rows (press Enter)...",
                value=self.search_text,
            ).classes("w-64").props("outlined dense clearable")
            search_inp.on("keydown.enter", lambda: self._apply_search(search_inp.value))
            search_inp.on("clear", lambda: self._apply_search(""))
            ui.button("Filter", on_click=lambda: self._apply_search(search_inp.value)).props("flat dense no-caps")

            if self.search_text:
                needle = self.search_text.lower()
                mask = working_df.astype(str).apply(
                    lambda col: col.str.lower().str.contains(needle, regex=False)
                ).any(axis=1)
                working_df = working_df[mask]

            total_rows = len(working_df)
            total_pages = max(1, (total_rows - 1) // EDITOR_PAGE_SIZE + 1)
            self.page_num = max(1, min(self.page_num, total_pages))

            if total_pages > 1:
                ui.button("Prev", on_click=lambda: self._goto_page(self.page_num - 1)).props(
                    "flat dense no-caps"
                ).set_enabled(self.page_num > 1)
                ui.label(f"Page {self.page_num}/{total_pages:,}").classes("text-xs font-medium tabular-nums")
                ui.button("Next", on_click=lambda: self._goto_page(self.page_num + 1)).props(
                    "flat dense no-caps"
                ).set_enabled(self.page_num < total_pages)

            start_i = (self.page_num - 1) * EDITOR_PAGE_SIZE
            end_i = min(start_i + EDITOR_PAGE_SIZE, total_rows)
            ui.label(f"Showing {start_i + 1 if total_rows else 0:,}–{end_i:,} of {total_rows:,}").classes(
                "text-xs text-slate-500 dark:text-slate-400 ml-auto tabular-nums"
            )

        page_slice = working_df.iloc[start_i:end_i]
        row_records = []
        for orig_idx, row in page_slice.iterrows():
            rec = row.to_dict()
            rec["__row_idx"] = int(orig_idx)
            row_records.append(rec)

        col_defs = [
            {"headerName": c, "field": c, "editable": True} for c in df.columns.tolist()
        ]
        grid_h = min(680, max(280, (min(len(row_records), 18) + 2) * 34))

        self._grid = ui.aggrid(
            {
                "columnDefs": col_defs,
                "rowData": row_records,
                "suppressFieldDotNotation": True,
                "stopEditingWhenCellsLoseFocus": True,
                "animateRows": False,
                "rowHeight": 34,
                "headerHeight": 38,
                "rowSelection": {"mode": "multiRow"},
                "defaultColDef": {
                    "resizable": True,
                    "sortable": True,
                    "filter": True,
                    "minWidth": 115,
                    "width": 150,
                },
            },
            auto_size_columns=False,
        ).style(f"height: {grid_h}px; width: 100%;")

        self._grid.on(
            "cellValueChanged",
            lambda e, fn=filename: self._on_cell_changed(fn, e),
        )

    def _fit_columns(self):
        if self._grid is not None:
            self._grid.run_grid_method("autoSizeAllColumns")

    def _apply_search(self, text: str):
        self.search_text = (text or "").strip()
        self.page_num = 1
        self._render_active_table.refresh()

    def _goto_page(self, p: int):
        self.page_num = p
        self._render_active_table.refresh()

    def _on_cell_changed(self, filename: str, e):
        args = e.args
        row_data = args.get("data", {})
        col_id = args.get("colId")
        new_val = "" if args.get("newValue") is None else str(args.get("newValue"))
        old_val = "" if args.get("oldValue") is None else str(args.get("oldValue"))
        if new_val == old_val or col_id is None or "__row_idx" not in row_data:
            return

        orig_idx = row_data["__row_idx"]
        feed = self.state.get_feed(self.prefix)
        new_df = feed.tables[filename].copy()
        if orig_idx in new_df.index and col_id in new_df.columns:
            new_df.at[orig_idx, col_id] = new_val
            self.state.record_change(
                self.prefix,
                filename,
                f"Edited {col_id} (row {orig_idx}): '{old_val}' -> '{new_val}'",
                new_df,
                silent_editor=True,
            )

    def _clear_column(self, filename: str, col: str | None):
        if not col:
            return
        feed = self.state.get_feed(self.prefix)
        new_df = feed.tables[filename].copy()
        new_df[col] = ""
        self.state.record_change(self.prefix, filename, f"Cleared column '{col}'", new_df)
        self._render_active_table.refresh()

    async def _reset_table(self, filename: str):
        feed = self.state.get_feed(self.prefix)
        if not feed.raw_zip_bytes:
            ui.notify("Original ZIP unavailable.", type="warning")
            return
        restored = await run.io_bound(reload_single_table_from_bytes, feed.raw_zip_bytes, filename)
        self.state.record_change(self.prefix, filename, f"Reset {filename} to original", restored)
        self._render_active_table.refresh()
        with self.root:
            ui.notify(f"Reset {filename}.", type="info")

    def _add_row(self, filename: str):
        feed = self.state.get_feed(self.prefix)
        df = feed.tables[filename]
        blank = {c: "" for c in df.columns}
        if filename == "stop_times.txt" and self.filtered_trip_ids and len(self.filtered_trip_ids) == 1 and "trip_id" in blank:
            blank["trip_id"] = self.filtered_trip_ids[0]
        new_df = pd.concat([df, pd.DataFrame([blank])], ignore_index=True)
        self.state.record_change(self.prefix, filename, f"Added 1 row to {filename}", new_df)
        self._render_active_table.refresh()

    async def _delete_selected(self, filename: str):
        if self._grid is None:
            return
        selected = await self._grid.get_selected_rows()
        if not selected:
            ui.notify("Select one or more rows first.", type="warning")
            return
        drop_indices = [r["__row_idx"] for r in selected if "__row_idx" in r]
        feed = self.state.get_feed(self.prefix)
        new_df = feed.tables[filename].drop(index=drop_indices, errors="ignore").reset_index(drop=True)
        self.state.record_change(
            self.prefix,
            filename,
            f"Deleted {len(drop_indices)} row(s) from {filename}",
            new_df,
        )
        self._render_active_table.refresh()

    # -----------------------------------------------------------------------
    # Inline Stop Times Cascader
    # -----------------------------------------------------------------------
    def _render_stop_times_cascader(self, feed):
        stop_times_df = feed.tables.get("stop_times.txt")
        trips_df = feed.tables.get("trips.txt")
        stops_df = feed.tables.get("stops.txt")
        if stop_times_df is None or trips_df is None or stop_times_df.empty or trips_df.empty:
            return

        with ui.expansion("Quick Cascade: Retime Downstream Stop Times", icon="schedule").classes(
            "w-full border border-[var(--app-border)] rounded-lg"
        ):
            ui.radio(
                ["Single Trip (Stop-to-Stop)", "Route Headways (Trip-to-Trip)"],
                value=self.casc_mode,
                on_change=lambda e: self._set_casc_attr("casc_mode", e.value),
            ).props("inline dense")

            if self.casc_mode.startswith("Single Trip"):
                unique_trips = trips_df["trip_id"].dropna().astype(str).unique().tolist()
                if not unique_trips:
                    return
                if self.casc_trip not in unique_trips:
                    self.casc_trip = unique_trips[0]
                self.filtered_trip_ids = [self.casc_trip]

                trip_stops = stop_times_df[stop_times_df["trip_id"] == self.casc_trip].copy()
                if trip_stops.empty:
                    ui.label(f"No stop times found for Trip {self.casc_trip}.").classes(
                        "text-amber-600 dark:text-amber-400 text-sm"
                    )
                else:
                    trip_stops["_seq"] = pd.to_numeric(trip_stops["stop_sequence"], errors="coerce").fillna(0).astype(int)
                    trip_stops = trip_stops.sort_values("_seq")
                    if stops_df is not None and "stop_name" in stops_df.columns:
                        trip_stops = trip_stops.merge(stops_df[["stop_id", "stop_name"]], on="stop_id", how="left")
                    else:
                        trip_stops["stop_name"] = trip_stops["stop_id"]

                    seq_opts = {
                        int(r["_seq"]): f"Seq {int(r['_seq'])}: {r['stop_name']} ({r.get('departure_time', '')})"
                        for _, r in trip_stops.iterrows()
                    }
                    first_seq = next(iter(seq_opts.keys()))

                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        ui.select(
                            options=unique_trips,
                            value=self.casc_trip,
                            with_input=True,
                            label="Trip ID",
                            on_change=lambda e: self._set_casc_attr("casc_trip", e.value),
                        ).classes("w-44").props("outlined dense")

                        seq_select = ui.select(
                            options=seq_opts,
                            value=first_seq,
                            label="Cascade from Stop",
                        ).classes("flex-1 min-w-[200px]").props("outlined dense")

                        shift_inp = ui.number(
                            label="Shift (Min)",
                            value=5.0,
                            step=1.0,
                        ).classes("w-28").props("outlined dense")

                        def apply_intra():
                            seq_val = int(seq_select.value)
                            shift_val = float(shift_inp.value or 0)
                            delta = int(shift_val * 60)
                            updated = cascade_stop_times_intra(
                                feed.tables["stop_times.txt"],
                                self.casc_trip,
                                seq_val,
                                delta,
                            )
                            self.state.record_change(
                                self.prefix,
                                "stop_times.txt",
                                f"Cascaded {shift_val:+}m on Trip {self.casc_trip} (Seq {seq_val}+)",
                                updated,
                            )
                            ui.notify(f"Cascaded {shift_val:+}m on Trip {self.casc_trip}", type="positive")
                            self._render_active_table.refresh()

                        ui.button("Apply Cascade", color="primary", on_click=apply_intra).props("dense no-caps unelevated")

            else:
                routes = sorted(trips_df["route_id"].dropna().astype(str).unique().tolist())
                if not routes:
                    return
                if self.casc_route not in routes:
                    self.casc_route = routes[0]
                route_trips = trips_df[trips_df["route_id"].astype(str) == self.casc_route]["trip_id"].unique().tolist()
                self.filtered_trip_ids = route_trips

                matching = stop_times_df[stop_times_df["trip_id"].isin(route_trips)].copy()
                if matching.empty:
                    ui.label(f"No stop times found for Route {self.casc_route}.").classes(
                        "text-amber-600 dark:text-amber-400 text-sm"
                    )
                else:
                    matching["_seq"] = pd.to_numeric(matching["stop_sequence"], errors="coerce").fillna(0)
                    first_stops = matching.sort_values(["trip_id", "_seq"]).groupby("trip_id").first().reset_index()
                    first_stops["start_sec"] = first_stops["departure_time"].apply(lambda t: parse_time_sec(t) or 0)
                    first_stops = first_stops.sort_values("start_sec").reset_index(drop=True)

                    ordered_trips = first_stops["trip_id"].tolist()
                    trip_opts = {
                        r["trip_id"]: f"{r['trip_id']} (Departs {r['departure_time']})"
                        for _, r in first_stops.iterrows()
                    }

                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        ui.select(
                            options=routes,
                            value=self.casc_route,
                            with_input=True,
                            label="Route",
                            on_change=lambda e: self._set_casc_attr("casc_route", e.value),
                        ).classes("w-36").props("outlined dense")

                        target_select = ui.select(
                            options=trip_opts,
                            value=ordered_trips[0],
                            label="Starting Trip",
                        ).classes("flex-1 min-w-[200px]").props("outlined dense")

                        shift_inp = ui.number(
                            label="Shift (Min)",
                            value=5.0,
                            step=1.0,
                        ).classes("w-28").props("outlined dense")

                        def apply_inter():
                            target_val = target_select.value
                            shift_val = float(shift_inp.value or 0)
                            delta = int(shift_val * 60)
                            start_idx = ordered_trips.index(target_val)
                            to_shift = ordered_trips[start_idx:] if self.casc_downstream else [target_val]
                            updated = cascade_stop_times_inter(
                                feed.tables["stop_times.txt"], to_shift, delta
                            )
                            self.state.record_change(
                                self.prefix,
                                "stop_times.txt",
                                f"Shifted {len(to_shift)} trip(s) on Route {self.casc_route} by {shift_val:+}m",
                                updated,
                            )
                            ui.notify(f"Shifted {len(to_shift)} trip(s) by {shift_val:+}m", type="positive")
                            self._render_active_table.refresh()

                        ui.button("Apply Cascade", color="primary", on_click=apply_inter).props("dense no-caps unelevated")

                    ui.checkbox(
                        "Cascade shift to all subsequent trips on route",
                        value=self.casc_downstream,
                        on_change=lambda e: setattr(self, "casc_downstream", bool(e.value)),
                    ).props("dense")

            ui.checkbox(
                "Filter table below to selected trip(s)",
                value=self.filter_stop_times_enabled,
                on_change=lambda e: self._set_casc_attr("filter_stop_times_enabled", bool(e.value)),
            ).props("dense")

    def _set_casc_attr(self, attr: str, val):
        setattr(self, attr, val)
        self.page_num = 1
        self._render_active_table.refresh()

    # -----------------------------------------------------------------------
    # Inline Frequencies Cascader
    # -----------------------------------------------------------------------
    def _render_frequencies_cascader(self, feed):
        freq_df = feed.tables.get("frequencies.txt")
        if freq_df is None or freq_df.empty:
            return

        unique_trips = freq_df["trip_id"].dropna().astype(str).unique().tolist()
        if not unique_trips:
            return

        freq_state = {"trip": unique_trips[0], "mode": "Extend/Shorten Window (Boundary Cascade)"}

        with ui.expansion("Quick Cascade: Retime Frequency Windows", icon="av_timer").classes(
            "w-full border border-[var(--app-border)] rounded-lg"
        ):
            @ui.refreshable
            def render_inner():
                cur_df = feed.tables["frequencies.txt"]
                chosen_trip = freq_state["trip"]
                bands = cur_df[cur_df["trip_id"] == chosen_trip].copy()
                bands["start_sec"] = bands["start_time"].apply(lambda t: parse_time_sec(t) or 0)
                bands = bands.sort_values("start_sec").reset_index(drop=True)
                bands["hw_min"] = pd.to_numeric(bands["headway_secs"], errors="coerce").fillna(0) / 60.0

                with ui.column().classes("w-full gap-2"):
                    with ui.row().classes("w-full items-center gap-4 flex-wrap"):
                        ui.select(
                            options=unique_trips,
                            value=chosen_trip,
                            label="Template Trip ID",
                            on_change=lambda e: (freq_state.__setitem__("trip", e.value), render_inner.refresh()),
                        ).classes("w-48").props("outlined dense")

                        ui.radio(
                            ["Extend/Shorten Window (Boundary Cascade)", "Shift Entire Trip Schedule"],
                            value=freq_state["mode"],
                            on_change=lambda e: (freq_state.__setitem__("mode", e.value), render_inner.refresh()),
                        ).props("inline dense")

                    if bands.empty:
                        ui.label("No frequency rows for this trip.").classes(
                            "text-sm text-slate-500 dark:text-slate-400"
                        )
                        return

                    if freq_state["mode"].startswith("Extend"):
                        band_opts = {
                            i: f"Band {i+1}: {r['start_time']} - {r['end_time']} (Every {r['hw_min']:.0f}m)"
                            for i, r in bands.iterrows()
                        }

                        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                            band_select = ui.select(
                                options=band_opts,
                                value=0,
                                label="Window to Adjust End Time",
                            ).classes("flex-1 min-w-[240px]").props("outlined dense")

                            shift_inp = ui.number(
                                label="Adjust (+/- Min)",
                                value=30.0,
                                step=5.0,
                            ).classes("w-32").props("outlined dense")

                            def apply_band():
                                idx = int(band_select.value)
                                shift_val = float(shift_inp.value or 0)
                                delta = int(shift_val * 60)
                                target_start = bands.loc[idx, "start_time"]
                                down_starts = bands.loc[idx + 1 :, "start_time"].tolist()
                                updated = cascade_frequencies_band(
                                    cur_df, chosen_trip, target_start, down_starts, delta
                                )
                                self.state.record_change(
                                    self.prefix,
                                    "frequencies.txt",
                                    f"Cascaded Band {idx+1} ({shift_val:+}m) on Trip {chosen_trip}",
                                    updated,
                                )
                                ui.notify(f"Cascaded Band {idx+1} by {shift_val:+}m", type="positive")
                                self._render_active_table.refresh()

                            ui.button("Apply Window Cascade", color="primary", on_click=apply_band).props(
                                "dense no-caps unelevated"
                            )
                    else:
                        with ui.row().classes("w-full items-center gap-2"):
                            shift_inp = ui.number(
                                label="Shift All Windows (+/- Min)",
                                value=15.0,
                                step=5.0,
                            ).classes("w-48").props("outlined dense")

                            def apply_all():
                                shift_val = float(shift_inp.value or 0)
                                delta = int(shift_val * 60)
                                updated = cascade_frequencies_all(cur_df, chosen_trip, delta)
                                self.state.record_change(
                                    self.prefix,
                                    "frequencies.txt",
                                    f"Shifted all frequency windows on Trip {chosen_trip} by {shift_val:+}m",
                                    updated,
                                )
                                ui.notify(f"Shifted all windows by {shift_val:+}m", type="positive")
                                self._render_active_table.refresh()

                            ui.button("Shift All Windows", color="primary", on_click=apply_all).props(
                                "dense no-caps unelevated"
                            )

            render_inner()
