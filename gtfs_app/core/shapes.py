import numpy as np
import pandas as pd

from gtfs_app.core.common import clean_series

_REQUIRED_SHAPE_COLS = {"shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"}


def extract_cleaned_shapes(
    shapes_df: pd.DataFrame | None,
    *,
    round_decimals: int | None = None,
    min_points: int = 1,
) -> tuple[list[tuple[str, np.ndarray, np.ndarray]], tuple[float, float, int]]:
    """Load, sort, optionally round, and remove consecutive duplicate points per shape_id.

    The map passes ``round_decimals=5`` before removing repeated points; Route Diff passes
    ``round_decimals=None`` to keep full float64 precision.
    """
    if shapes_df is None or shapes_df.empty or not _REQUIRED_SHAPE_COLS.issubset(shapes_df.columns):
        return [], (0.0, 0.0, 0)

    sids_s = clean_series(shapes_df["shape_id"])
    lat_s = pd.to_numeric(shapes_df["shape_pt_lat"], errors="coerce")
    lon_s = pd.to_numeric(shapes_df["shape_pt_lon"], errors="coerce")
    seq_s = pd.to_numeric(shapes_df["shape_pt_sequence"], errors="coerce")
    mask = sids_s.ne("") & np.isfinite(lat_s) & np.isfinite(lon_s) & np.isfinite(seq_s)
    if not mask.any():
        return [], (0.0, 0.0, 0)

    df_clean = pd.DataFrame(
        {
            "_sid": sids_s.loc[mask],
            "lat": lat_s.loc[mask],
            "lon": lon_s.loc[mask],
            "seq": seq_s.loc[mask],
        }
    ).sort_values(["_sid", "seq"], kind="mergesort")

    sids_arr = df_clean["_sid"].to_numpy()
    lon_arr = df_clean["lon"].to_numpy(dtype=np.float64)
    lat_arr = df_clean["lat"].to_numpy(dtype=np.float64)
    if round_decimals is not None:
        lon_arr = np.round(lon_arr, round_decimals)
        lat_arr = np.round(lat_arr, round_decimals)

    raw_stats = (float(lat_arr.sum()), float(lon_arr.sum()), len(lat_arr))

    boundaries = np.flatnonzero(sids_arr[1:] != sids_arr[:-1]) + 1
    starts = np.concatenate(([0], boundaries))
    ends = np.concatenate((boundaries, [len(sids_arr)]))

    shapes_out: list[tuple[str, np.ndarray, np.ndarray]] = []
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
        if len(la) < min_points:
            continue
        shapes_out.append((sid, la, lt))

    return shapes_out, raw_stats
