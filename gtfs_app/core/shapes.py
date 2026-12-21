"""Turn shapes.txt into clean, ordered polylines."""
import numpy as np
import pandas as pd

from gtfs_app.core.common import clean_series


def load_shape_points(df: pd.DataFrame | None) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Return (shape_ids, lon, lat) sorted by shape and sequence, without invalid rows; None if nothing is usable."""
    if df is None or df.empty:
        return None
    if not {"shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"}.issubset(df.columns):
        return None
    points = pd.DataFrame(
        {
            "sid": clean_series(df["shape_id"]),
            "lon": pd.to_numeric(df["shape_pt_lon"], errors="coerce"),
            "lat": pd.to_numeric(df["shape_pt_lat"], errors="coerce"),
            "seq": pd.to_numeric(df["shape_pt_sequence"], errors="coerce"),
        }
    )
    valid = points["sid"].ne("") & np.isfinite(points[["lon", "lat", "seq"]].astype(np.float64)).all(axis=1)
    points = points.loc[valid].sort_values(["sid", "seq"], kind="mergesort")
    if points.empty:
        return None
    return (
        points["sid"].to_numpy(),
        points["lon"].to_numpy(dtype=np.float64),
        points["lat"].to_numpy(dtype=np.float64),
    )


def shape_ranges(shape_ids: np.ndarray) -> list[tuple[int, int]]:
    """Return the [start, end) range of each run of equal shape IDs."""
    boundaries = (np.flatnonzero(shape_ids[1:] != shape_ids[:-1]) + 1).tolist()
    return list(zip([0, *boundaries], [*boundaries, len(shape_ids)]))


def drop_repeated_points(lon: np.ndarray, lat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Drop points identical to the one before them."""
    if len(lon) < 2:
        return lon, lat
    keep = np.empty(len(lon), dtype=bool)
    keep[0] = True
    keep[1:] = (lon[1:] != lon[:-1]) | (lat[1:] != lat[:-1])
    return lon[keep], lat[keep]
