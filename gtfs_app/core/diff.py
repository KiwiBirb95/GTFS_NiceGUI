"""Table and text comparison of two feeds."""
import difflib
import html

import duckdb
import pandas as pd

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

GTFS_FALLBACK_KEYS = {
    "routes.txt": [["route_short_name"], ["route_long_name"], ["route_short_name", "route_long_name"]],
    "stops.txt": [["stop_code"], ["stop_name"]],
    "agency.txt": [["agency_name"]],
    "calendar.txt": [["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]],
}


def _composite_key_set(df: pd.DataFrame, keys: list[str]) -> set[tuple[str, ...]]:
    if df.empty or not keys:
        return set()
    cols = [df[k].fillna("").astype(str).str.strip().tolist() for k in keys]
    return {tup for tup in zip(*cols) if any(tup)}


def _key_overlap_ratio(df_a: pd.DataFrame, df_b: pd.DataFrame, keys: list[str]) -> float:
    """Return fraction of distinct non-empty keys shared between Feed A and Feed B (0.0 to 1.0)."""
    sa = _composite_key_set(df_a, keys)
    sb = _composite_key_set(df_b, keys)
    denom = max(len(sa), len(sb))
    return (len(sa & sb) / denom) if denom else 0.0


def normalize_key_value(val, col_name: str) -> str:
    s = str(val).strip()
    if "time" in col_name and ":" in s:
        parts = s.split(":")
        if len(parts) == 3 and len(parts[0]) == 1:
            return f"0{parts[0]}:{parts[1]}:{parts[2]}"
    return s


def _quote_ident(name: str) -> str:
    """Quote a SQL identifier. Column names come from uploaded files, so they are untrusted."""
    return '"' + str(name).replace('"', '""') + '"'


def compute_table_diff_duckdb(
    df_a: pd.DataFrame,
    df_b: pd.DataFrame,
    filename: str,
    match_keys: list[str] | None = None,
    ignore_surrogate_ids: bool = True,
    ignore_cols: list[str] | None = None,
    dedup: bool = False,
    auto_fallback: bool = True,
):
    cols_a = list(df_a.columns)
    cols_b = list(df_b.columns)

    added_cols = [c for c in cols_b if c not in cols_a]
    removed_cols = [c for c in cols_a if c not in cols_b]
    common_cols = [c for c in cols_a if c in cols_b]

    primary_keys = [k for k in GTFS_PRIMARY_KEYS.get(filename, []) if k in common_cols]
    explicit_keys = [k for k in (match_keys or []) if k in common_cols]
    auto_note = ""

    if explicit_keys:
        keys = explicit_keys
    else:
        keys = list(primary_keys) if primary_keys else ([common_cols[0]] if common_cols else [])
        if (
            keys
            and auto_fallback
            and filename in GTFS_FALLBACK_KEYS
            and max(len(df_a), len(df_b)) <= 100_000
        ):
            primary_overlap = _key_overlap_ratio(df_a, df_b, keys)
            if primary_overlap < 0.20:
                best_cand = None
                best_overlap = primary_overlap
                for cand in GTFS_FALLBACK_KEYS[filename]:
                    if not all(c in common_cols for c in cand):
                        continue
                    ov = _key_overlap_ratio(df_a, df_b, cand)
                    if ov >= 0.35 and ov > best_overlap + 0.15:
                        best_overlap = ov
                        best_cand = cand
                if best_cand:
                    orig_str = ", ".join(keys)
                    keys = list(best_cand)
                    auto_note = (
                        f"{int(round(primary_overlap * 100))}% overlap on {orig_str} — "
                        f"auto-matched by {', '.join(keys)} ({int(round(best_overlap * 100))}% overlap)"
                    )

    if not keys:
        return None, None, None, None, {"error": f"No common columns to join `{filename}`."}

    a_df = df_a.copy()
    b_df = df_b.copy()
    for k in keys:
        a_df[k] = a_df[k].apply(lambda v: normalize_key_value(v, k))
        b_df[k] = b_df[k].apply(lambda v: normalize_key_value(v, k))

    ignore_set = set(ignore_cols or [])
    if ignore_surrogate_ids:
        for pk in primary_keys:
            if pk not in keys:
                ignore_set.add(pk)

    compare_cols = [c for c in common_cols if c not in keys and c not in ignore_set]

    q = _quote_ident
    part_expr = ", ".join(q(k) for k in keys)
    tie_a = compare_cols + [c for c in a_df.columns if c not in keys and c not in compare_cols]
    tie_b = compare_cols + [c for c in b_df.columns if c not in keys and c not in compare_cols]
    order_a = ", ".join(q(c) for c in tie_a) if tie_a else "1"
    order_b = ", ".join(q(c) for c in tie_b) if tie_b else "1"

    join_cond = " AND ".join([f'a.{q(k)} = b.{q(k)}' for k in keys]) + " AND a._occ = b._occ"
    key_selects = ", ".join([f'COALESCE(a.{q(k)}, b.{q(k)}) AS {q(k)}' for k in keys])

    if compare_cols:
        distinct_checks = [f'a.{q(c)} IS DISTINCT FROM b.{q(c)}' for c in compare_cols]
        mod_cond = " OR ".join(distinct_checks)
        status_sql = f"""
            CASE
                WHEN b._occ IS NULL THEN 'REMOVED'
                WHEN a._occ IS NULL THEN 'ADDED'
                WHEN ({mod_cond}) THEN 'MODIFIED'
                ELSE 'UNCHANGED'
            END AS _diff_status
        """
    else:
        status_sql = """
            CASE
                WHEN b._occ IS NULL THEN 'REMOVED'
                WHEN a._occ IS NULL THEN 'ADDED'
                ELSE 'UNCHANGED'
            END AS _diff_status
        """

    a_cols_sql = [f'a.{q(c)} AS {q("a_" + c)}' for c in a_df.columns if c not in keys]
    b_cols_sql = [f'b.{q(c)} AS {q("b_" + c)}' for c in b_df.columns if c not in keys]
    all_col_selects = ", ".join(a_cols_sql + b_cols_sql)
    extra_str = f", {all_col_selects}" if all_col_selects else ""

    sort_terms = []
    for k in keys:
        k_expr = f'COALESCE(a.{q(k)}, b.{q(k)})'
        sort_terms.append(
            f"TRY_CAST(NULLIF(regexp_extract(CAST({k_expr} AS VARCHAR), '^([0-9]+)', 1), '') AS BIGINT) NULLS LAST"
        )
        sort_terms.append(k_expr)
    sort_terms.append("COALESCE(a._occ, b._occ)")
    order_sql = ", ".join(sort_terms)

    dedup_filter = "WHERE _occ = 1" if dedup else ""

    query = f"""
        WITH a_num AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY {part_expr} ORDER BY {order_a}) AS _occ
            FROM tbl_a
        ),
        b_num AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY {part_expr} ORDER BY {order_b}) AS _occ
            FROM tbl_b
        ),
        a_ready AS (SELECT * FROM a_num {dedup_filter}),
        b_ready AS (SELECT * FROM b_num {dedup_filter})
        SELECT
            {key_selects},
            COALESCE(a._occ, b._occ) AS _occ,
            {status_sql}
            {extra_str}
        FROM a_ready a
        FULL OUTER JOIN b_ready b ON {join_cond}
        ORDER BY {order_sql}
    """

    # The query only touches the two registered tables, so file and network access stay off.
    con = duckdb.connect(database=":memory:", config={"enable_external_access": "false"})
    try:
        con.register("tbl_a", a_df)
        con.register("tbl_b", b_df)
        merged_df = con.execute(query).df()
    finally:
        con.close()

    counts = merged_df["_diff_status"].value_counts().to_dict()
    summary = {
        "keys": keys,
        "primary_keys": primary_keys,
        "ignored_cols": sorted(ignore_set),
        "auto_note": auto_note,
        "dedup": bool(dedup),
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
