import logging
from typing import Any, Callable

from nicegui import ui

from gtfs_app.core.ctl_parser import (CtlFareStructure, RouteBoardFareRow,
                                      TypeBoardFareRow, XferFareRow,
                                      ZoneFareRow, ensure_comment_prefix,
                                      parse_ctl, serialize_ctl)
from gtfs_app.core.gtfs_fare_import import (GtfsZoneImportResult,
                                            build_zone_mapping_csv,
                                            import_gtfs_zone_fares_from_tables)
from gtfs_app.paths import resource_path
from gtfs_app.state import AppState

logger = logging.getLogger(__name__)

_DEFAULT_CTL_NAME = "STOPS_fare_structure.ctl"
_MULTI_ROW_SELECTION = {"mode": "multiRow", "checkboxes": True, "headerCheckbox": True}


def _parse_fare(raw: Any, fallback: float = 0.0) -> float:
    if raw is None or str(raw).strip() == "":
        return fallback
    try:
        return round(float(str(raw).strip()), 2)
    except ValueError:
        return fallback


def _parse_int(raw: Any, fallback: int) -> int:
    if raw is None or str(raw).strip() == "":
        return fallback
    try:
        return int(float(str(raw).strip()))
    except ValueError:
        return fallback


def _fmt_zone_label(zone_num: int, names_map: dict[int, str]) -> str:
    name = names_map.get(zone_num, "")
    return f"{zone_num}: {name}" if name else str(zone_num)


def _norm_header_lines(raw_text: str) -> list[str]:
    out: list[str] = []
    for line in (raw_text or "").splitlines():
        prefixed = ensure_comment_prefix(line)
        if prefixed:
            out.append(prefixed)
    return out


class StopsFarePanel:
    """STOPS .ctl Fare Structure Editor reusing the workspace's loaded GTFS ZIP feeds."""

    def __init__(self, state: AppState, on_open_feeds: Callable[[], None] | None = None):
        self.state = state
        self.on_open_feeds = on_open_feeds

        self.ctl = CtlFareStructure()
        self.ctl_filename: str = _DEFAULT_CTL_NAME
        self.ctl_source_note: str = "New empty structure"
        self.zone_names_by_suffix: dict[str, dict[int, str]] = {}
        self.last_import_result: GtfsZoneImportResult | None = None

        self.import_feed_prefix: str = "feed_a"
        self.import_suffix: str = "&L"
        self.zone_view_mode: str = "table"  # "table" | "matrix"
        self.matrix_suffix: str = "&L"
        self.mirror_matrix_edits: bool = True
        self.active_tab: str = "type_board"

        # Active AG Grid references (used for Delete Selected / mirror updates)
        self._grid_type = None
        self._grid_route = None
        self._grid_xfer = None
        self._grid_zone_table = None
        self._grid_zone_matrix = None
        self._matrix_row_map: dict[int, dict[str, Any]] = {}
        self._matrix_zone_list: list[int] = []

        # Auto-load STOPS_fare_structure.ctl from app root if present (without applying stops.txt names)
        default_ctl_path = resource_path(_DEFAULT_CTL_NAME)
        if default_ctl_path.is_file():
            try:
                text = default_ctl_path.read_text(encoding="utf-8", errors="replace")
                self.ctl = parse_ctl(text)
                self.ctl_filename = _DEFAULT_CTL_NAME
                self.ctl_source_note = f"Auto-loaded {_DEFAULT_CTL_NAME}"
            except Exception:
                logger.exception("Failed to auto-load %s", default_ctl_path)

        self._sync_matrix_suffix()

        self.root = ui.column().classes("w-full gap-2")
        with self.root:
            self._render_file_card()
            self._render_globals_card()

            with ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered"):
                with ui.tabs(
                    value=self.active_tab,
                    on_change=lambda e: setattr(self, "active_tab", e.value),
                ).props("dense no-caps indicator-color=primary align=left").classes("w-full") as inner_tabs:
                    ui.tab("type_board", label="Type Board Fares", icon="directions_bus")
                    ui.tab("route_board", label="Route Board Fares", icon="alt_route")
                    ui.tab("xfer", label="Transfer Fares", icon="swap_horiz")
                    ui.tab("zone", label="Zone Fares", icon="grid_on")
                    ui.tab("comments", label="Comments & Raw", icon="notes")

                with ui.tab_panels(inner_tabs, value=self.active_tab, animated=False, keep_alive=True).classes(
                    "w-full bg-transparent"
                ):
                    with ui.tab_panel("type_board").classes("p-0 pt-2 gap-2 w-full"):
                        self._render_type_board_tab()
                    with ui.tab_panel("route_board").classes("p-0 pt-2 gap-2 w-full"):
                        self._render_route_board_tab()
                    with ui.tab_panel("xfer").classes("p-0 pt-2 gap-2 w-full"):
                        self._render_xfer_tab()
                    with ui.tab_panel("zone").classes("p-0 pt-2 gap-2 w-full"):
                        self._render_zone_tab()
                    with ui.tab_panel("comments").classes("p-0 pt-2 gap-2 w-full"):
                        self._render_comments_tab()

    # ------------------------------------------------------------------
    # Public Hooks
    # ------------------------------------------------------------------
    def refresh_feed_source(self):
        self._render_gtfs_import_bar.refresh()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _available_zone_suffixes(self) -> list[str]:
        seen: list[str] = []
        for row in self.ctl.zone_fares:
            if row.suffix not in seen:
                seen.append(row.suffix)
        return seen

    def _sync_matrix_suffix(self):
        suffixes = self._available_zone_suffixes()
        if suffixes and self.matrix_suffix not in suffixes:
            self.matrix_suffix = suffixes[0]
        elif not suffixes and self.import_suffix:
            self.matrix_suffix = self.import_suffix

    def _refresh_all(self):
        self._sync_matrix_suffix()
        self._render_file_summary.refresh()
        self._render_globals_card.refresh()
        self._render_type_board_tab.refresh()
        self._render_route_board_tab.refresh()
        self._render_xfer_tab.refresh()
        self._render_zone_tab.refresh()
        self._render_comments_tab.refresh()

    def _refresh_summary_only(self):
        self._render_file_summary.refresh()

    def _download_ctl(self):
        content = serialize_ctl(self.ctl).encode("utf-8")
        fname = self.ctl_filename or _DEFAULT_CTL_NAME
        ui.download(content, filename=fname)

    # ------------------------------------------------------------------
    # Top Cards: File Card & Global Parameters Card
    # ------------------------------------------------------------------
    def _render_file_card(self):
        with ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered"):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                self._render_file_summary()
                ui.button(
                    "Download .ctl",
                    icon="download",
                    color="primary",
                    on_click=self._download_ctl,
                ).props("dense no-caps unelevated")

            uploader_holder: dict[str, ui.upload] = {}

            async def _on_ctl_upload(e):
                try:
                    text = await e.file.text()
                    fname = e.file.name or _DEFAULT_CTL_NAME
                    parsed = parse_ctl(text)
                except Exception as exc:
                    ui.notify(f"Could not read .ctl file: {exc}", type="negative")
                    if "u" in uploader_holder:
                        uploader_holder["u"].reset()
                    return

                self.ctl = parsed
                self.ctl_filename = fname
                self.ctl_source_note = f"Uploaded {fname}"
                self.zone_names_by_suffix.clear()
                self.last_import_result = None
                if "u" in uploader_holder:
                    uploader_holder["u"].reset()
                self._refresh_all()
                ui.notify(f"Loaded {fname}", type="positive")

            uploader = (
                ui.upload(
                    label="Upload STOPS_fare_structure.ctl (.ctl / .txt)",
                    auto_upload=True,
                    on_upload=_on_ctl_upload,
                )
                .props("accept=.ctl,.txt flat")
                .classes("w-full app-upload")
            )
            uploader_holder["u"] = uploader

    @ui.refreshable_method
    def _render_file_summary(self):
        total = (
            len(self.ctl.type_board_fares)
            + len(self.ctl.route_board_fares)
            + len(self.ctl.xfer_fares)
            + len(self.ctl.zone_fares)
        )
        with ui.row().classes("items-center gap-2 flex-wrap"):
            ui.icon("payments", color="primary").classes("text-xl")
            ui.label(self.ctl_filename).classes("text-sm font-semibold")
            ui.label(self.ctl_source_note).classes(
                "app-pill text-xs bg-slate-500/10 text-slate-600 dark:text-slate-300 border border-[var(--app-border)]"
            )
            ui.label(
                f"{total:,} rules ({len(self.ctl.type_board_fares)} type, "
                f"{len(self.ctl.route_board_fares)} route, "
                f"{len(self.ctl.xfer_fares)} xfer, "
                f"{len(self.ctl.zone_fares)} zone)"
            ).classes("text-xs text-slate-500 dark:text-slate-400 tabular-nums")

    @ui.refreshable_method
    def _render_globals_card(self):
        with ui.card().classes("w-full app-card p-3").props("flat bordered"):
            with ui.row().classes("w-full items-center gap-4 flex-wrap"):
                ui.label("Global Parameters").classes("text-sm font-semibold mr-2")

                def _set_vot(e):
                    self.ctl.vot = None if e.value is None or e.value == "" else float(e.value)

                def _set_dbf(e):
                    self.ctl.default_board_fare = None if e.value is None or e.value == "" else float(e.value)

                ui.number(
                    label="VOT ($/hour)",
                    value=self.ctl.vot,
                    step=0.5,
                    format="%.2f",
                    on_change=_set_vot,
                ).classes("w-48").props("outlined dense clearable")

                ui.number(
                    label="DefaultBoardFare ($)",
                    value=self.ctl.default_board_fare,
                    step=0.25,
                    format="%.2f",
                    on_change=_set_dbf,
                ).classes("w-52").props("outlined dense clearable")

    # ------------------------------------------------------------------
    # Tab 1: Type Board Fares
    # ------------------------------------------------------------------
    @ui.refreshable_method
    def _render_type_board_tab(self):
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            en_chk = ui.checkbox("Enabled", value=True).props("dense")
            t_inp = ui.input(label="Type", placeholder="e.g. 1").classes("w-28").props("outlined dense")
            s_inp = ui.input(label="Suffix", placeholder="e.g. &D").classes("w-32").props("outlined dense")
            f_inp = ui.number(label="Fare ($)", value=0.0, step=0.25, format="%.2f").classes("w-32").props("outlined dense")

            def _add():
                self.ctl.type_board_fares.append(
                    TypeBoardFareRow(
                        enabled=bool(en_chk.value),
                        transit_type=(t_inp.value or "").strip(),
                        suffix=(s_inp.value or "").strip(),
                        fare=_parse_fare(f_inp.value, 0.0),
                    )
                )
                self._render_type_board_tab.refresh()
                self._refresh_summary_only()

            async def _delete():
                if self._grid_type is None:
                    return
                selected = await self._grid_type.get_selected_rows()
                if not selected:
                    ui.notify("Select one or more rows to delete.", type="warning")
                    return
                drop = {int(r["__uid"]) for r in selected if "__uid" in r}
                self.ctl.type_board_fares = [
                    row for idx, row in enumerate(self.ctl.type_board_fares) if idx not in drop
                ]
                self._render_type_board_tab.refresh()
                self._refresh_summary_only()

            ui.button("Add Row", icon="add", color="primary", on_click=_add).props("dense no-caps unelevated")
            ui.button("Delete Selected", icon="delete_outline", color="negative", on_click=_delete).props(
                "outline dense no-caps"
            )

        rows = [
            {
                "__uid": idx,
                "enabled": bool(r.enabled),
                "transit_type": r.transit_type,
                "suffix": r.suffix,
                "fare": f"{r.fare:.2f}",
            }
            for idx, r in enumerate(self.ctl.type_board_fares)
        ]

        self._grid_type = (
            ui.aggrid(
                {
                    "columnDefs": [
                        {"headerName": "Enabled", "field": "enabled", "editable": True, "cellDataType": "boolean", "width": 110},
                        {"headerName": "Type (t)", "field": "transit_type", "editable": True, "width": 140},
                        {"headerName": "Suffix (ss)", "field": "suffix", "editable": True, "width": 150},
                        {"headerName": "Fare ($)", "field": "fare", "editable": True, "width": 130},
                    ],
                    "rowData": rows,
                    "rowSelection": _MULTI_ROW_SELECTION,
                    "domLayout": "autoHeight",
                    "stopEditingWhenCellsLoseFocus": True,
                    "suppressFieldDotNotation": True,
                    "animateRows": False,
                    "defaultColDef": {"resizable": True, "sortable": True, "filter": True, "minWidth": 90},
                },
                auto_size_columns=False,
            )
            .classes("w-full")
            .style("height: auto")
        )
        self._grid_type.on("cellValueChanged", self._on_type_cell_changed)

    def _on_type_cell_changed(self, e):
        args = e.args or {}
        uid = args.get("data", {}).get("__uid")
        col = args.get("colId")
        val = args.get("newValue")
        if uid is None or not (0 <= int(uid) < len(self.ctl.type_board_fares)):
            return
        row = self.ctl.type_board_fares[int(uid)]
        if col == "enabled":
            row.enabled = bool(val)
        elif col == "transit_type":
            row.transit_type = "" if val is None else str(val).strip()
        elif col == "suffix":
            row.suffix = "" if val is None else str(val).strip()
        elif col == "fare":
            row.fare = _parse_fare(val, row.fare)

    # ------------------------------------------------------------------
    # Tab 2: Route Board Fares
    # ------------------------------------------------------------------
    @ui.refreshable_method
    def _render_route_board_tab(self):
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            en_chk = ui.checkbox("Enabled", value=True).props("dense")
            r_inp = ui.input(label="Route", placeholder="e.g. 720").classes("w-32").props("outlined dense")
            s_inp = ui.input(label="Suffix", placeholder="e.g. &L").classes("w-32").props("outlined dense")
            f_inp = ui.number(label="Fare ($)", value=0.0, step=0.25, format="%.2f").classes("w-32").props("outlined dense")

            def _add():
                self.ctl.route_board_fares.append(
                    RouteBoardFareRow(
                        enabled=bool(en_chk.value),
                        route=(r_inp.value or "").strip(),
                        suffix=(s_inp.value or "").strip(),
                        fare=_parse_fare(f_inp.value, 0.0),
                    )
                )
                self._render_route_board_tab.refresh()
                self._refresh_summary_only()

            async def _delete():
                if self._grid_route is None:
                    return
                selected = await self._grid_route.get_selected_rows()
                if not selected:
                    ui.notify("Select one or more rows to delete.", type="warning")
                    return
                drop = {int(r["__uid"]) for r in selected if "__uid" in r}
                self.ctl.route_board_fares = [
                    row for idx, row in enumerate(self.ctl.route_board_fares) if idx not in drop
                ]
                self._render_route_board_tab.refresh()
                self._refresh_summary_only()

            ui.button("Add Row", icon="add", color="primary", on_click=_add).props("dense no-caps unelevated")
            ui.button("Delete Selected", icon="delete_outline", color="negative", on_click=_delete).props(
                "outline dense no-caps"
            )

        rows = [
            {
                "__uid": idx,
                "enabled": bool(r.enabled),
                "route": r.route,
                "suffix": r.suffix,
                "fare": f"{r.fare:.2f}",
            }
            for idx, r in enumerate(self.ctl.route_board_fares)
        ]

        self._grid_route = (
            ui.aggrid(
                {
                    "columnDefs": [
                        {"headerName": "Enabled", "field": "enabled", "editable": True, "cellDataType": "boolean", "width": 110},
                        {"headerName": "Route (r)", "field": "route", "editable": True, "width": 160},
                        {"headerName": "Suffix (ss)", "field": "suffix", "editable": True, "width": 150},
                        {"headerName": "Fare ($)", "field": "fare", "editable": True, "width": 130},
                    ],
                    "rowData": rows,
                    "rowSelection": _MULTI_ROW_SELECTION,
                    "domLayout": "autoHeight",
                    "stopEditingWhenCellsLoseFocus": True,
                    "suppressFieldDotNotation": True,
                    "animateRows": False,
                    "defaultColDef": {"resizable": True, "sortable": True, "filter": True, "minWidth": 90},
                },
                auto_size_columns=False,
            )
            .classes("w-full")
            .style("height: auto")
        )
        self._grid_route.on("cellValueChanged", self._on_route_cell_changed)

    def _on_route_cell_changed(self, e):
        args = e.args or {}
        uid = args.get("data", {}).get("__uid")
        col = args.get("colId")
        val = args.get("newValue")
        if uid is None or not (0 <= int(uid) < len(self.ctl.route_board_fares)):
            return
        row = self.ctl.route_board_fares[int(uid)]
        if col == "enabled":
            row.enabled = bool(val)
        elif col == "route":
            row.route = "" if val is None else str(val).strip()
        elif col == "suffix":
            row.suffix = "" if val is None else str(val).strip()
        elif col == "fare":
            row.fare = _parse_fare(val, row.fare)

    # ------------------------------------------------------------------
    # Tab 3: Transfer Fares (INC / ABS select editor)
    # ------------------------------------------------------------------
    @ui.refreshable_method
    def _render_xfer_tab(self):
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            en_chk = ui.checkbox("Enabled", value=True).props("dense")
            k_sel = ui.select(options=["INC", "ABS"], value="INC", label="Kind").classes("w-24").props("outlined dense")
            t1_inp = ui.input(label="From Type").classes("w-24").props("outlined dense")
            s1_inp = ui.input(label="From Suffix").classes("w-28").props("outlined dense")
            t2_inp = ui.input(label="To Type").classes("w-24").props("outlined dense")
            s2_inp = ui.input(label="To Suffix").classes("w-28").props("outlined dense")
            f_inp = ui.number(label="Fare ($)", value=0.0, step=0.25, format="%.2f").classes("w-28").props("outlined dense")

            def _add():
                self.ctl.xfer_fares.append(
                    XferFareRow(
                        enabled=bool(en_chk.value),
                        kind=str(k_sel.value or "INC").upper(),
                        from_type=(t1_inp.value or "").strip(),
                        from_suffix=(s1_inp.value or "").strip(),
                        to_type=(t2_inp.value or "").strip(),
                        to_suffix=(s2_inp.value or "").strip(),
                        fare=_parse_fare(f_inp.value, 0.0),
                    )
                )
                self._render_xfer_tab.refresh()
                self._refresh_summary_only()

            async def _delete():
                if self._grid_xfer is None:
                    return
                selected = await self._grid_xfer.get_selected_rows()
                if not selected:
                    ui.notify("Select one or more rows to delete.", type="warning")
                    return
                drop = {int(r["__uid"]) for r in selected if "__uid" in r}
                self.ctl.xfer_fares = [
                    row for idx, row in enumerate(self.ctl.xfer_fares) if idx not in drop
                ]
                self._render_xfer_tab.refresh()
                self._refresh_summary_only()

            ui.button("Add Row", icon="add", color="primary", on_click=_add).props("dense no-caps unelevated")
            ui.button("Delete Selected", icon="delete_outline", color="negative", on_click=_delete).props(
                "outline dense no-caps"
            )

        rows = [
            {
                "__uid": idx,
                "enabled": bool(r.enabled),
                "kind": "ABS" if str(r.kind).upper() == "ABS" else "INC",
                "from_type": r.from_type,
                "from_suffix": r.from_suffix,
                "to_type": r.to_type,
                "to_suffix": r.to_suffix,
                "fare": f"{r.fare:.2f}",
            }
            for idx, r in enumerate(self.ctl.xfer_fares)
        ]

        self._grid_xfer = (
            ui.aggrid(
                {
                    "columnDefs": [
                        {"headerName": "Enabled", "field": "enabled", "editable": True, "cellDataType": "boolean", "width": 110},
                        {
                            "headerName": "Kind",
                            "field": "kind",
                            "editable": True,
                            "cellEditor": "agSelectCellEditor",
                            "cellEditorParams": {"values": ["INC", "ABS"]},
                            "width": 100,
                        },
                        {"headerName": "From Type (t1)", "field": "from_type", "editable": True, "width": 135},
                        {"headerName": "From Suffix (ss1)", "field": "from_suffix", "editable": True, "width": 145},
                        {"headerName": "To Type (t2)", "field": "to_type", "editable": True, "width": 130},
                        {"headerName": "To Suffix (ss2)", "field": "to_suffix", "editable": True, "width": 140},
                        {"headerName": "Fare ($)", "field": "fare", "editable": True, "width": 120},
                    ],
                    "rowData": rows,
                    "rowSelection": _MULTI_ROW_SELECTION,
                    "domLayout": "autoHeight",
                    "stopEditingWhenCellsLoseFocus": True,
                    "suppressFieldDotNotation": True,
                    "animateRows": False,
                    "defaultColDef": {"resizable": True, "sortable": True, "filter": True, "minWidth": 90},
                },
                auto_size_columns=False,
            )
            .classes("w-full")
            .style("height: auto")
        )
        self._grid_xfer.on("cellValueChanged", self._on_xfer_cell_changed)

    def _on_xfer_cell_changed(self, e):
        args = e.args or {}
        uid = args.get("data", {}).get("__uid")
        col = args.get("colId")
        val = args.get("newValue")
        if uid is None or not (0 <= int(uid) < len(self.ctl.xfer_fares)):
            return
        row = self.ctl.xfer_fares[int(uid)]
        if col == "enabled":
            row.enabled = bool(val)
        elif col == "kind":
            row.kind = "ABS" if str(val or "").upper() == "ABS" else "INC"
        elif col == "from_type":
            row.from_type = "" if val is None else str(val).strip()
        elif col == "from_suffix":
            row.from_suffix = "" if val is None else str(val).strip()
        elif col == "to_type":
            row.to_type = "" if val is None else str(val).strip()
        elif col == "to_suffix":
            row.to_suffix = "" if val is None else str(val).strip()
        elif col == "fare":
            row.fare = _parse_fare(val, row.fare)

    # ------------------------------------------------------------------
    # Tab 4: Zone Fares (GTFS Import Bar + Table / Matrix Views)
    # ------------------------------------------------------------------
    def _resolve_import_feed(self) -> str | None:
        if self.state.feed_a.tables:
            return "feed_a"
        if self.state.feed_b.tables:
            return "feed_b"
        return None

    @ui.refreshable_method
    def _render_gtfs_import_bar(self):
        has_a = bool(self.state.feed_a.tables)
        has_b = bool(self.state.feed_b.tables)
        resolved = self._resolve_import_feed()

        with ui.card().classes("w-full app-card p-2.5").props("flat bordered"):
            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                if resolved is None:
                    ui.label("Upload a GTFS ZIP into Feed A above to import zone fares.").classes(
                        "text-xs text-slate-500 dark:text-slate-400"
                    )
                    if self.on_open_feeds is not None:
                        ui.button(
                            "Open Feeds Bar",
                            icon="folder_zip",
                            on_click=self.on_open_feeds,
                        ).props("outline dense no-caps")
                else:
                    self.import_feed_prefix = resolved
                    if has_a and has_b:
                        ui.toggle(
                            {"feed_a": "Feed A", "feed_b": "Feed B"},
                            value=self.import_feed_prefix,
                            on_change=lambda e: setattr(self, "import_feed_prefix", e.value) if e.value else None,
                        ).props("dense no-caps unelevated toggle-color=primary")
                    else:
                        feed = self.state.get_feed(resolved)
                        ui.label(f"Source: {feed.label} ({feed.filename or 'Loaded'})").classes(
                            "app-pill text-xs bg-blue-500/10 text-blue-700 dark:text-blue-300 border border-blue-500/20"
                        )

                suffix_inp = ui.input(
                    label="Target Suffix",
                    value=self.import_suffix,
                    on_change=lambda e: setattr(self, "import_suffix", (e.value or "").strip()),
                ).classes("w-32").props("outlined dense")

                def _run_import():
                    pfx = self._resolve_import_feed()
                    if not pfx:
                        ui.notify("Upload a GTFS ZIP in the Feeds bar first.", type="warning")
                        return
                    feed = self.state.get_feed(pfx)
                    target_suffix = (suffix_inp.value or "").strip()
                    self.import_suffix = target_suffix
                    try:
                        res = import_gtfs_zone_fares_from_tables(feed.tables, suffix=target_suffix)
                    except ValueError as exc:
                        ui.notify(str(exc), type="negative")
                        return

                    # Replace ONLY the target suffix's ZoneFare rows
                    kept = [r for r in self.ctl.zone_fares if r.suffix != target_suffix]
                    self.ctl.zone_fares = kept + res.zone_fares
                    self.zone_names_by_suffix[target_suffix] = res.zone_names
                    self.last_import_result = res
                    self.matrix_suffix = target_suffix

                    self._render_zone_tab.refresh()
                    self._refresh_summary_only()
                    miss_cnt = len(res.missing_pairs)
                    msg = (
                        f"Imported {len(res.zone_fares):,} ZoneFare rows across {res.zone_count} zones "
                        f"for '{target_suffix}'."
                    )
                    if miss_cnt:
                        msg += f" {miss_cnt:,} off-diagonal pair(s) missing (omitted)."
                    ui.notify(msg, type="warning" if miss_cnt else "positive", close_button=bool(miss_cnt))

                ui.button(
                    "Import GTFS → ZoneFare",
                    icon="upload_file",
                    color="primary",
                    on_click=_run_import,
                ).props("dense no-caps unelevated").set_enabled(resolved is not None)

                if self.last_import_result is not None:
                    res_snap = self.last_import_result
                    ui.button(
                        "Download Zone Map",
                        icon="download",
                        on_click=lambda r=res_snap: ui.download(
                            build_zone_mapping_csv(r).encode("utf-8"),
                            filename="zone_mapping.csv",
                        ),
                    ).props("outline dense no-caps")

    @ui.refreshable_method
    def _render_zone_tab(self):
        self._render_gtfs_import_bar()

        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.toggle(
                {"table": "Table View", "matrix": "Matrix View"},
                value=self.zone_view_mode,
                on_change=lambda e: (
                    setattr(self, "zone_view_mode", e.value),
                    self._render_zone_body.refresh(),
                )
                if e.value and e.value != self.zone_view_mode
                else None,
            ).props("dense no-caps unelevated toggle-color=primary")

        self._render_zone_body()

    @ui.refreshable_method
    def _render_zone_body(self):
        self._grid_zone_table = None
        self._grid_zone_matrix = None
        if self.zone_view_mode == "matrix":
            self._render_zone_matrix()
        else:
            self._render_zone_table()

    def _render_zone_table(self):
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            en_chk = ui.checkbox("Enabled", value=True).props("dense")
            s_inp = ui.input(label="Suffix", value=self.import_suffix).classes("w-28").props("outlined dense")
            fz_inp = ui.number(label="From Zone", value=1, min=1, max=99, step=1).classes("w-28").props("outlined dense")
            tz_inp = ui.number(label="To Zone", value=1, min=1, max=99, step=1).classes("w-28").props("outlined dense")
            f_inp = ui.number(label="Fare ($)", value=0.0, step=0.25, format="%.2f").classes("w-28").props("outlined dense")

            def _add():
                sfx = (s_inp.value or "").strip()
                self.ctl.zone_fares.append(
                    ZoneFareRow(
                        enabled=bool(en_chk.value),
                        suffix=sfx,
                        from_zone=_parse_int(fz_inp.value, 1),
                        to_zone=_parse_int(tz_inp.value, 1),
                        fare=_parse_fare(f_inp.value, 0.0),
                    )
                )
                self._sync_matrix_suffix()
                self._render_zone_body.refresh()
                self._refresh_summary_only()

            async def _delete():
                if self._grid_zone_table is None:
                    return
                selected = await self._grid_zone_table.get_selected_rows()
                if not selected:
                    ui.notify("Select one or more rows to delete.", type="warning")
                    return
                drop = {int(r["__uid"]) for r in selected if "__uid" in r}
                self.ctl.zone_fares = [
                    row for idx, row in enumerate(self.ctl.zone_fares) if idx not in drop
                ]
                self._sync_matrix_suffix()
                self._render_zone_body.refresh()
                self._refresh_summary_only()

            ui.button("Add Row", icon="add", color="primary", on_click=_add).props("dense no-caps unelevated")
            ui.button("Delete Selected", icon="delete_outline", color="negative", on_click=_delete).props(
                "outline dense no-caps"
            )

        rows = []
        for idx, r in enumerate(self.ctl.zone_fares):
            names = self.zone_names_by_suffix.get(r.suffix, {})
            rows.append(
                {
                    "__uid": idx,
                    "enabled": bool(r.enabled),
                    "suffix": r.suffix,
                    "from_zone": int(r.from_zone),
                    "to_zone": int(r.to_zone),
                    "fare": f"{r.fare:.2f}",
                    "from_station": names.get(int(r.from_zone), ""),
                    "to_station": names.get(int(r.to_zone), ""),
                }
            )

        self._grid_zone_table = (
            ui.aggrid(
                {
                    "columnDefs": [
                        {"headerName": "Enabled", "field": "enabled", "editable": True, "cellDataType": "boolean", "width": 105},
                        {"headerName": "Suffix", "field": "suffix", "editable": True, "width": 110},
                        {"headerName": "From Zone", "field": "from_zone", "editable": True, "width": 115},
                        {"headerName": "To Zone", "field": "to_zone", "editable": True, "width": 110},
                        {"headerName": "Fare ($)", "field": "fare", "editable": True, "width": 115},
                        {"headerName": "From Station", "field": "from_station", "editable": False, "width": 220},
                        {"headerName": "To Station", "field": "to_station", "editable": False, "width": 220},
                    ],
                    "rowData": rows,
                    "rowSelection": _MULTI_ROW_SELECTION,
                    "pagination": True,
                    "paginationPageSize": 100,
                    "paginationPageSizeSelector": [50, 100, 250, 500],
                    "domLayout": "autoHeight",
                    "stopEditingWhenCellsLoseFocus": True,
                    "suppressFieldDotNotation": True,
                    "animateRows": False,
                    "defaultColDef": {"resizable": True, "sortable": True, "filter": True, "minWidth": 90},
                },
                auto_size_columns=False,
            )
            .classes("w-full")
            .style("height: auto")
        )
        self._grid_zone_table.on("cellValueChanged", self._on_zone_table_cell_changed)

    def _on_zone_table_cell_changed(self, e):
        args = e.args or {}
        uid = args.get("data", {}).get("__uid")
        col = args.get("colId")
        val = args.get("newValue")
        if uid is None or not (0 <= int(uid) < len(self.ctl.zone_fares)):
            return
        row = self.ctl.zone_fares[int(uid)]
        if col == "enabled":
            row.enabled = bool(val)
        elif col == "suffix":
            row.suffix = "" if val is None else str(val).strip()
            self._sync_matrix_suffix()
        elif col == "from_zone":
            row.from_zone = _parse_int(val, row.from_zone)
        elif col == "to_zone":
            row.to_zone = _parse_int(val, row.to_zone)
        elif col == "fare":
            row.fare = _parse_fare(val, row.fare)

    def _render_zone_matrix(self):
        suffixes = self._available_zone_suffixes()
        if not suffixes:
            ui.label("No ZoneFare rows yet. Add rows in Table View or import a GTFS feed above.").classes(
                "text-sm text-slate-500 dark:text-slate-400 py-4"
            )
            return

        if self.matrix_suffix not in suffixes:
            self.matrix_suffix = suffixes[0]

        with ui.row().classes("w-full items-center gap-4 flex-wrap"):
            ui.select(
                options={s: (s if s else "(blank)") for s in suffixes},
                value=self.matrix_suffix,
                label="Suffix",
                on_change=lambda e: (
                    setattr(self, "matrix_suffix", e.value if e.value is not None else ""),
                    self._render_zone_body.refresh(),
                ),
            ).classes("w-40").props("outlined dense")

            ui.checkbox(
                "Mirror edits (From ↔ To)",
                value=self.mirror_matrix_edits,
                on_change=lambda e: setattr(self, "mirror_matrix_edits", bool(e.value)),
            ).props("dense")

        target_rows = [r for r in self.ctl.zone_fares if r.suffix == self.matrix_suffix]
        zones = sorted({int(r.from_zone) for r in target_rows} | {int(r.to_zone) for r in target_rows})
        names = self.zone_names_by_suffix.get(self.matrix_suffix, {})

        fare_lookup: dict[tuple[int, int], float] = {}
        for r in target_rows:
            fare_lookup[(int(r.from_zone), int(r.to_zone))] = r.fare

        col_defs: list[dict[str, Any]] = [
            {
                "headerName": "From \\ To",
                "field": "from_label",
                "pinned": "left",
                "editable": False,
                "width": 220,
                "minWidth": 160,
            }
        ]
        for z in zones:
            label = _fmt_zone_label(z, names)
            col_defs.append(
                {
                    "headerName": label,
                    "headerTooltip": label,
                    "field": f"z_{z}",
                    "editable": True,
                    "width": 115,
                    "minWidth": 95,
                }
            )

        matrix_rows: list[dict[str, Any]] = []
        self._matrix_row_map = {}
        self._matrix_zone_list = zones
        for from_z in zones:
            rec: dict[str, Any] = {
                "from_zone": from_z,
                "from_label": _fmt_zone_label(from_z, names),
            }
            for to_z in zones:
                if (from_z, to_z) in fare_lookup:
                    rec[f"z_{to_z}"] = f"{fare_lookup[(from_z, to_z)]:.2f}"
                else:
                    rec[f"z_{to_z}"] = ""
            matrix_rows.append(rec)
            self._matrix_row_map[from_z] = rec

        self._grid_zone_matrix = (
            ui.aggrid(
                {
                    "columnDefs": col_defs,
                    "rowData": matrix_rows,
                    "domLayout": "autoHeight",
                    "stopEditingWhenCellsLoseFocus": True,
                    "suppressFieldDotNotation": True,
                    "animateRows": False,
                    "defaultColDef": {"resizable": True, "sortable": False, "filter": False, "minWidth": 95},
                },
                auto_size_columns=False,
            )
            .classes("w-full")
            .style("height: auto")
        )
        self._grid_zone_matrix.on("cellValueChanged", self._on_zone_matrix_cell_changed)

    def _upsert_zone_fare(self, suffix: str, from_z: int, to_z: int, raw_val: Any) -> str:
        s = "" if raw_val is None else str(raw_val).strip()
        if s == "":
            self.ctl.zone_fares = [
                r for r in self.ctl.zone_fares
                if not (r.suffix == suffix and int(r.from_zone) == from_z and int(r.to_zone) == to_z)
            ]
            return ""
        try:
            fare = round(float(s), 2)
        except ValueError:
            return s
        for r in self.ctl.zone_fares:
            if r.suffix == suffix and int(r.from_zone) == from_z and int(r.to_zone) == to_z:
                r.fare = fare
                return f"{fare:.2f}"
        self.ctl.zone_fares.append(
            ZoneFareRow(enabled=True, suffix=suffix, from_zone=from_z, to_zone=to_z, fare=fare)
        )
        return f"{fare:.2f}"

    def _on_zone_matrix_cell_changed(self, e):
        args = e.args or {}
        col = args.get("colId") or ""
        if not col.startswith("z_"):
            return
        row_data = args.get("data") or {}
        from_z = row_data.get("from_zone")
        if from_z is None:
            return
        try:
            from_z = int(from_z)
            to_z = int(col[2:])
        except ValueError:
            return

        new_val = args.get("newValue")
        formatted = self._upsert_zone_fare(self.matrix_suffix, from_z, to_z, new_val)

        if from_z in self._matrix_row_map:
            self._matrix_row_map[from_z][f"z_{to_z}"] = formatted

        if self.mirror_matrix_edits and from_z != to_z:
            self._upsert_zone_fare(self.matrix_suffix, to_z, from_z, new_val)
            if to_z in self._matrix_row_map:
                self._matrix_row_map[to_z][f"z_{from_z}"] = formatted
            if self._grid_zone_matrix is not None:
                updated_rows = [self._matrix_row_map[z] for z in self._matrix_zone_list if z in self._matrix_row_map]
                self._grid_zone_matrix.options["rowData"] = updated_rows
                self._grid_zone_matrix.update()

        self._refresh_summary_only()

    # ------------------------------------------------------------------
    # Tab 5: Comments & Raw
    # ------------------------------------------------------------------
    @ui.refreshable_method
    def _render_comments_tab(self):
        ui.checkbox(
            "Include header comments when downloading .ctl",
            value=self.ctl.include_header_comments,
            on_change=lambda e: setattr(self.ctl, "include_header_comments", bool(e.value)),
        ).props("dense")

        header_area = (
            ui.textarea(
                label="Header Comments (non-empty lines are auto-prefixed with '!')",
                value="\n".join(self.ctl.header_comments),
            )
            .classes("w-full font-mono text-xs")
            .props("outlined rows=8")
        )

        def _sync_header():
            normalized = _norm_header_lines(header_area.value or "")
            self.ctl.header_comments = normalized
            normalized_text = "\n".join(normalized)
            if (header_area.value or "") != normalized_text:
                header_area.set_value(normalized_text)

        header_area.on("blur", lambda: _sync_header())
        header_area.on_value_change(
            lambda e: setattr(self.ctl, "header_comments", _norm_header_lines(e.value or ""))
        )

        extra_area = (
            ui.textarea(
                label="Extra / Unrecognized Lines (preserved verbatim)",
                value="\n".join(self.ctl.extra_lines),
            )
            .classes("w-full font-mono text-xs")
            .props("outlined rows=8")
        )
        extra_area.on_value_change(
            lambda e: setattr(
                self.ctl,
                "extra_lines",
                [ln.rstrip("\r\n") for ln in (e.value or "").splitlines() if ln.strip()],
            )
        )
