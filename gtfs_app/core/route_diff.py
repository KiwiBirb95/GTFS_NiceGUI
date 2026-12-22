import json
import math
import re

import numpy as np
import pandas as pd

from gtfs_app.core.common import clean_series, format_route_label, natural_sort_key
from gtfs_app.core.shapes import extract_cleaned_shapes

_GRID_OFFSET = np.int64(1 << 30)


def _norm_key(val: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(val or "").upper())


def _extract_route_geometries(
    tables_dict: dict[str, pd.DataFrame] | None,
    split_by_direction: bool = False,
    merge_all: bool = False,
) -> tuple[dict[tuple[str, str], dict], tuple[float, float, int]]:
    """Group cleaned shape polylines by normalized route key (or whole network)."""
    if not tables_dict or "shapes.txt" not in tables_dict:
        return {}, (0.0, 0.0, 0)

    df_s = tables_dict["shapes.txt"]
    if (
        df_s.empty
        or not {"shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"}.issubset(df_s.columns)
    ):
        return {}, (0.0, 0.0, 0)

    shape_targets: dict[str, list[tuple[tuple[str, str], str, str, str]]] = {}
    if not merge_all:
        if "trips.txt" not in tables_dict:
            return {}, (0.0, 0.0, 0)
        tr = tables_dict["trips.txt"]
        if tr.empty or not {"shape_id", "route_id"}.issubset(tr.columns):
            return {}, (0.0, 0.0, 0)

        # 1. Map route_id -> canonical punctuation-agnostic matching key + human label
        route_info: dict[str, tuple[str, str, str]] = {}
        ro = tables_dict.get("routes.txt")
        if ro is not None and not ro.empty and "route_id" in ro.columns:
            rids_r = clean_series(ro["route_id"])
            valid_r = rids_r.ne("")
            if valid_r.any():
                ro_v = ro.loc[valid_r]
                n_r = len(ro_v)
                empty_r = [""] * n_r
                rid_list = rids_r.loc[valid_r].tolist()
                sn_list = clean_series(ro_v["route_short_name"]).tolist() if "route_short_name" in ro_v.columns else empty_r
                ln_list = clean_series(ro_v["route_long_name"]).tolist() if "route_long_name" in ro_v.columns else empty_r
                for rid, sn, ln in zip(rid_list, sn_list, ln_list):
                    if rid in route_info:
                        continue
                    label = format_route_label(sn, ln, rid)
                    sn_norm = _norm_key(sn)
                    ln_norm = _norm_key(ln)
                    if sn_norm:
                        base_key = f"sn:{sn_norm}"
                    elif ln_norm:
                        base_key = f"ln:{ln_norm}"
                    else:
                        base_key = f"id:{_norm_key(rid)}"
                    route_info[rid] = (base_key, label, sn or ln or rid)

        # 2. Link shape_id -> list of (group_key, label, short_name, rid_norm)
        tr_sids = clean_series(tr["shape_id"])
        tr_rids = clean_series(tr["route_id"])
        tr_mask = tr_sids.ne("") & tr_rids.ne("")
        if not tr_mask.any():
            return {}, (0.0, 0.0, 0)

        has_dir = split_by_direction and "direction_id" in tr.columns
        tr_dirs = (
            clean_series(tr.loc[tr_mask, "direction_id"])
            if has_dir
            else pd.Series([""] * int(tr_mask.sum()), index=tr.index[tr_mask])
        )
        links_df = pd.DataFrame(
            {
                "_sid": tr_sids.loc[tr_mask],
                "_rid": tr_rids.loc[tr_mask],
                "_dir": tr_dirs,
            }
        )
        if split_by_direction:
            links_df = links_df.drop_duplicates(subset=["_sid", "_rid", "_dir"])
        else:
            links_df = links_df.drop_duplicates(subset=["_sid"])

        for sid, rid, dir_id in zip(
            links_df["_sid"].tolist(),
            links_df["_rid"].tolist(),
            links_df["_dir"].tolist(),
        ):
            base_key, base_label, short_n = route_info.get(
                rid,
                (f"id:{_norm_key(rid)}", rid, rid),
            )
            g_dir = dir_id if split_by_direction else ""
            label = f"{base_label} (Dir {g_dir})" if (split_by_direction and g_dir) else base_label
            shape_targets.setdefault(sid, []).append(((base_key, g_dir), label, short_n, _norm_key(rid)))

    # 3. Extract finite, sorted polyline arrays per shape_id WITHOUT rounding before dedup
    cleaned_shapes, _ = extract_cleaned_shapes(df_s, round_decimals=None, min_points=2)
    if not cleaned_shapes:
        return {}, (0.0, 0.0, 0)

    groups: dict[tuple[str, str], dict] = {}
    lat_sum = 0.0
    lon_sum = 0.0
    pt_count = 0

    for sid, la, lt in cleaned_shapes:
        targets = (
            [(("network", ""), "Whole Network", "Network", "")]
            if merge_all
            else shape_targets.get(sid)
        )
        if not targets:
            continue

        lat_sum += float(lt.sum())
        lon_sum += float(la.sum())
        pt_count += len(la)

        for gkey, label, short_n, rid_norm in targets:
            grp = groups.get(gkey)
            if grp is None:
                grp = {
                    "label": label,
                    "short_name": short_n,
                    "dir_id": gkey[1],
                    "route_ids": set(),
                    "shapes": [],
                }
                groups[gkey] = grp
            if rid_norm:
                grp["route_ids"].add(rid_norm)
            grp["shapes"].append((sid, la, lt))

    return groups, (lat_sum, lon_sum, pt_count)


def _densify_polyline(
    mx: np.ndarray,
    my: np.ndarray,
    lon: np.ndarray,
    lat: np.ndarray,
    step_m: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    if len(mx) < 2:
        return mx, my, lon, lat
    dx = np.diff(mx)
    dy = np.diff(my)
    seg_len = np.hypot(dx, dy)
    counts = np.maximum(1, np.ceil(seg_len / step_m).astype(np.int64))
    if np.all(counts == 1):
        return mx, my, lon, lat

    total = int(counts.sum()) + 1
    out_mx = np.empty(total, dtype=np.float64)
    out_my = np.empty(total, dtype=np.float64)
    out_lon = np.empty(total, dtype=np.float64)
    out_lat = np.empty(total, dtype=np.float64)
    dlon = np.diff(lon)
    dlat = np.diff(lat)
    pos = 0
    for i, c in enumerate(counts):
        if c == 1:
            out_mx[pos] = mx[i]
            out_my[pos] = my[i]
            out_lon[pos] = lon[i]
            out_lat[pos] = lat[i]
            pos += 1
        else:
            t = np.arange(c, dtype=np.float64) / c
            out_mx[pos : pos + c] = mx[i] + dx[i] * t
            out_my[pos : pos + c] = my[i] + dy[i] * t
            out_lon[pos : pos + c] = lon[i] + dlon[i] * t
            out_lat[pos : pos + c] = lat[i] + dlat[i] * t
            pos += c
    out_mx[-1] = mx[-1]
    out_my[-1] = my[-1]
    out_lon[-1] = lon[-1]
    out_lat[-1] = lat[-1]
    return out_mx, out_my, out_lon, out_lat


def _build_expanded_grid(polys_xy: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]], cell: float) -> np.ndarray:
    xs = np.concatenate([p[0] for p in polys_xy])
    ys = np.concatenate([p[1] for p in polys_xy])
    gx = np.floor(xs / cell).astype(np.int64)
    gy = np.floor(ys / cell).astype(np.int64)
    shifts = [
        ((gx + dx + _GRID_OFFSET) << 32) | (gy + dy + _GRID_OFFSET)
        for dx in (-1, 0, 1)
        for dy in (-1, 0, 1)
    ]
    return np.unique(np.concatenate(shifts))


def _query_grid(grid: np.ndarray, xs: np.ndarray, ys: np.ndarray, cell: float) -> np.ndarray:
    if len(grid) == 0 or len(xs) == 0:
        return np.zeros(len(xs), dtype=bool)
    qk = ((np.floor(xs / cell).astype(np.int64) + _GRID_OFFSET) << 32) | (
        np.floor(ys / cell).astype(np.int64) + _GRID_OFFSET
    )
    idx = np.searchsorted(grid, qk)
    return (idx < len(grid)) & (grid[np.minimum(idx, len(grid) - 1)] == qk)


def _extract_runs(
    lon: np.ndarray,
    lat: np.ndarray,
    mx: np.ndarray,
    my: np.ndarray,
    mask: np.ndarray,
) -> tuple[list[tuple[list[list[float]], np.ndarray, np.ndarray, float]], list[tuple[list[list[float]], np.ndarray, np.ndarray, float]]]:
    """Split polyline segments along a boolean mask into (true_runs, false_runs)."""
    n_seg = len(mask)
    if n_seg == 0:
        return [], []
    seg_lens = np.hypot(np.diff(mx), np.diff(my))
    changes = np.flatnonzero(mask[1:] != mask[:-1]) + 1
    starts = np.concatenate(([0], changes))
    ends = np.concatenate((changes, [n_seg]))

    true_runs = []
    false_runs = []
    for a, b in zip(starts, ends):
        run_len = float(seg_lens[a:b].sum())
        if run_len <= 0.5:
            continue
        la = np.round(lon[a : b + 1], 5)
        lt = np.round(lat[a : b + 1], 5)
        if len(la) > 1:
            keep = np.empty(len(la), dtype=bool)
            keep[0] = True
            keep[1:] = (la[1:] != la[:-1]) | (lt[1:] != lt[:-1])
            la = la[keep]
            lt = lt[keep]
        if len(la) < 2:
            continue
        coords = np.column_stack((la, lt)).tolist()
        mid_x = 0.5 * (mx[a:b] + mx[a + 1 : b + 1])
        mid_y = 0.5 * (my[a:b] + my[a + 1 : b + 1])
        item = (coords, mid_x, mid_y, run_len)
        if mask[a]:
            true_runs.append(item)
        else:
            false_runs.append(item)
    return true_runs, false_runs


def _dedup_corridor_runs(
    runs: list[tuple[list[list[float]], np.ndarray, np.ndarray, float]],
    seen_cells: set[int],
    dedup_cell_m: float,
    already_emitted: bool,
) -> tuple[list[tuple[list[list[float]], float]], float, bool]:
    """Deduplicate overlapping shapes/short-turns for clean distance metrics & compact geometry."""
    emitted: list[tuple[list[list[float]], float]] = []
    unique_m = 0.0
    for coords, mid_x, mid_y, run_len in runs:
        gx = np.floor(mid_x / dedup_cell_m).astype(np.int64)
        gy = np.floor(mid_y / dedup_cell_m).astype(np.int64)
        keys = (((gx + _GRID_OFFSET) << 32) | (gy + _GRID_OFFSET)).tolist()
        if not keys:
            continue
        unseen = sum(1 for k in keys if k not in seen_cells)
        frac_new = unseen / len(keys)
        unique_m += run_len * frac_new
        seen_cells.update(keys)
        if frac_new >= 0.20 or not already_emitted:
            emitted.append((coords, run_len))
            already_emitted = True
    return emitted, unique_m, already_emitted


def _compute_route_bbox(shapes_list: list[tuple[str, np.ndarray, np.ndarray]]) -> list[float] | None:
    if not shapes_list:
        return None
    min_lon = min(float(s[1].min()) for s in shapes_list)
    min_lat = min(float(s[2].min()) for s in shapes_list)
    max_lon = max(float(s[1].max()) for s in shapes_list)
    max_lat = max(float(s[2].max()) for s in shapes_list)
    return [round(min_lon, 5), round(min_lat, 5), round(max_lon, 5), round(max_lat, 5)]


def _build_route_endpoints(
    shapes_a: list[tuple[str, np.ndarray, np.ndarray]],
    shapes_b: list[tuple[str, np.ndarray, np.ndarray]],
    cluster_deg: float = 0.0012,
) -> list[dict]:
    """Cluster start/end coordinates across both feeds (~120m radius) to avoid zoomed-out overlap."""
    raw = []
    for feed_tag, shapes in (("A", shapes_a), ("B", shapes_b)):
        for _, lon, lat in shapes:
            if len(lon) < 2:
                continue
            raw.append((float(lon[0]), float(lat[0]), "s", feed_tag))
            raw.append((float(lon[-1]), float(lat[-1]), "e", feed_tag))

    thresh_sq = cluster_deg * cluster_deg
    clusters = []
    for lo, la, kind, ftag in raw:
        hit = None
        for cl in clusters:
            dx = lo - cl["lon"]
            dy = la - cl["lat"]
            if (dx * dx + dy * dy) <= thresh_sq:
                hit = cl
                break
        if hit is not None:
            hit["sum_lon"] += lo
            hit["sum_lat"] += la
            hit["cnt"] += 1
            hit["lon"] = hit["sum_lon"] / hit["cnt"]
            hit["lat"] = hit["sum_lat"] / hit["cnt"]
            hit["kinds"].add(kind)
            hit["feeds"].add(ftag)
        else:
            clusters.append(
                {
                    "sum_lon": lo,
                    "sum_lat": la,
                    "cnt": 1,
                    "lon": lo,
                    "lat": la,
                    "kinds": {kind},
                    "feeds": {ftag},
                }
            )

    out = []
    for cl in clusters:
        ks = cl["kinds"]
        fs = cl["feeds"]
        k_code = "se" if ("s" in ks and "e" in ks) else ("s" if "s" in ks else "e")
        f_code = "AB" if ("A" in fs and "B" in fs) else ("B" if "B" in fs else "A")
        out.append({"pos": [round(cl["lon"], 5), round(cl["lat"], 5)], "k": k_code, "f": f_code})
    return out


def _format_pair_label(ga: dict, gb: dict) -> str:
    la = ga["label"]
    lb = gb["label"]
    if _norm_key(la) == _norm_key(lb):
        return lb
    return f"{la} → {lb}"


def _route_key_str(gkey: tuple[str, str], split_by_direction: bool) -> str:
    base_key, g_dir = gkey
    return f"{base_key}|dir:{g_dir}" if split_by_direction else f"{base_key}|all"


def _pair_route_groups(
    groups_a: dict[tuple[str, str], dict],
    groups_b: dict[tuple[str, str], dict],
    split_by_direction: bool,
    to_meters,
    tol: float,
) -> list[tuple[str, dict | None, dict | None, str, str]]:
    """Synthesize common pairings via (1) normalized name, (2) shared route_id, (3) geometric overlap."""
    paired: list[tuple[str, dict | None, dict | None, str, str]] = []
    rem_a = set(groups_a.keys())
    rem_b = set(groups_b.keys())

    # Pass 1: Normalized punctuation-agnostic name key (handles 'Metro A-Line' vs 'Metro A Line')
    common = sorted(rem_a & rem_b)
    for gkey in common:
        ga = groups_a[gkey]
        gb = groups_b[gkey]
        paired.append((_route_key_str(gkey, split_by_direction), ga, gb, _format_pair_label(ga, gb), gb["short_name"]))
        rem_a.discard(gkey)
        rem_b.discard(gkey)

    # Pass 2: Shared route_id fallback (handles renames like 'Blue Line' -> 'A Line')
    for ka in sorted(rem_a):
        ga = groups_a[ka]
        rids_a = ga.get("route_ids") or set()
        if not rids_a:
            continue
        match_kb = None
        for kb in sorted(rem_b):
            if ka[1] != kb[1]:
                continue
            gb = groups_b[kb]
            if rids_a & (gb.get("route_ids") or set()):
                match_kb = kb
                break
        if match_kb is not None:
            gb = groups_b[match_kb]
            paired.append((_route_key_str(match_kb, split_by_direction), ga, gb, _format_pair_label(ga, gb), gb["short_name"]))
            rem_a.discard(ka)
            rem_b.discard(match_kb)

    # Pass 3: Spatial overlap fallback (when both name and route_id changed)
    if rem_a and rem_b:
        step_ov = max(30.0, tol)
        cell_ov = max(25.0, tol * 0.75)
        pad_deg = max(0.0025, tol / 40000.0)

        def prep_spatial(grp_map, keys):
            prep = {}
            for k in keys:
                shapes = grp_map[k]["shapes"]
                bbox = _compute_route_bbox(shapes)
                if not bbox:
                    continue
                polys = []
                for _, lon, lat in shapes:
                    mx, my = to_meters(lon, lat)
                    polys.append(_densify_polyline(mx, my, lon, lat, step_ov))
                xs = np.concatenate([p[0] for p in polys])
                ys = np.concatenate([p[1] for p in polys])
                grid = _build_expanded_grid(polys, cell_ov)
                prep[k] = (bbox, xs, ys, grid)
            return prep

        prep_a = prep_spatial(groups_a, rem_a)
        prep_b = prep_spatial(groups_b, rem_b)

        candidates = []
        for ka, (ba, ax, ay, grid_a) in prep_a.items():
            for kb, (bb, bx, by, grid_b) in prep_b.items():
                if ka[1] != kb[1]:
                    continue
                if (
                    ba[2] + pad_deg < bb[0]
                    or bb[2] + pad_deg < ba[0]
                    or ba[3] + pad_deg < bb[1]
                    or bb[3] + pad_deg < ba[1]
                ):
                    continue
                frac_a = float(np.mean(_query_grid(grid_b, ax, ay, cell_ov)))
                frac_b = float(np.mean(_query_grid(grid_a, bx, by, cell_ov)))
                hi = max(frac_a, frac_b)
                lo = min(frac_a, frac_b)
                if hi >= 0.50 and lo >= 0.25:
                    candidates.append((0.6 * hi + 0.4 * lo, ka, kb))

        candidates.sort(key=lambda item: -item[0])
        for _, ka, kb in candidates:
            if ka not in rem_a or kb not in rem_b:
                continue
            ga = groups_a[ka]
            gb = groups_b[kb]
            paired.append((_route_key_str(kb, split_by_direction), ga, gb, _format_pair_label(ga, gb), gb["short_name"]))
            rem_a.discard(ka)
            rem_b.discard(kb)

    # Unpaired removed & added routes
    for ka in sorted(rem_a):
        ga = groups_a[ka]
        paired.append((_route_key_str(ka, split_by_direction), ga, None, ga["label"], ga["short_name"]))
    for kb in sorted(rem_b):
        gb = groups_b[kb]
        paired.append((_route_key_str(kb, split_by_direction), None, gb, gb["label"], gb["short_name"]))

    return paired


def compute_route_diff_bytes(
    tables_a: dict[str, pd.DataFrame] | None,
    tables_b: dict[str, pd.DataFrame] | None,
    tolerance_m: float = 50.0,
    split_by_direction: bool = False,
    compare_mode: str = "by_route",
) -> bytes:
    """Compare GTFS route alignments ignoring route_color/route_id/shape_id churn."""
    whole = compare_mode == "whole_network"
    groups_a, stats_a = _extract_route_geometries(
        tables_a,
        split_by_direction=False if whole else split_by_direction,
        merge_all=whole,
    )
    groups_b, stats_b = _extract_route_geometries(
        tables_b,
        split_by_direction=False if whole else split_by_direction,
        merge_all=whole,
    )

    total_lat = stats_a[0] + stats_b[0]
    total_lon = stats_a[1] + stats_b[1]
    total_pts = stats_a[2] + stats_b[2]
    center_lat = (total_lat / total_pts) if total_pts > 0 else 34.0522
    center_lon = (total_lon / total_pts) if total_pts > 0 else -118.2437

    if not groups_a and not groups_b:
        empty_payload = {
            "summary": {
                "total_routes": 0,
                "added_routes": 0,
                "removed_routes": 0,
                "modified_routes": 0,
                "unchanged_routes": 0,
                "total_added_km": 0.0,
                "total_removed_km": 0.0,
                "tolerance_m": float(tolerance_m),
                "split_by_direction": False if whole else bool(split_by_direction),
                "compare_mode": "whole_network" if whole else "by_route",
            },
            "center_lat": center_lat,
            "center_lon": center_lon,
            "zoom": 10,
            "routes": [],
            "segments": [],
        }
        return json.dumps(empty_payload, separators=(",", ":"), allow_nan=False).encode("utf-8")

    tol = max(10.0, float(tolerance_m))
    cell_m = max(12.0, tol * 0.65)
    step_m = max(18.0, tol * 0.6)
    dedup_cell_m = max(15.0, tol * 0.5)

    cos_lat = max(0.1, math.cos(math.radians(center_lat)))
    scale_x = 111320.0 * cos_lat
    scale_y = 110540.0

    def to_meters(lon: np.ndarray, lat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return (lon - center_lon) * scale_x, (lat - center_lat) * scale_y

    routes_out = []
    segments_out = []
    added_routes_cnt = 0
    removed_routes_cnt = 0
    modified_routes_cnt = 0
    unchanged_routes_cnt = 0
    total_added_m = 0.0
    total_removed_m = 0.0

    if whole:
        pair_items = [
            (
                "network|all",
                groups_a.get(("network", "")),
                groups_b.get(("network", "")),
                "Whole Network",
                "Network",
            )
        ]
    else:
        pair_items = _pair_route_groups(groups_a, groups_b, split_by_direction, to_meters, tol)

    for rkey_str, ga, gb, label, short_name in pair_items:
        shapes_a = ga["shapes"] if ga else []
        shapes_b = gb["shapes"] if gb else []

        bbox = _compute_route_bbox(shapes_a + shapes_b)
        added_m = 0.0
        removed_m = 0.0
        unchanged_m = 0.0

        if ga and not gb:
            seen_rem: set[int] = set()
            emitted_rem = False
            for _, lon, lat in shapes_a:
                mx, my = to_meters(lon, lat)
                all_false = np.zeros(len(mx) - 1, dtype=bool)
                _, f_runs = _extract_runs(lon, lat, mx, my, all_false)
                em_list, u_m, emitted_rem = _dedup_corridor_runs(f_runs, seen_rem, dedup_cell_m, emitted_rem)
                removed_m += u_m
                for coords, rlen in em_list:
                    segments_out.append({"rk": rkey_str, "label": label, "st": "removed", "path": coords, "km": round(rlen / 1000.0, 2)})
            status = "removed_route"
            removed_routes_cnt += 1
        elif gb and not ga:
            seen_add: set[int] = set()
            emitted_add = False
            for _, lon, lat in shapes_b:
                mx, my = to_meters(lon, lat)
                all_false = np.zeros(len(mx) - 1, dtype=bool)
                _, f_runs = _extract_runs(lon, lat, mx, my, all_false)
                em_list, u_m, emitted_add = _dedup_corridor_runs(f_runs, seen_add, dedup_cell_m, emitted_add)
                added_m += u_m
                for coords, rlen in em_list:
                    segments_out.append({"rk": rkey_str, "label": label, "st": "added", "path": coords, "km": round(rlen / 1000.0, 2)})
            status = "added_route"
            added_routes_cnt += 1
        else:
            polys_a = []
            for _, lon, lat in shapes_a:
                mx, my = to_meters(lon, lat)
                polys_a.append(_densify_polyline(mx, my, lon, lat, step_m))
            polys_b = []
            for _, lon, lat in shapes_b:
                mx, my = to_meters(lon, lat)
                polys_b.append(_densify_polyline(mx, my, lon, lat, step_m))

            grid_b = _build_expanded_grid(polys_b, cell_m)
            grid_a = _build_expanded_grid(polys_a, cell_m)

            seen_unchanged: set[int] = set()
            seen_removed: set[int] = set()
            seen_added: set[int] = set()
            emitted_unchanged = False
            emitted_removed = False
            emitted_added = False

            for mx, my, lon, lat in polys_a:
                mid_x = 0.5 * (mx[:-1] + mx[1:])
                mid_y = 0.5 * (my[:-1] + my[1:])
                matched = _query_grid(grid_b, mid_x, mid_y, cell_m)
                t_runs, f_runs = _extract_runs(lon, lat, mx, my, matched)

                em_u, u_m, emitted_unchanged = _dedup_corridor_runs(t_runs, seen_unchanged, dedup_cell_m, emitted_unchanged)
                unchanged_m += u_m
                for coords, rlen in em_u:
                    segments_out.append({"rk": rkey_str, "label": label, "st": "unchanged", "path": coords, "km": round(rlen / 1000.0, 2)})

                em_r, r_m, emitted_removed = _dedup_corridor_runs(f_runs, seen_removed, dedup_cell_m, emitted_removed)
                removed_m += r_m
                for coords, rlen in em_r:
                    segments_out.append({"rk": rkey_str, "label": label, "st": "removed", "path": coords, "km": round(rlen / 1000.0, 2)})

            for mx, my, lon, lat in polys_b:
                mid_x = 0.5 * (mx[:-1] + mx[1:])
                mid_y = 0.5 * (my[:-1] + my[1:])
                matched = _query_grid(grid_a, mid_x, mid_y, cell_m)
                _, f_runs = _extract_runs(lon, lat, mx, my, matched)

                em_a, a_m, emitted_added = _dedup_corridor_runs(f_runs, seen_added, dedup_cell_m, emitted_added)
                added_m += a_m
                for coords, rlen in em_a:
                    segments_out.append({"rk": rkey_str, "label": label, "st": "added", "path": coords, "km": round(rlen / 1000.0, 2)})

            if (added_m + removed_m) >= max(25.0, tol):
                status = "modified"
                modified_routes_cnt += 1
            else:
                status = "unchanged"
                unchanged_routes_cnt += 1

        total_added_m += added_m
        total_removed_m += removed_m
        routes_out.append(
            {
                "key": rkey_str,
                "label": label,
                "short_name": short_name,
                "status": status,
                "added_km": round(added_m / 1000.0, 2),
                "removed_km": round(removed_m / 1000.0, 2),
                "unchanged_km": round(unchanged_m / 1000.0, 2),
                "shapes_a": len(shapes_a),
                "shapes_b": len(shapes_b),
                "bbox": bbox,
                "ep": [] if whole else _build_route_endpoints(shapes_a, shapes_b),
            }
        )

    routes_out.sort(
        key=lambda r: (
            (1, natural_sort_key(r["short_name"] or r["label"]))
            if r["status"] == "unchanged"
            else (0, -(r["added_km"] + r["removed_km"]), natural_sort_key(r["short_name"] or r["label"]))
        )
    )

    payload = {
        "summary": {
            "total_routes": len(routes_out),
            "added_routes": added_routes_cnt,
            "removed_routes": removed_routes_cnt,
            "modified_routes": modified_routes_cnt,
            "unchanged_routes": unchanged_routes_cnt,
            "total_added_km": round(total_added_m / 1000.0, 2),
            "total_removed_km": round(total_removed_m / 1000.0, 2),
            "tolerance_m": tol,
            "split_by_direction": False if whole else bool(split_by_direction),
            "compare_mode": "whole_network" if whole else "by_route",
        },
        "center_lat": center_lat,
        "center_lon": center_lon,
        "zoom": 10,
        "routes": routes_out,
        "segments": segments_out,
    }
    return json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
