import json
import logging

import duckdb
import numpy as np
import pandas as pd

from gtfs_app.core.common import (clean_series, clean_str, format_route_label,
                                  natural_sort_key, parse_hex_rgb)
from gtfs_app.core.shapes import extract_cleaned_shapes
from gtfs_app.paths import resource_path

logger = logging.getLogger(__name__)
_CACHED_RAIL_GEOJSON = None
_CACHED_RAIL_BYTES: bytes | None = None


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
            rgb = parse_hex_rgb(props.get("route_color", ""), [100, 100, 100])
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
    feed_gen: int = 0,
):
    paths_out = []
    stops_out = []
    lat_sum = 0.0
    lon_sum = 0.0
    pt_count = 0

    shape_meta: dict[str, dict] = {}

    if "trips.txt" in tables_dict:
        tr = tables_dict["trips.txt"]
        if "shape_id" in tr.columns and not tr.empty:
            sids_tr = clean_series(tr["shape_id"])
            valid_mask = sids_tr.ne("")
            tr_valid = tr.loc[valid_mask].copy()
            tr_valid["_sid"] = sids_tr.loc[valid_mask]

            headsign_by_shape: dict[str, str] = {}
            if "trip_headsign" in tr_valid.columns and not tr_valid.empty:
                hs_df = pd.DataFrame(
                    {
                        "_sid": tr_valid["_sid"],
                        "_hs": clean_series(tr_valid["trip_headsign"]),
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
                        "_dir": clean_series(tr_valid["direction_id"]),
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
                        "_rid": clean_series(tr_valid["route_id"]),
                    }
                )
                tr_routes = tr_routes[tr_routes["_rid"].ne("")].drop_duplicates(subset=["_sid"])

                ro = tables_dict.get("routes.txt")
                if ro is not None and "route_id" in ro.columns and not ro.empty:
                    ro_clean = ro.copy()
                    ro_clean["_rid"] = clean_series(ro_clean["route_id"])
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
                    short_n = clean_str(sn_raw)
                    long_n = clean_str(ln_raw)
                    rgb = parse_hex_rgb(col_raw, default_rgb)
                    display_label = format_route_label(short_n, long_n, rkey)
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

    # 1. Shapes -> Paths & Grouped Route Tree (rounds to 5 decimals BEFORE dedup)
    routes_map: dict[str, dict] = {}
    shape_ids_list: list[str] = []
    shape_idx_map: dict[str, int] = {}
    if "shapes.txt" in tables_dict:
        cleaned_shapes, (ls_s, lo_s, cnt_s) = extract_cleaned_shapes(
            tables_dict["shapes.txt"],
            round_decimals=5,
            min_points=1,
        )
        lat_sum += ls_s
        lon_sum += lo_s
        pt_count += cnt_s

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

        for sid, la, lt in cleaned_shapes:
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
        r["shapes"].sort(key=lambda s: natural_sort_key(s["shape_id"]))
    routes_out.sort(
        key=lambda r: (
            (1, [])
            if r["key"] == "__unassigned__"
            else (0, natural_sort_key(r["short_name"] or r["label"]))
        )
    )

    # 2. Stops -> Points (DuckDB stop->shape join + compact shape index list)
    if "stops.txt" in tables_dict:
        df_st = tables_dict["stops.txt"]
        if {"stop_lat", "stop_lon", "stop_id"}.issubset(df_st.columns) and not df_st.empty:
            sids_st = clean_series(df_st["stop_id"])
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
                            con = duckdb.connect(database=":memory:", config={"enable_external_access": False})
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
                    clean_series(df_st["stop_name"]).to_numpy()[valid_st].tolist()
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
