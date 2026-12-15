import json
import logging
import re

import duckdb
import numpy as np
import pandas as pd
from nicegui import background_tasks, run, ui

from state import AppState, resource_path

logger = logging.getLogger(__name__)
_CACHED_RAIL_GEOJSON = None
_CACHED_RAIL_BYTES: bytes | None = None


def _clean_series(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip()


def parse_hex_color(hex_str, default_rgb: list[int]) -> list[int]:
    if not isinstance(hex_str, str):
        return default_rgb
    s = hex_str.strip().lstrip("#")
    if len(s) == 6:
        try:
            return [int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)]
        except ValueError:
            return default_rgb
    return default_rgb


def _natural_sort_key(text: str):
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(text))
        if part
    ]


def _clean_str(val) -> str:
    if val is None or pd.isna(val):
        return ""
    return str(val).strip()


def load_metro_reference_geojson():
    global _CACHED_RAIL_GEOJSON
    if _CACHED_RAIL_GEOJSON is not None:
        return _CACHED_RAIL_GEOJSON

    rail_file = resource_path("LA_Metro_System.geojson")
    if not rail_file.is_file():
        return None
    try:
        with open(rail_file, "r", encoding="utf-8") as f:
            geojson_data = json.load(f)
        for feat in geojson_data.get("features", []):
            props = feat.get("properties", {})
            rgb = parse_hex_color(props.get("route_color", ""), [100, 100, 100])
            props["line_color"] = rgb + [220]
            line_name = (
                props.get("route_long_name")
                or props.get("route_desc")
                or "Metro Rail"
            )
            props["tooltip_text"] = f"Metro Reference\nLine: {line_name}"
        _CACHED_RAIL_GEOJSON = geojson_data
        return geojson_data
    except Exception as exc:
        logger.warning("Failed to load Metro reference GeoJSON: %s", exc)
        return None


def get_metro_reference_bytes() -> bytes:
    global _CACHED_RAIL_BYTES
    if _CACHED_RAIL_BYTES is not None:
        return _CACHED_RAIL_BYTES
    data = load_metro_reference_geojson()
    _CACHED_RAIL_BYTES = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return _CACHED_RAIL_BYTES


def build_feed_spatial_payload(
    tables_dict: dict[str, pd.DataFrame],
    feed_label: str,
    default_rgb: list[int],
    stop_rgba: list[int],
    selected_shapes: list[str] | None = None,
    show_stops: bool = True,
    feed_gen: int = 0,
):
    del selected_shapes, show_stops  # Filtering and stop visibility are handled client-side in Deck.gl
    paths_out = []
    stops_out = []
    lat_sum = 0.0
    lon_sum = 0.0
    pt_count = 0

    shape_meta: dict[str, dict] = {}

    if "trips.txt" in tables_dict:
        tr = tables_dict["trips.txt"]
        if "shape_id" in tr.columns and not tr.empty:
            sids_tr = _clean_series(tr["shape_id"])
            valid_mask = sids_tr.ne("")
            tr_valid = tr.loc[valid_mask].copy()
            tr_valid["_sid"] = sids_tr.loc[valid_mask]

            headsign_by_shape: dict[str, str] = {}
            if "trip_headsign" in tr_valid.columns and not tr_valid.empty:
                hs_df = pd.DataFrame(
                    {
                        "_sid": tr_valid["_sid"],
                        "_hs": _clean_series(tr_valid["trip_headsign"]),
                    }
                )
                hs_df = hs_df[hs_df["_hs"].ne("")].drop_duplicates(subset=["_sid", "_hs"])
                if not hs_df.empty:
                    for sid, grp in hs_df.groupby("_sid", sort=False):
                        headsign_by_shape[sid] = " / ".join(grp["_hs"].tolist()[:2])

            dir_by_shape: dict[str, str] = {}
            if "direction_id" in tr_valid.columns and not tr_valid.empty:
                d_df = pd.DataFrame(
                    {
                        "_sid": tr_valid["_sid"],
                        "_dir": _clean_series(tr_valid["direction_id"]),
                    }
                )
                d_df = d_df[d_df["_dir"].ne("")].drop_duplicates(subset=["_sid", "_dir"])
                if not d_df.empty:
                    for sid, grp in d_df.groupby("_sid", sort=False):
                        dir_by_shape[sid] = "/".join(sorted(grp["_dir"].tolist()))

            if "route_id" in tr_valid.columns and not tr_valid.empty:
                tr_routes = pd.DataFrame(
                    {
                        "_sid": tr_valid["_sid"],
                        "_rid": _clean_series(tr_valid["route_id"]),
                    }
                )
                tr_routes = tr_routes[tr_routes["_rid"].ne("")].drop_duplicates(subset=["_sid"])

                ro = tables_dict.get("routes.txt")
                if ro is not None and "route_id" in ro.columns and not ro.empty:
                    ro_clean = ro.copy()
                    ro_clean["_rid"] = _clean_series(ro_clean["route_id"])
                    ro_clean = ro_clean.drop_duplicates(subset=["_rid"])
                    merged = tr_routes.merge(ro_clean, on="_rid", how="left")
                else:
                    merged = tr_routes

                empty_col = [""] * len(merged)
                sids_m = merged["_sid"].tolist()
                rids_m = merged["_rid"].tolist()
                shorts_m = merged["route_short_name"].tolist() if "route_short_name" in merged.columns else empty_col
                longs_m = merged["route_long_name"].tolist() if "route_long_name" in merged.columns else empty_col
                colors_m = merged["route_color"].tolist() if "route_color" in merged.columns else empty_col

                for sid, rkey, sn_raw, ln_raw, col_raw in zip(sids_m, rids_m, shorts_m, longs_m, colors_m):
                    short_n = _clean_str(sn_raw)
                    long_n = _clean_str(ln_raw)
                    rgb = parse_hex_color(col_raw, default_rgb)
                    if short_n and long_n and short_n != long_n:
                        display_label = f"{short_n} — {long_n}"
                    else:
                        display_label = short_n or long_n or rkey
                    shape_meta[sid] = {
                        "route_key": rkey,
                        "short_name": short_n,
                        "long_name": long_n,
                        "label": display_label,
                        "route_name": short_n or long_n or rkey,
                        "color": rgb,
                        "headsign": headsign_by_shape.get(sid, ""),
                        "direction": dir_by_shape.get(sid, ""),
                    }

            for sid in tr_valid["_sid"].unique():
                if sid not in shape_meta:
                    shape_meta[sid] = {
                        "route_key": "__unassigned__",
                        "short_name": "",
                        "long_name": "",
                        "label": "Unassigned Shapes",
                        "route_name": "N/A",
                        "color": default_rgb,
                        "headsign": headsign_by_shape.get(sid, ""),
                        "direction": dir_by_shape.get(sid, ""),
                    }

    # 1. Shapes -> Paths & Grouped Route Tree (vectorized NumPy slicing + 5-decimal dedup)
    routes_map: dict[str, dict] = {}
    shape_ids_list: list[str] = []
    shape_idx_map: dict[str, int] = {}
    if "shapes.txt" in tables_dict:
        df_s = tables_dict["shapes.txt"]
        req = {"shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"}
        if req.issubset(df_s.columns) and not df_s.empty:
            sids_s = _clean_series(df_s["shape_id"])
            lat_s = pd.to_numeric(df_s["shape_pt_lat"], errors="coerce")
            lon_s = pd.to_numeric(df_s["shape_pt_lon"], errors="coerce")
            seq_s = pd.to_numeric(df_s["shape_pt_sequence"], errors="coerce")
            mask = sids_s.ne("") & np.isfinite(lat_s) & np.isfinite(lon_s) & np.isfinite(seq_s)

            if mask.any():
                df_clean = pd.DataFrame(
                    {
                        "_sid": sids_s.loc[mask],
                        "lat": lat_s.loc[mask],
                        "lon": lon_s.loc[mask],
                        "seq": seq_s.loc[mask],
                    }
                ).sort_values(["_sid", "seq"], kind="mergesort")

                sids_arr = df_clean["_sid"].to_numpy()
                lon_arr = np.round(df_clean["lon"].to_numpy(dtype=np.float64), 5)
                lat_arr = np.round(df_clean["lat"].to_numpy(dtype=np.float64), 5)
                lat_sum += float(lat_arr.sum())
                lon_sum += float(lon_arr.sum())
                pt_count += len(lat_arr)

                boundaries = np.flatnonzero(sids_arr[1:] != sids_arr[:-1]) + 1
                starts = np.concatenate(([0], boundaries))
                ends = np.concatenate((boundaries, [len(sids_arr)]))

                default_meta = {
                    "route_key": "__unassigned__",
                    "short_name": "",
                    "long_name": "",
                    "label": "Unassigned Shapes",
                    "route_name": "N/A",
                    "color": default_rgb,
                    "headsign": "",
                    "direction": "",
                }

                for a, b in zip(starts, ends):
                    sid = sids_arr[a]
                    la = lon_arr[a:b]
                    lt = lat_arr[a:b]
                    if len(la) > 1:
                        keep = np.empty(len(la), dtype=bool)
                        keep[0] = True
                        keep[1:] = (la[1:] != la[:-1]) | (lt[1:] != lt[:-1])
                        la = la[keep]
                        lt = lt[keep]

                    coords = np.column_stack((la, lt)).tolist()
                    min_lon = float(la.min())
                    max_lon = float(la.max())
                    min_lat = float(lt.min())
                    max_lat = float(lt.max())
                    shape_bbox = [min_lon, min_lat, max_lon, max_lat]

                    shape_idx_map[sid] = len(shape_ids_list)
                    shape_ids_list.append(sid)

                    meta = shape_meta.get(sid, default_meta)
                    hs_line = f"\nHeadsign: {meta['headsign']}" if meta["headsign"] else ""
                    paths_out.append(
                        {
                            "feed": feed_label,
                            "shape_id_str": sid,
                            "route_key": meta["route_key"],
                            "route_name": meta["route_name"],
                            "color": meta["color"],
                            "path": coords,
                            "bbox": shape_bbox,
                            "tooltip_text": (
                                f"Feed: {feed_label}\n"
                                f"Route: {meta['label']}{hs_line}\n"
                                f"Shape: {sid}"
                            ),
                        }
                    )

                    rkey = meta["route_key"]
                    if rkey not in routes_map:
                        routes_map[rkey] = {
                            "key": rkey,
                            "short_name": meta["short_name"],
                            "long_name": meta["long_name"],
                            "label": meta["label"],
                            "color": meta["color"],
                            "bbox": list(shape_bbox),
                            "shapes": [],
                        }
                    else:
                        rb = routes_map[rkey]["bbox"]
                        if min_lon < rb[0]:
                            rb[0] = min_lon
                        if min_lat < rb[1]:
                            rb[1] = min_lat
                        if max_lon > rb[2]:
                            rb[2] = max_lon
                        if max_lat > rb[3]:
                            rb[3] = max_lat

                    routes_map[rkey]["shapes"].append(
                        {
                            "shape_id": sid,
                            "headsign": meta["headsign"],
                            "direction": meta["direction"],
                            "point_count": len(coords),
                            "bbox": shape_bbox,
                        }
                    )

    routes_out = list(routes_map.values())
    for r in routes_out:
        r["shapes"].sort(key=lambda s: _natural_sort_key(s["shape_id"]))
    routes_out.sort(
        key=lambda r: (
            (1, [])
            if r["key"] == "__unassigned__"
            else (0, _natural_sort_key(r["short_name"] or r["label"]))
        )
    )

    # 2. Stops -> Points (DuckDB stop->shape join + compact shape index list)
    if "stops.txt" in tables_dict:
        df_st = tables_dict["stops.txt"]
        if {"stop_lat", "stop_lon", "stop_id"}.issubset(df_st.columns) and not df_st.empty:
            sids_st = _clean_series(df_st["stop_id"])
            lat_st = pd.to_numeric(df_st["stop_lat"], errors="coerce").to_numpy(dtype=np.float64)
            lon_st = pd.to_numeric(df_st["stop_lon"], errors="coerce").to_numpy(dtype=np.float64)
            valid_st = sids_st.ne("").to_numpy() & np.isfinite(lat_st) & np.isfinite(lon_st)

            if valid_st.any():
                stop_to_shapes: dict[str, list[str]] | None = None
                if "trips.txt" in tables_dict and "stop_times.txt" in tables_dict:
                    tr = tables_dict["trips.txt"]
                    st_df = tables_dict["stop_times.txt"]
                    if {"shape_id", "trip_id"}.issubset(tr.columns) and {"trip_id", "stop_id"}.issubset(st_df.columns):
                        if not tr.empty and not st_df.empty:
                            con = duckdb.connect()
                            try:
                                con.register("tr", tr[["trip_id", "shape_id"]])
                                con.register("st", st_df[["trip_id", "stop_id"]])
                                rows = con.execute(
                                    """
                                    SELECT TRIM(CAST(st.stop_id AS VARCHAR)) AS stop_id,
                                           LIST(DISTINCT TRIM(CAST(tr.shape_id AS VARCHAR))) AS shapes
                                    FROM st
                                    JOIN tr ON TRIM(CAST(st.trip_id AS VARCHAR)) = TRIM(CAST(tr.trip_id AS VARCHAR))
                                    WHERE TRIM(CAST(st.stop_id AS VARCHAR)) <> ''
                                      AND TRIM(CAST(tr.shape_id AS VARCHAR)) <> ''
                                    GROUP BY 1
                                    """
                                ).fetchall()
                                stop_to_shapes = dict(rows)
                            finally:
                                con.close()
                        else:
                            stop_to_shapes = {}

                sids_valid = sids_st.to_numpy()[valid_st].tolist()
                lon_valid = np.round(lon_st[valid_st], 5)
                lat_valid = np.round(lat_st[valid_st], 5)
                lat_sum += float(lat_valid.sum())
                lon_sum += float(lon_valid.sum())
                pt_count += len(lat_valid)

                names_valid = (
                    _clean_series(df_st["stop_name"]).to_numpy()[valid_st].tolist()
                    if "stop_name" in df_st.columns
                    else sids_valid
                )
                stops_out = [
                    {
                        "pos": [float(lo), float(la)],
                        "id": sid,
                        "n": sname or sid,
                        "si": (
                            [shape_idx_map[x] for x in stop_to_shapes.get(sid, ()) if x in shape_idx_map]
                            if stop_to_shapes is not None
                            else None
                        ),
                    }
                    for lo, la, sid, sname in zip(
                        lon_valid.tolist(), lat_valid.tolist(), sids_valid, names_valid
                    )
                ]

    return {
        "feed": feed_label,
        "gen": feed_gen,
        "accent": f"rgb({default_rgb[0]},{default_rgb[1]},{default_rgb[2]})",
        "shape_ids": shape_ids_list,
        "paths": paths_out,
        "routes": routes_out,
        "stops": stops_out,
        "stop_color": stop_rgba,
    }, (lat_sum, lon_sum, pt_count)


def build_feed_spatial_payload_bytes(
    tables_dict: dict[str, pd.DataFrame],
    feed_label: str,
    default_rgb: list[int],
    stop_rgba: list[int],
    feed_gen: int = 0,
) -> tuple[bytes, tuple[float, float, int]]:
    payload, stats = build_feed_spatial_payload(
        tables_dict,
        feed_label,
        default_rgb,
        stop_rgba,
        feed_gen=feed_gen,
    )
    raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return raw, stats


def _build_map_payload_bytes(
    tables_a: dict[str, pd.DataFrame] | None,
    tables_b: dict[str, pd.DataFrame] | None,
    map_mode: str | None,
    overlay_top: str,
    show_rail_ref: bool,
    show_stops: bool,
    feed_gen_a: int,
    feed_gen_b: int,
) -> bytes:
    del show_stops  # Client toggles stops layer directly
    total_lat = 0.0
    total_lon = 0.0
    total_pts = 0
    data_a = None
    data_b = None

    if map_mode in ("Feed A", "Overlay Both") and tables_a:
        data_a, (ls_a, lo_a, cnt_a) = build_feed_spatial_payload(
            tables_a,
            "Feed A",
            [0, 114, 206],
            [0, 114, 206, 240],
            feed_gen=feed_gen_a,
        )
        total_lat += ls_a
        total_lon += lo_a
        total_pts += cnt_a

    if map_mode in ("Feed B", "Overlay Both") and tables_b:
        data_b, (ls_b, lo_b, cnt_b) = build_feed_spatial_payload(
            tables_b,
            "Feed B",
            [235, 110, 30],
            [235, 110, 30, 240],
            feed_gen=feed_gen_b,
        )
        total_lat += ls_b
        total_lon += lo_b
        total_pts += cnt_b

    if map_mode == "Overlay Both":
        pair = (data_b, data_a) if overlay_top == "Feed A" else (data_a, data_b)
        feeds_list = [x for x in pair if x]
    else:
        feeds_list = [x for x in (data_a, data_b) if x]

    payload = {
        "feeds": feeds_list,
        "rail_geojson": load_metro_reference_geojson() if show_rail_ref else None,
        "center_lat": (total_lat / total_pts) if total_pts > 0 else 34.0522,
        "center_lon": (total_lon / total_pts) if total_pts > 0 else -118.2437,
        "zoom": 10,
    }
    return json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")


MAP_HEAD_HTML = """
<link href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css" rel="stylesheet" />
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<script src="https://unpkg.com/deck.gl@^9.0.0/dist.min.js"></script>
<script src="/assets/map.js"></script>
"""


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
                        on_click=lambda: self._run_js(
                            "window.toggleGtfsLayerPanel && window.toggleGtfsLayerPanel();"
                        ),
                    ).props("flat dense no-caps").tooltip("Show / Hide Route & Shape Layers")
                    ui.button(
                        "Recenter",
                        icon="my_location",
                        on_click=lambda: self._run_js(
                            "window.recenterGtfsVisible && window.recenterGtfsVisible();"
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

    def _run_js(self, code: str):
        client = self.controls_container.client
        if not client.is_deleted:
            client.run_javascript(code)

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
            self._run_js(
                f"window.syncGtfsMap({json.dumps(sync_spec, separators=(',', ':'))});"
            )
        except Exception as exc:
            logger.exception("Failed to refresh map payload")
            if not self.controls_container.client.is_deleted:
                with self.controls_container:
                    ui.notify(f"Map update failed: {exc}", type="negative")
        finally:
            if seq == self._refresh_seq and not self.controls_container.client.is_deleted:
                self._loading_row.visible = False
