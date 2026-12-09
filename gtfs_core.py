import contextlib
import difflib
import html
import io
import zipfile
from datetime import datetime

import duckdb
import pandas as pd

PRIORITY_ORDER = [
    "agency.txt",
    "routes.txt",
    "trips.txt",
    "stop_times.txt",
    "stops.txt",
    "calendar.txt",
    "calendar_dates.txt",
    "shapes.txt",
    "frequencies.txt",
    "transfers.txt",
    "feed_info.txt",
]

GTFS_PRIMARY_KEYS = {
    "agency.txt": ["agency_id"],
    "routes.txt": ["route_id"],
    "trips.txt": ["trip_id"],
    "stops.txt": ["stop_id"],
    "stop_times.txt": ["trip_id", "stop_sequence"],
    "calendar.txt": ["service_id"],
    "calendar_dates.txt": ["service_id", "date"],
    "shapes.txt": ["shape_id", "shape_pt_sequence"],
    "frequencies.txt": ["trip_id", "start_time"],
    "transfers.txt": ["from_stop_id", "to_stop_id"],
    "feed_info.txt": ["feed_publisher_name"],
}


def sort_gtfs_filenames(filenames) -> list[str]:
    return sorted(
        filenames,
        key=lambda x: (PRIORITY_ORDER.index(x) if x in PRIORITY_ORDER else 999, x),
    )


# ---------------------------------------------------------------------------
# ZIP Loading / Saving / Reloading
# ---------------------------------------------------------------------------
def load_gtfs_tables_from_bytes(zip_bytes: bytes) -> dict[str, pd.DataFrame]:
    tables: dict[str, pd.DataFrame] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
        for file_info in z.infolist():
            if file_info.filename.endswith(".txt") and not file_info.filename.startswith("__MACOSX"):
                clean_name = file_info.filename.split("/")[-1]
                if not clean_name or file_info.file_size == 0:
                    continue
                try:
                    with z.open(file_info) as f:
                        tables[clean_name] = pd.read_csv(f, dtype=str, keep_default_na=False)
                except pd.errors.EmptyDataError:
                    continue
    return tables


def reload_single_table_from_bytes(zip_bytes: bytes, filename: str) -> pd.DataFrame:
    if not zip_bytes:
        return pd.DataFrame()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
        for file_info in z.infolist():
            if not file_info.filename.startswith("__MACOSX"):
                clean_name = file_info.filename.split("/")[-1]
                if clean_name == filename:
                    if file_info.file_size == 0:
                        return pd.DataFrame()
                    try:
                        with z.open(file_info) as f:
                            return pd.read_csv(f, dtype=str, keep_default_na=False)
                    except pd.errors.EmptyDataError:
                        return pd.DataFrame()
    return pd.DataFrame()


def create_gtfs_zip_bytes(tables_dict: dict[str, pd.DataFrame]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for filename, df in tables_dict.items():
            z.writestr(filename, df.to_csv(index=False, encoding="utf-8"))
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# GTFS Time Math & Cascaders (>24:00:00 safe)
# ---------------------------------------------------------------------------
def gtfs_time_to_seconds(time_str: str) -> int:
    if not time_str or not isinstance(time_str, str):
        return 0
    parts = time_str.strip().split(":")
    try:
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        s = int(parts[2]) if len(parts) > 2 else 0
        return h * 3600 + m * 60 + s
    except ValueError:
        return 0


def seconds_to_gtfs_time(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def shift_gtfs_time(time_str: str, delta_sec: int) -> str:
    if not time_str or not str(time_str).strip():
        return time_str
    return seconds_to_gtfs_time(gtfs_time_to_seconds(str(time_str)) + delta_sec)


def shift_time_columns(
    df: pd.DataFrame, mask, columns: list[str], delta_sec: int
) -> pd.DataFrame:
    for col in columns:
        if col in df.columns:
            df.loc[mask, col] = df.loc[mask, col].apply(
                lambda t: shift_gtfs_time(t, delta_sec)
            )
    return df


def cascade_stop_times_intra(
    stop_times_df: pd.DataFrame, trip_id: str, from_seq: int, delta_sec: int
) -> pd.DataFrame:
    new_df = stop_times_df.copy()
    seq_num = pd.to_numeric(new_df["stop_sequence"], errors="coerce")
    mask = (new_df["trip_id"] == trip_id) & (seq_num >= from_seq)
    return shift_time_columns(new_df, mask, ["arrival_time", "departure_time"], delta_sec)


def cascade_stop_times_inter(
    stop_times_df: pd.DataFrame, trip_ids: list[str], delta_sec: int
) -> pd.DataFrame:
    new_df = stop_times_df.copy()
    mask = new_df["trip_id"].isin(trip_ids)
    return shift_time_columns(new_df, mask, ["arrival_time", "departure_time"], delta_sec)


def cascade_frequencies_band(
    freq_df: pd.DataFrame,
    trip_id: str,
    target_start: str,
    downstream_starts: list[str],
    delta_sec: int,
) -> pd.DataFrame:
    new_df = freq_df.copy()
    mask_target = (new_df["trip_id"] == trip_id) & (new_df["start_time"] == target_start)
    shift_time_columns(new_df, mask_target, ["end_time"], delta_sec)
    if downstream_starts:
        mask_down = (new_df["trip_id"] == trip_id) & (
            new_df["start_time"].isin(downstream_starts)
        )
        shift_time_columns(new_df, mask_down, ["start_time", "end_time"], delta_sec)
    return new_df


def cascade_frequencies_all(
    freq_df: pd.DataFrame, trip_id: str, delta_sec: int
) -> pd.DataFrame:
    new_df = freq_df.copy()
    mask = new_df["trip_id"] == trip_id
    return shift_time_columns(new_df, mask, ["start_time", "end_time"], delta_sec)


# ---------------------------------------------------------------------------
# Service Date Range
# ---------------------------------------------------------------------------
def parse_gtfs_date(d_str: str):
    with contextlib.suppress(ValueError):
        s = str(d_str).strip()
        if len(s) == 8 and s.isdigit():
            return datetime.strptime(s, "%Y%m%d")
    return None


def get_gtfs_service_date_range(tables: dict[str, pd.DataFrame]):
    if not tables:
        return None

    all_dates = []

    if "calendar.txt" in tables and not tables["calendar.txt"].empty:
        cal = tables["calendar.txt"]
        for col in ["start_date", "end_date"]:
            if col in cal.columns:
                for val in pd.unique(cal[col].dropna()):
                    dt = parse_gtfs_date(val)
                    if dt:
                        all_dates.append(dt)

    if "calendar_dates.txt" in tables and not tables["calendar_dates.txt"].empty:
        cdates = tables["calendar_dates.txt"]
        if "date" in cdates.columns:
            valid_rows = cdates
            if "exception_type" in cdates.columns:
                added = cdates[cdates["exception_type"] != "2"]
                if not added.empty:
                    valid_rows = added
            for val in pd.unique(valid_rows["date"].dropna()):
                dt = parse_gtfs_date(val)
                if dt:
                    all_dates.append(dt)

    if not all_dates and "feed_info.txt" in tables and not tables["feed_info.txt"].empty:
        finfo = tables["feed_info.txt"]
        for col in ["feed_start_date", "feed_end_date"]:
            if col in finfo.columns:
                for val in pd.unique(finfo[col].dropna()):
                    dt = parse_gtfs_date(val)
                    if dt:
                        all_dates.append(dt)

    if not all_dates:
        return None

    min_dt = min(all_dates)
    max_dt = max(all_dates)
    now = datetime.now()

    if min_dt <= now <= max_dt:
        status = "Active"
    elif now < min_dt:
        status = "Upcoming"
    else:
        status = "Expired"

    fmt_start = f"{min_dt.strftime('%B')} {min_dt.day}, {min_dt.year}"
    fmt_end = f"{max_dt.strftime('%B')} {max_dt.day}, {max_dt.year}"
    return fmt_start, fmt_end, status


# ---------------------------------------------------------------------------
# DuckDB Cross-Feed Diff Engine
# ---------------------------------------------------------------------------
def normalize_key_value(val, col_name: str) -> str:
    s = str(val).strip()
    if "time" in col_name and ":" in s:
        parts = s.split(":")
        if len(parts) == 3 and len(parts[0]) == 1:
            return f"0{parts[0]}:{parts[1]}:{parts[2]}"
    return s


def compute_table_diff_duckdb(df_a: pd.DataFrame, df_b: pd.DataFrame, filename: str):
    cols_a = list(df_a.columns)
    cols_b = list(df_b.columns)

    added_cols = [c for c in cols_b if c not in cols_a]
    removed_cols = [c for c in cols_a if c not in cols_b]
    common_cols = [c for c in cols_a if c in cols_b]

    default_keys = GTFS_PRIMARY_KEYS.get(filename, [])
    keys = [k for k in default_keys if k in common_cols]
    if not keys:
        keys = [common_cols[0]] if common_cols else []
    if not keys:
        return None, None, None, None, {"error": f"No common columns to join `{filename}`."}

    a_df = df_a.copy()
    b_df = df_b.copy()
    for k in keys:
        a_df[k] = a_df[k].apply(lambda v: normalize_key_value(v, k))
        b_df[k] = b_df[k].apply(lambda v: normalize_key_value(v, k))

    compare_cols = [c for c in common_cols if c not in keys]

    con = duckdb.connect(database=":memory:")
    con.register("tbl_a", a_df)
    con.register("tbl_b", b_df)

    join_cond = " AND ".join([f'a."{k}" = b."{k}"' for k in keys])
    key_selects = ", ".join([f'COALESCE(a."{k}", b."{k}") AS "{k}"' for k in keys])

    if compare_cols:
        distinct_checks = [f'a."{c}" IS DISTINCT FROM b."{c}"' for c in compare_cols]
        mod_cond = " OR ".join(distinct_checks)
        status_sql = f"""
            CASE
                WHEN b."{keys[0]}" IS NULL THEN 'REMOVED'
                WHEN a."{keys[0]}" IS NULL THEN 'ADDED'
                WHEN ({mod_cond}) THEN 'MODIFIED'
                ELSE 'UNCHANGED'
            END AS _diff_status
        """
    else:
        status_sql = f"""
            CASE
                WHEN b."{keys[0]}" IS NULL THEN 'REMOVED'
                WHEN a."{keys[0]}" IS NULL THEN 'ADDED'
                ELSE 'UNCHANGED'
            END AS _diff_status
        """

    a_cols_sql = [f'a."{c}" AS "a_{c}"' for c in a_df.columns if c not in keys]
    b_cols_sql = [f'b."{c}" AS "b_{c}"' for c in b_df.columns if c not in keys]
    all_col_selects = ", ".join(a_cols_sql + b_cols_sql)
    extra_str = f", {all_col_selects}" if all_col_selects else ""

    query = f"""
        SELECT
            {key_selects},
            {status_sql}
            {extra_str}
        FROM tbl_a a
        FULL OUTER JOIN tbl_b b ON {join_cond}
        ORDER BY {', '.join([f'"{k}"' for k in keys])}
    """

    merged_df = con.execute(query).df()
    con.close()

    counts = merged_df["_diff_status"].value_counts().to_dict()
    summary = {
        "keys": keys,
        "added": int(counts.get("ADDED", 0)),
        "removed": int(counts.get("REMOVED", 0)),
        "modified": int(counts.get("MODIFIED", 0)),
        "unchanged": int(counts.get("UNCHANGED", 0)),
        "added_cols": added_cols,
        "removed_cols": removed_cols,
        "common_cols": common_cols,
        "compare_cols": compare_cols,
    }
    return merged_df, a_df, b_df, summary, None


# ---------------------------------------------------------------------------
# Git-Style Text Diff HTML Generator (No External Dependencies)
# ---------------------------------------------------------------------------
def build_text_diff_html(
    tables_a: dict[str, pd.DataFrame],
    tables_b: dict[str, pd.DataFrame],
    selected_file: str,
    split_view: bool = True,
    max_rows=500,
    name_a: str = "Feed A",
    name_b: str = "Feed B",
) -> str:
    in_a = selected_file in tables_a
    in_b = selected_file in tables_b

    if not in_a:
        old_lines = []
        df_b = tables_b[selected_file]
        new_lines = (df_b if max_rows == "All" else df_b.head(int(max_rows))).to_csv(index=False).splitlines()
    elif not in_b:
        df_a = tables_a[selected_file]
        old_lines = (df_a if max_rows == "All" else df_a.head(int(max_rows))).to_csv(index=False).splitlines()
        new_lines = []
    else:
        df_a = tables_a[selected_file].copy()
        df_b = tables_b[selected_file].copy()
        sort_keys = [
            k for k in GTFS_PRIMARY_KEYS.get(selected_file, [])
            if k in df_a.columns and k in df_b.columns
        ]
        if sort_keys:
            df_a = df_a.sort_values(by=sort_keys)
            df_b = df_b.sort_values(by=sort_keys)
        if max_rows != "All":
            df_a = df_a.head(int(max_rows))
            df_b = df_b.head(int(max_rows))
        old_lines = df_a.to_csv(index=False).splitlines()
        new_lines = df_b.to_csv(index=False).splitlines()

    if split_view:
        table_html = difflib.HtmlDiff(wrapcolumn=120).make_table(
            old_lines,
            new_lines,
            fromdesc=f"{name_a} ({selected_file})",
            todesc=f"{name_b} ({selected_file})",
            context=False,
        )
        return f"""
        <div class="gtfs-text-diff-wrap">
            {table_html}
        </div>
        """

    unified = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"{name_a}/{selected_file}",
            tofile=f"{name_b}/{selected_file}",
            lineterm="",
        )
    )
    if not unified:
        return "<div class='p-3 text-sm text-gray-500'>No differences in the selected rows.</div>"

    rows_html = []
    for line in unified:
        esc = html.escape(line)
        if line.startswith("+++") or line.startswith("---"):
            cls = "u-meta"
        elif line.startswith("@@"):
            cls = "u-hunk"
        elif line.startswith("+"):
            cls = "u-add"
        elif line.startswith("-"):
            cls = "u-del"
        else:
            cls = "u-ctx"
        rows_html.append(f"<div class='{cls}'>{esc or '&nbsp;'}</div>")
    return f"<div class='gtfs-unified-diff'>{''.join(rows_html)}</div>"