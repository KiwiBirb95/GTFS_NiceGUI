import json
import logging
import math
import re
import statistics
from datetime import date, datetime, timedelta
from typing import Any

import duckdb
import pandas as pd
from nicegui import ui

from state import AppState, FeedState

logger = logging.getLogger(__name__)

_MAX_CALENDAR_SPAN_DAYS = 730
_AUTO_EXPAND_MAX_TRIPS = 600
_DEFAULT_SELECTED_ROUTES = 5
_MAX_SELECTED_ROUTES = 20

_FALLBACK_ROUTE_PALETTE = [
    "#2563EB",
    "#7C3AED",
    "#059669",
    "#D97706",
    "#E11D48",
    "#0891B2",
    "#4F46E5",
    "#65A30D",
    "#EA580C",
    "#DB2777",
]

_DOW_COLS = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]


def _clean_series(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip()


def _natural_sort_key(text: str):
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(text or ""))
        if part
    ]


def _parse_gtfs_date_obj(val: Any) -> date | None:
    s = str(val or "").strip()
    if len(s) != 8 or not s.isdigit():
        return None
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


def _parse_gtfs_time_sec(val: Any) -> int | None:
    s = str(val or "").strip()
    if ":" not in s:
        return None
    parts = s.split(":")
    try:
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 and parts[1] != "" else 0
        sec = int(parts[2]) if len(parts) > 2 and parts[2] != "" else 0
    except ValueError:
        return None
    if h < 0 or m < 0 or m >= 60 or sec < 0 or sec >= 60:
        return None
    return h * 3600 + m * 60 + sec


def _format_gtfs_time(sec: int) -> str:
    sec = max(0, int(sec))
    h = sec // 3600
    m = (sec % 3600) // 60
    return f"{h:02d}:{m:02d}"


def _norm_hex_color(raw: Any, fallback_idx: int) -> str:
    s = str(raw or "").strip().lstrip("#")
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return f"#{s.upper()}"
    return _FALLBACK_ROUTE_PALETTE[fallback_idx % len(_FALLBACK_ROUTE_PALETTE)]


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        last_day = date(year, 12, 31)
    else:
        last_day = date(year, month + 1, 1) - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _get_us_holidays_for_years(years: list[int]) -> dict[str, dict[str, str]]:
    """Return US federal, observed, and major transit-impacting holidays keyed by YYYY-MM-DD."""
    if not years:
        return {}
    min_y = min(years)
    max_y = max(years)
    priority = {"transit": 1, "observed": 2, "federal": 3}
    holidays: dict[str, dict[str, str]] = {}

    def put(dt: date, name: str, kind: str):
        key = dt.strftime("%Y-%m-%d")
        cur = holidays.get(key)
        if cur is None or priority[kind] >= priority[cur["kind"]]:
            holidays[key] = {"name": name, "kind": kind}

    for y in range(min_y - 1, max_y + 2):
        thanksgiving = _nth_weekday(y, 11, 3, 4)  # 4th Thursday in Nov
        # Transit-affecting days (lower priority so observed federal wins if overlapping)
        put(thanksgiving + timedelta(days=1), "Day After Thanksgiving", "transit")
        put(date(y, 12, 24), "Christmas Eve", "transit")
        put(date(y, 12, 31), "New Year's Eve", "transit")

        # Floating Monday/Thursday federal holidays
        put(_nth_weekday(y, 1, 0, 3), "MLK Jr. Day", "federal")
        put(_nth_weekday(y, 2, 0, 3), "Presidents' Day", "federal")
        put(_last_weekday(y, 5, 0), "Memorial Day", "federal")
        put(_nth_weekday(y, 9, 0, 1), "Labor Day", "federal")
        put(_nth_weekday(y, 10, 0, 2), "Columbus / Indigenous Peoples' Day", "federal")
        put(thanksgiving, "Thanksgiving Day", "federal")

        # Fixed-date federal holidays + Sat/Sun observed days
        fixed = [
            (date(y, 1, 1), "New Year's Day"),
            (date(y, 6, 19), "Juneteenth"),
            (date(y, 7, 4), "Independence Day"),
            (date(y, 11, 11), "Veterans Day"),
            (date(y, 12, 25), "Christmas Day"),
        ]
        for dt, name in fixed:
            put(dt, name, "federal")
            if dt.weekday() == 5:  # Saturday -> observed Friday
                put(dt - timedelta(days=1), f"{name} (Observed)", "observed")
            elif dt.weekday() == 6:  # Sunday -> observed Monday
                put(dt + timedelta(days=1), f"{name} (Observed)", "observed")

    target_years = set(range(min_y, max_y + 1))
    return {k: v for k, v in holidays.items() if int(k[:4]) in target_years}


def _compute_frequency_trip_counts(tables: dict[str, pd.DataFrame]) -> dict[str, int]:
    """Return expanded daily trip multiplier per trip_id for frequency-based trips."""
    freq_df = tables.get("frequencies.txt")
    if freq_df is None or freq_df.empty:
        return {}
    if not {"trip_id", "start_time", "end_time", "headway_secs"}.issubset(freq_df.columns):
        return {}

    counts: dict[str, int] = {}
    tids = _clean_series(freq_df["trip_id"]).tolist()
    starts = _clean_series(freq_df["start_time"]).tolist()
    ends = _clean_series(freq_df["end_time"]).tolist()
    headways = _clean_series(freq_df["headway_secs"]).tolist()

    for tid, st_s, en_s, hw_s in zip(tids, starts, ends, headways):
        if not tid:
            continue
        st = _parse_gtfs_time_sec(st_s)
        en = _parse_gtfs_time_sec(en_s)
        try:
            hw = int(float(hw_s))
        except ValueError:
            hw = 0
        if st is None or en is None or hw <= 0 or en < st:
            continue
        n_inst = ((en - st) // hw) + 1
        counts[tid] = counts.get(tid, 0) + max(1, min(n_inst, 500))
    return counts


def build_schedule_calendar(tables: dict[str, pd.DataFrame] | None) -> dict[str, Any]:
    """Expand GTFS calendar.txt + calendar_dates.txt into daily trip/route counts and QA metrics."""
    empty_result: dict[str, Any] = {
        "has_schedule": False,
        "reason": "Missing trips.txt or calendar tables.",
        "start_date": None,
        "end_date": None,
        "years": [],
        "default_year": None,
        "default_month": None,
        "default_date": None,
        "summary": {},
        "typical_by_dow": [0, 0, 0, 0, 0, 0, 0],
        "holidays_in_span": [],
        "holidays_by_date": {},
        "qa_alerts": {
            "zero_days": [],
            "spike_days": [],
            "drop_days": [],
            "unhandled_holidays": [],
            "span_clamped": False,
        },
        "days": {},
        "_active_services_by_date": {},
        "_all_routes_meta": [],
    }
    if not tables or "trips.txt" not in tables or tables["trips.txt"].empty:
        return empty_result

    tr = tables["trips.txt"]
    if not {"service_id", "route_id"}.issubset(tr.columns):
        return empty_result

    freq_counts = _compute_frequency_trip_counts(tables)

    tr_sids = _clean_series(tr["service_id"]).tolist()
    tr_rids = _clean_series(tr["route_id"]).tolist()
    tr_tids = _clean_series(tr["trip_id"]).tolist() if "trip_id" in tr.columns else [""] * len(tr)

    svc_trips: dict[str, int] = {}
    svc_routes: dict[str, set[str]] = {}
    for sid, rid, tid in zip(tr_sids, tr_rids, tr_tids):
        if not sid:
            continue
        mult = freq_counts.get(tid, 1) if tid else 1
        svc_trips[sid] = svc_trips.get(sid, 0) + mult
        if rid:
            rset = svc_routes.get(sid)
            if rset is None:
                rset = set()
                svc_routes[sid] = rset
            rset.add(rid)

    cal_df = tables.get("calendar.txt")
    cal_dates_df = tables.get("calendar_dates.txt")
    has_cal_table = (
        cal_df is not None
        and not cal_df.empty
        and {"service_id", "start_date", "end_date"}.issubset(cal_df.columns)
    )
    has_cd_table = (
        cal_dates_df is not None
        and not cal_dates_df.empty
        and {"service_id", "date", "exception_type"}.issubset(cal_dates_df.columns)
    )
    if not has_cal_table and not has_cd_table:
        return empty_result

    cal_rules: list[tuple[date, date, tuple[bool, ...], str]] = []
    min_date: date | None = None
    max_date: date | None = None

    if has_cal_table and cal_df is not None:
        sids = _clean_series(cal_df["service_id"]).tolist()
        starts = _clean_series(cal_df["start_date"]).tolist()
        ends = _clean_series(cal_df["end_date"]).tolist()
        dow_lists = [
            _clean_series(cal_df[col]).tolist() if col in cal_df.columns else ["0"] * len(cal_df)
            for col in _DOW_COLS
        ]
        for idx, (sid, st_s, en_s) in enumerate(zip(sids, starts, ends)):
            if not sid:
                continue
            sd = _parse_gtfs_date_obj(st_s)
            ed = _parse_gtfs_date_obj(en_s)
            if sd is None or ed is None or sd > ed:
                continue
            dows = tuple(dow_lists[d_idx][idx] == "1" for d_idx in range(7))
            cal_rules.append((sd, ed, dows, sid))
            if min_date is None or sd < min_date:
                min_date = sd
            if max_date is None or ed > max_date:
                max_date = ed

    exc_add: dict[date, set[str]] = {}
    exc_rem: dict[date, set[str]] = {}
    if has_cd_table and cal_dates_df is not None:
        cd_sids = _clean_series(cal_dates_df["service_id"]).tolist()
        cd_dates = _clean_series(cal_dates_df["date"]).tolist()
        cd_types = _clean_series(cal_dates_df["exception_type"]).tolist()
        for sid, d_s, etype in zip(cd_sids, cd_dates, cd_types):
            if not sid:
                continue
            dt = _parse_gtfs_date_obj(d_s)
            if dt is None:
                continue
            if etype == "1":
                exc_add.setdefault(dt, set()).add(sid)
                if min_date is None or dt < min_date:
                    min_date = dt
                if max_date is None or dt > max_date:
                    max_date = dt
            elif etype == "2":
                exc_rem.setdefault(dt, set()).add(sid)
                if min_date is None or dt < min_date:
                    min_date = dt
                if max_date is None or dt > max_date:
                    max_date = dt

    if min_date is None or max_date is None:
        return empty_result

    span_clamped = False
    if (max_date - min_date).days >= _MAX_CALENDAR_SPAN_DAYS:
        max_date = min_date + timedelta(days=_MAX_CALENDAR_SPAN_DAYS - 1)
        span_clamped = True

    days_raw: dict[str, dict[str, Any]] = {}
    active_services_by_date: dict[str, set[str]] = {}
    dow_active_counts: list[list[int]] = [[] for _ in range(7)]
    empty_set: set[str] = set()
    holidays_by_date = _get_us_holidays_for_years(list(range(min_date.year, max_date.year + 1)))

    # Build full route catalog for "Paused today" detection in Day Timeline
    all_rids = sorted({rid for rset in svc_routes.values() for rid in rset}, key=_natural_sort_key)
    ro_meta_lookup: dict[str, dict[str, Any]] = {}
    ro_df = tables.get("routes.txt")
    if ro_df is not None and not ro_df.empty and "route_id" in ro_df.columns:
        r_ids = _clean_series(ro_df["route_id"]).tolist()
        r_sns = _clean_series(ro_df["route_short_name"]).tolist() if "route_short_name" in ro_df.columns else [""] * len(ro_df)
        r_lns = _clean_series(ro_df["route_long_name"]).tolist() if "route_long_name" in ro_df.columns else [""] * len(ro_df)
        r_cols = _clean_series(ro_df["route_color"]).tolist() if "route_color" in ro_df.columns else [""] * len(ro_df)
        for rid, sn, ln, col in zip(r_ids, r_sns, r_lns, r_cols):
            if rid and rid not in ro_meta_lookup:
                ro_meta_lookup[rid] = {"sn": sn, "ln": ln, "col": col}

    all_routes_meta: list[dict[str, str]] = []
    for idx, rid in enumerate(all_rids):
        meta = ro_meta_lookup.get(rid, {})
        sn = meta.get("sn", "")
        ln = meta.get("ln", "")
        if sn and ln and sn != ln:
            label = f"{sn} — {ln}"
        else:
            label = sn or ln or rid
        all_routes_meta.append(
            {
                "route_id": rid,
                "short_name": sn or rid,
                "long_name": ln,
                "label": label,
                "color": _norm_hex_color(meta.get("col", ""), idx),
            }
        )
    all_routes_meta.sort(key=lambda r: _natural_sort_key(r["short_name"] or r["label"]))

    cur = min_date
    while cur <= max_date:
        d_str = cur.strftime("%Y-%m-%d")
        dow = cur.weekday()
        base_services = {sid for sd, ed, dows, sid in cal_rules if sd <= cur <= ed and dows[dow]}
        adds = exc_add.get(cur, empty_set)
        rems = exc_rem.get(cur, empty_set)

        actually_added = adds - base_services
        actually_removed = rems & base_services
        active = (base_services - rems) | adds

        trips_cnt = sum(svc_trips.get(sid, 0) for sid in active)
        routes_set: set[str] = set()
        for sid in active:
            rset = svc_routes.get(sid)
            if rset:
                routes_set.update(rset)

        added_trips = sum(svc_trips.get(sid, 0) for sid in actually_added)
        removed_trips = sum(svc_trips.get(sid, 0) for sid in actually_removed)

        if has_cal_table:
            if actually_added and actually_removed:
                exc_kind = "mixed"
            elif actually_added:
                exc_kind = "added"
            elif actually_removed:
                exc_kind = "removed"
            else:
                exc_kind = ""
        else:
            exc_kind = ""

        if trips_cnt > 0:
            dow_active_counts[dow].append(trips_cnt)

        days_raw[d_str] = {
            "trips": int(trips_cnt),
            "routes": int(len(routes_set)),
            "services": int(len(active)),
            "exc": exc_kind,
            "added_trips": int(added_trips),
            "removed_trips": int(removed_trips),
            "added_sids": sorted(actually_added)[:8] if has_cal_table else [],
            "removed_sids": sorted(actually_removed)[:8] if has_cal_table else [],
            "holiday": holidays_by_date.get(d_str),
            "_dow": dow,
        }
        active_services_by_date[d_str] = active
        cur += timedelta(days=1)

    typical_by_dow = [
        int(round(statistics.median(vals))) if vals else 0
        for vals in dow_active_counts
    ]

    weekday_counts = [
        c for dow_idx in range(5) for c in dow_active_counts[dow_idx] if c > 0
    ]
    all_active_counts = [c for vals in dow_active_counts for c in vals if c > 0]
    if weekday_counts:
        normal_ref = float(statistics.median(weekday_counts))
    elif all_active_counts:
        normal_ref = float(statistics.median(all_active_counts))
    else:
        normal_ref = 1.0

    zero_days: list[str] = []
    spike_days: list[dict[str, Any]] = []
    drop_days: list[dict[str, Any]] = []
    unhandled_holidays: list[dict[str, Any]] = []
    holidays_in_span: list[dict[str, Any]] = []
    active_day_count = 0
    exception_day_count = 0
    first_active_str: str | None = None

    for d_str, info in days_raw.items():
        dow = info.pop("_dow")
        t_cnt = info["trips"]
        exc_kind = info["exc"]
        if exc_kind:
            exception_day_count += 1

        if t_cnt == 0:
            level = 0
            zero_days.append(d_str)
        else:
            active_day_count += 1
            if first_active_str is None:
                first_active_str = d_str
            ratio = t_cnt / normal_ref if normal_ref > 0 else 1.0
            if ratio < 0.35:
                level = 1
            elif ratio < 0.78:
                level = 2
            elif ratio <= 1.12:
                level = 3
            elif ratio <= 1.35:
                level = 4
            else:
                level = 5

        typ = typical_by_dow[dow]
        vs_pct = int(round(((t_cnt - typ) / typ) * 100)) if typ > 0 else 0
        info["level"] = level
        info["vs_pct"] = vs_pct
        info["typical"] = typ

        hol = info.get("holiday")
        if hol:
            holidays_in_span.append(
                {
                    "date": d_str,
                    "name": hol["name"],
                    "kind": hol["kind"],
                    "trips": t_cnt,
                    "exc": exc_kind,
                    "vs_pct": vs_pct,
                }
            )
            if (
                hol["kind"] in ("federal", "observed")
                and dow < 5
                and t_cnt > 0
                and exc_kind == ""
                and vs_pct > -10
            ):
                unhandled_holidays.append(
                    {
                        "date": d_str,
                        "name": hol["name"],
                        "trips": t_cnt,
                        "vs_pct": vs_pct,
                    }
                )

        if t_cnt > 0 and vs_pct >= 25:
            spike_days.append({"date": d_str, "trips": t_cnt, "vs_pct": vs_pct})
        elif t_cnt > 0 and vs_pct <= -25 and exc_kind == "":
            drop_days.append({"date": d_str, "trips": t_cnt, "vs_pct": vs_pct})

    start_str = min_date.strftime("%Y-%m-%d")
    end_str = max_date.strftime("%Y-%m-%d")
    years = sorted({int(d_str[:4]) for d_str in days_raw})

    today = datetime.now().date()
    if min_date <= today <= max_date:
        default_date_str = today.strftime("%Y-%m-%d")
    elif first_active_str is not None:
        default_date_str = first_active_str
    else:
        default_date_str = start_str

    return {
        "has_schedule": True,
        "start_date": start_str,
        "end_date": end_str,
        "years": years,
        "default_year": int(default_date_str[:4]),
        "default_month": int(default_date_str[5:7]),
        "default_date": default_date_str,
        "summary": {
            "total_days": len(days_raw),
            "active_days": active_day_count,
            "zero_days": len(zero_days),
            "exception_days": exception_day_count,
            "normal_weekday_trips": int(round(normal_ref)) if all_active_counts else 0,
            "total_routes_scheduled": len(all_routes_meta),
        },
        "typical_by_dow": typical_by_dow,
        "holidays_in_span": holidays_in_span,
        "holidays_by_date": holidays_by_date,
        "qa_alerts": {
            "zero_days": zero_days,
            "spike_days": spike_days,
            "drop_days": drop_days,
            "unhandled_holidays": unhandled_holidays,
            "span_clamped": span_clamped,
        },
        "days": days_raw,
        "_active_services_by_date": active_services_by_date,
        "_all_routes_meta": all_routes_meta,
    }


def _sec_sql_expr(col_name: str) -> str:
    return (
        f"CASE WHEN {col_name} IS NOT NULL AND TRIM(CAST({col_name} AS VARCHAR)) LIKE '%:%' THEN "
        f"TRY_CAST(split_part(TRIM(CAST({col_name} AS VARCHAR)), ':', 1) AS INTEGER) * 3600 + "
        f"COALESCE(TRY_CAST(split_part(TRIM(CAST({col_name} AS VARCHAR)), ':', 2) AS INTEGER), 0) * 60 + "
        f"COALESCE(TRY_CAST(split_part(TRIM(CAST({col_name} AS VARCHAR)), ':', 3) AS INTEGER), 0) "
        f"ELSE NULL END"
    )


def build_trip_spans_df(tables: dict[str, pd.DataFrame] | None) -> pd.DataFrame:
    """Aggregate per-trip start/end seconds and stop counts with route metadata via DuckDB."""
    cols_out = [
        "trip_id",
        "route_id",
        "service_id",
        "direction_id",
        "trip_headsign",
        "start_sec",
        "end_sec",
        "stop_count",
        "route_short_name",
        "route_long_name",
        "route_color",
        "route_type",
    ]
    if not tables:
        return pd.DataFrame(columns=cols_out)

    tr_df = tables.get("trips.txt")
    st_df = tables.get("stop_times.txt")
    if (
        tr_df is None
        or tr_df.empty
        or st_df is None
        or st_df.empty
        or not {"trip_id", "route_id", "service_id"}.issubset(tr_df.columns)
        or "trip_id" not in st_df.columns
    ):
        return pd.DataFrame(columns=cols_out)

    has_arr = "arrival_time" in st_df.columns
    has_dep = "departure_time" in st_df.columns
    if not has_arr and not has_dep:
        return pd.DataFrame(columns=cols_out)

    if has_arr and has_dep:
        arr_expr = _sec_sql_expr("arrival_time")
        dep_expr = _sec_sql_expr("departure_time")
        start_expr = f"COALESCE({arr_expr}, {dep_expr})"
        end_expr = f"COALESCE({dep_expr}, {arr_expr})"
    elif has_arr:
        arr_expr = _sec_sql_expr("arrival_time")
        start_expr = arr_expr
        end_expr = arr_expr
    else:
        dep_expr = _sec_sql_expr("departure_time")
        start_expr = dep_expr
        end_expr = dep_expr

    con = duckdb.connect()
    try:
        con.register("stop_times_tbl", st_df)
        con.register("trips_tbl", tr_df)
        spans_df = con.execute(
            f"""
            WITH raw_st AS (
                SELECT
                    TRIM(CAST(trip_id AS VARCHAR)) AS trip_id,
                    {start_expr} AS t_start,
                    {end_expr} AS t_end
                FROM stop_times_tbl
                WHERE trip_id IS NOT NULL AND TRIM(CAST(trip_id AS VARCHAR)) <> ''
            ),
            agg AS (
                SELECT
                    trip_id,
                    MIN(t_start) AS start_sec,
                    MAX(t_end) AS end_sec,
                    COUNT(*) AS stop_count
                FROM raw_st
                WHERE t_start IS NOT NULL AND t_end IS NOT NULL
                GROUP BY trip_id
            ),
            tr_clean AS (
                SELECT
                    TRIM(CAST(trip_id AS VARCHAR)) AS trip_id,
                    TRIM(CAST(route_id AS VARCHAR)) AS route_id,
                    TRIM(CAST(service_id AS VARCHAR)) AS service_id,
                    {"TRIM(CAST(direction_id AS VARCHAR))" if "direction_id" in tr_df.columns else "''"} AS direction_id,
                    {"TRIM(CAST(trip_headsign AS VARCHAR))" if "trip_headsign" in tr_df.columns else "''"} AS trip_headsign
                FROM trips_tbl
                WHERE trip_id IS NOT NULL AND TRIM(CAST(trip_id AS VARCHAR)) <> ''
            )
            SELECT
                tr.trip_id,
                tr.route_id,
                tr.service_id,
                tr.direction_id,
                tr.trip_headsign,
                CAST(agg.start_sec AS BIGINT) AS start_sec,
                CAST(GREATEST(agg.end_sec, agg.start_sec) AS BIGINT) AS end_sec,
                CAST(agg.stop_count AS INTEGER) AS stop_count
            FROM tr_clean tr
            INNER JOIN agg ON tr.trip_id = agg.trip_id
            WHERE tr.route_id <> '' AND tr.service_id <> ''
            """
        ).df()
    finally:
        con.close()

    if spans_df.empty:
        return pd.DataFrame(columns=cols_out)

    ro_df = tables.get("routes.txt")
    if ro_df is not None and not ro_df.empty and "route_id" in ro_df.columns:
        ro_clean = pd.DataFrame(
            {
                "route_id": _clean_series(ro_df["route_id"]),
                "route_short_name": _clean_series(ro_df["route_short_name"]) if "route_short_name" in ro_df.columns else "",
                "route_long_name": _clean_series(ro_df["route_long_name"]) if "route_long_name" in ro_df.columns else "",
                "route_color": _clean_series(ro_df["route_color"]) if "route_color" in ro_df.columns else "",
                "route_type": _clean_series(ro_df["route_type"]) if "route_type" in ro_df.columns else "",
            }
        )
        ro_clean = ro_clean[ro_clean["route_id"].ne("")].drop_duplicates(subset=["route_id"], keep="first")
        spans_df = spans_df.merge(ro_clean, on="route_id", how="left")
    else:
        spans_df["route_short_name"] = ""
        spans_df["route_long_name"] = ""
        spans_df["route_color"] = ""
        spans_df["route_type"] = ""

    for col in ("route_short_name", "route_long_name", "route_color", "route_type", "direction_id", "trip_headsign"):
        spans_df[col] = spans_df[col].fillna("").astype(str)

    return spans_df


def _ensure_calendar_cache(feed: FeedState) -> dict[str, Any]:
    if feed.schedule_calendar_cache is not None and feed.schedule_calendar_version == feed.schedule_version:
        return feed.schedule_calendar_cache
    cal = build_schedule_calendar(feed.tables)
    feed.schedule_calendar_cache = cal
    feed.schedule_calendar_version = feed.schedule_version
    return cal


def _ensure_trip_spans_cache(feed: FeedState) -> pd.DataFrame:
    if feed.schedule_trip_spans_cache is not None and feed.schedule_trip_spans_version == feed.schedule_version:
        return feed.schedule_trip_spans_cache
    df = build_trip_spans_df(feed.tables)
    feed.schedule_trip_spans_cache = df
    feed.schedule_trip_spans_version = feed.schedule_version
    return df


def get_schedule_calendar_json(feed: FeedState) -> bytes:
    """Return compact JSON bytes for the Year/Month calendar heatmap."""
    if not feed.tables:
        return json.dumps({"has_schedule": False, "reason": "No feed loaded."}).encode("utf-8")
    cal = _ensure_calendar_cache(feed)
    public_payload = {k: v for k, v in cal.items() if not k.startswith("_")}
    return json.dumps(public_payload, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _expand_frequency_rows_for_day(
    sub_df: pd.DataFrame, freq_df: pd.DataFrame | None
) -> pd.DataFrame:
    """Expand frequency-based trip templates into concrete start/end bars for timeline rendering."""
    if freq_df is None or freq_df.empty or sub_df.empty:
        return sub_df
    if not {"trip_id", "start_time", "end_time", "headway_secs"}.issubset(freq_df.columns):
        return sub_df

    freq_map: dict[str, list[tuple[int, int, int]]] = {}
    for tid, st_s, en_s, hw_s in zip(
        _clean_series(freq_df["trip_id"]).tolist(),
        _clean_series(freq_df["start_time"]).tolist(),
        _clean_series(freq_df["end_time"]).tolist(),
        _clean_series(freq_df["headway_secs"]).tolist(),
    ):
        if not tid:
            continue
        st = _parse_gtfs_time_sec(st_s)
        en = _parse_gtfs_time_sec(en_s)
        try:
            hw = int(float(hw_s))
        except ValueError:
            hw = 0
        if st is None or en is None or hw <= 0 or en < st:
            continue
        freq_map.setdefault(tid, []).append((st, en, hw))

    if not freq_map:
        return sub_df

    freq_tids = set(freq_map.keys())
    has_freq_mask = sub_df["trip_id"].isin(freq_tids)
    if not has_freq_mask.any():
        return sub_df

    normal_rows = sub_df.loc[~has_freq_mask]
    expanded_records: list[dict[str, Any]] = []
    for rec in sub_df.loc[has_freq_mask].to_dict(orient="records"):
        dur = max(60, int(rec["end_sec"]) - int(rec["start_sec"]))
        windows = freq_map.get(rec["trip_id"], [])
        count_for_trip = 0
        for wst, wen, hw in windows:
            t_cur = wst
            while t_cur <= wen and count_for_trip < 250:
                new_rec = dict(rec)
                new_rec["start_sec"] = t_cur
                new_rec["end_sec"] = t_cur + dur
                new_rec["trip_id"] = f"{rec['trip_id']}@{_format_gtfs_time(t_cur)}"
                expanded_records.append(new_rec)
                t_cur += hw
                count_for_trip += 1

    if not expanded_records:
        return normal_rows
    return pd.concat([normal_rows, pd.DataFrame(expanded_records)], ignore_index=True)


def _pack_gantt_lanes(trips: list[dict[str, Any]]) -> int:
    """Assign greedy non-overlapping lane indices and headway gaps; return total lane count."""
    trips.sort(key=lambda t: (t["start_sec"], t["end_sec"], t["trip_id"]))
    lane_ends: list[int] = []
    prev_start: int | None = None
    for tr in trips:
        st = tr["start_sec"]
        tr["prev_gap_min"] = int(round((st - prev_start) / 60.0)) if prev_start is not None else None
        prev_start = st
        en = max(st + 60, tr["end_sec"])
        placed = -1
        for idx, last_end in enumerate(lane_ends):
            if last_end + 60 <= st:
                lane_ends[idx] = en
                placed = idx
                break
        if placed < 0:
            placed = len(lane_ends)
            lane_ends.append(en)
        tr["lane"] = placed
    return max(1, len(lane_ends))


def get_schedule_day_json(feed: FeedState, date_str: str, routes_param: str = "") -> bytes:
    """Build daily route Gantt timeline JSON for a given YYYY-MM-DD date."""
    if not feed.tables:
        return json.dumps({"has_schedule": False, "date": date_str, "groups": []}).encode("utf-8")

    cal = _ensure_calendar_cache(feed)
    if not cal.get("has_schedule"):
        return json.dumps({"has_schedule": False, "date": date_str, "groups": []}).encode("utf-8")

    spans_df = _ensure_trip_spans_cache(feed)
    active_services = cal.get("_active_services_by_date", {}).get(date_str, set())
    day_info = cal.get("days", {}).get(date_str, {})
    day_holiday = day_info.get("holiday") or cal.get("holidays_by_date", {}).get(date_str)
    all_routes_meta = cal.get("_all_routes_meta", [])

    if spans_df.empty or not active_services:
        return json.dumps(
            {
                "has_schedule": True,
                "date": date_str,
                "day_info": day_info,
                "holiday": day_holiday,
                "active_services": sorted(active_services),
                "total_trips": 0,
                "total_routes": 0,
                "auto_expanded": True,
                "selected_routes": [],
                "min_sec": 0,
                "max_sec": 86400,
                "routes_summary": [],
                "paused_routes": all_routes_meta,
                "groups": [],
            },
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

    sub_df = spans_df[spans_df["service_id"].isin(active_services)]
    freq_df = feed.tables.get("frequencies.txt")
    if freq_df is not None and not freq_df.empty and not sub_df.empty:
        sub_df = _expand_frequency_rows_for_day(sub_df, freq_df)

    if sub_df.empty:
        return json.dumps(
            {
                "has_schedule": True,
                "date": date_str,
                "day_info": day_info,
                "holiday": day_holiday,
                "active_services": sorted(active_services),
                "total_trips": 0,
                "total_routes": 0,
                "auto_expanded": True,
                "selected_routes": [],
                "min_sec": 0,
                "max_sec": 86400,
                "routes_summary": [],
                "paused_routes": all_routes_meta,
                "groups": [],
            },
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

    # Build route summary across all active routes for the date
    grouped_routes = sub_df.groupby("route_id", sort=False)
    routes_summary: list[dict[str, Any]] = []
    for idx, (rid, grp) in enumerate(grouped_routes):
        first_row = grp.iloc[0]
        sn = str(first_row["route_short_name"] or "").strip()
        ln = str(first_row["route_long_name"] or "").strip()
        if sn and ln and sn != ln:
            label = f"{sn} — {ln}"
        else:
            label = sn or ln or str(rid)
        raw_color = str(first_row["route_color"] or "").strip()
        routes_summary.append(
            {
                "route_id": str(rid),
                "short_name": sn or str(rid),
                "long_name": ln,
                "label": label,
                "color": _norm_hex_color(raw_color, idx),
                "has_feed_color": bool(
                    raw_color.lstrip("#")
                    and len(raw_color.lstrip("#")) == 6
                    and all(c in "0123456789abcdefABCDEF" for c in raw_color.lstrip("#"))
                ),
                "route_type": str(first_row["route_type"] or ""),
                "trip_count": int(len(grp)),
                "first_sec": int(grp["start_sec"].min()),
                "last_sec": int(grp["end_sec"].max()),
            }
        )

    routes_summary.sort(key=lambda r: _natural_sort_key(r["short_name"] or r["label"]))
    # Assign deterministic fallback palette indices matching sorted order
    for s_idx, rs in enumerate(routes_summary):
        rs["fallback_color"] = _FALLBACK_ROUTE_PALETTE[s_idx % len(_FALLBACK_ROUTE_PALETTE)]
        if not rs["has_feed_color"]:
            rs["color"] = rs["fallback_color"]

    route_meta_map = {r["route_id"]: r for r in routes_summary}
    total_trips = int(len(sub_df))
    total_routes = len(routes_summary)

    requested_routes = [r.strip() for r in (routes_param or "").split(",") if r.strip()]
    if requested_routes:
        valid_req = [rid for rid in requested_routes if rid in route_meta_map]
        # Preserve unique order, cap at 20 routes
        seen_req: set[str] = set()
        selected_routes = []
        for rid in valid_req:
            if rid not in seen_req:
                seen_req.add(rid)
                selected_routes.append(rid)
                if len(selected_routes) >= _MAX_SELECTED_ROUTES:
                    break
        auto_expanded = total_trips <= _AUTO_EXPAND_MAX_TRIPS
    elif total_trips <= _AUTO_EXPAND_MAX_TRIPS:
        selected_routes = [r["route_id"] for r in routes_summary]
        auto_expanded = True
    else:
        selected_routes = [r["route_id"] for r in routes_summary[:_DEFAULT_SELECTED_ROUTES]]
        auto_expanded = False

    selected_set = set(selected_routes)
    sel_df = sub_df[sub_df["route_id"].isin(selected_set)]

    max_end_sec = int(sel_df["end_sec"].max()) if not sel_df.empty else 86400
    max_sec = max(86400, min(144000, int(math.ceil(max_end_sec / 3600.0) * 3600)))

    groups_out: list[dict[str, Any]] = []
    for rid in selected_routes:
        rmeta = route_meta_map[rid]
        rdf = sel_df[sel_df["route_id"] == rid]
        if rdf.empty:
            continue

        has_dir = bool(rdf["direction_id"].str.strip().ne("").any())
        dir_buckets: dict[str, list[dict[str, Any]]] = {}

        tids_l = rdf["trip_id"].tolist()
        sids_l = rdf["service_id"].tolist()
        dirs_l = rdf["direction_id"].tolist()
        hds_l = rdf["trip_headsign"].tolist()
        st_l = rdf["start_sec"].tolist()
        en_l = rdf["end_sec"].tolist()
        sc_l = rdf["stop_count"].tolist()

        for tid, sid, d_id, hd, st_sec, en_sec, stop_c in zip(
            tids_l, sids_l, dirs_l, hds_l, st_l, en_l, sc_l
        ):
            d_clean = str(d_id or "").strip()
            hd_clean = str(hd or "").strip()
            bkey = f"d:{d_clean}" if has_dir else f"h:{hd_clean or 'All Trips'}"
            dir_buckets.setdefault(bkey, []).append(
                {
                    "trip_id": str(tid),
                    "service_id": str(sid),
                    "direction_id": d_clean,
                    "headsign": hd_clean,
                    "start_sec": int(st_sec),
                    "end_sec": int(en_sec),
                    "start_str": _format_gtfs_time(int(st_sec)),
                    "end_str": _format_gtfs_time(int(en_sec)),
                    "dur_min": max(1, int(round((int(en_sec) - int(st_sec)) / 60.0))),
                    "stop_count": int(stop_c),
                }
            )

        subgroups: list[dict[str, Any]] = []
        for bkey in sorted(dir_buckets.keys(), key=_natural_sort_key):
            trips_list = dir_buckets[bkey]
            lanes = _pack_gantt_lanes(trips_list)
            # Pick most common headsign as readable subgroup label
            hd_counts: dict[str, int] = {}
            for tr in trips_list:
                h = tr["headsign"]
                if h:
                    hd_counts[h] = hd_counts.get(h, 0) + 1
            if hd_counts:
                dir_label = max(hd_counts.items(), key=lambda kv: kv[1])[0]
            elif bkey.startswith("d:"):
                d_val = bkey[2:]
                dir_label = f"Direction {d_val}" if d_val else "All Trips"
            else:
                dir_label = "All Trips"

            subgroups.append(
                {
                    "key": bkey,
                    "label": dir_label,
                    "trip_count": len(trips_list),
                    "lanes": lanes,
                    "trips": trips_list,
                }
            )

        groups_out.append(
            {
                "route_id": rid,
                "short_name": rmeta["short_name"],
                "long_name": rmeta["long_name"],
                "label": rmeta["label"],
                "color": rmeta["color"],
                "fallback_color": rmeta["fallback_color"],
                "route_type": rmeta["route_type"],
                "trip_count": int(len(rdf)),
                "first_str": _format_gtfs_time(rmeta["first_sec"]),
                "last_str": _format_gtfs_time(rmeta["last_sec"]),
                "subgroups": subgroups,
            }
        )

    active_rid_set = set(route_meta_map.keys())
    paused_routes = [r for r in all_routes_meta if r["route_id"] not in active_rid_set]

    payload = {
        "has_schedule": True,
        "date": date_str,
        "day_info": day_info,
        "holiday": day_holiday,
        "active_services": sorted(active_services),
        "total_trips": total_trips,
        "total_routes": total_routes,
        "auto_expanded": auto_expanded,
        "selected_routes": selected_routes,
        "min_sec": 0,
        "max_sec": max_sec,
        "routes_summary": routes_summary,
        "paused_routes": paused_routes,
        "groups": groups_out,
    }
    return json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")


class SchedulePanel:
    """Dedicated Schedule tab showing Year Heatmap, Month Calendar, and Daily Route Timeline."""

    def __init__(self, state: AppState, on_open_feeds=None):
        self.state = state
        self.on_open_feeds = on_open_feeds
        self.active_prefix: str = "feed_a"
        self._last_rendered_key: tuple | None = None

        self.root = ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered")
        with self.root:
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("calendar_month", color="primary").classes("text-xl")
                    ui.label("Service Calendar & Route Timeline").classes("text-base font-semibold")

                self._feed_switch_row = ui.row().classes("items-center gap-2")
                with self._feed_switch_row:
                    self._feed_toggle = ui.toggle(
                        {"feed_a": "Feed A", "feed_b": "Feed B"},
                        value=self.active_prefix,
                        on_change=lambda e: self._on_feed_toggle(e.value),
                    ).props("dense no-caps unelevated toggle-color=primary")
                    self._single_feed_pill = ui.label("").classes(
                        "app-pill text-xs bg-blue-500/10 text-blue-700 dark:text-blue-300 border border-blue-500/20"
                    )

            self._empty_card = ui.column().classes("w-full items-center text-center py-10 gap-3")
            with self._empty_card:
                ui.icon("calendar_month", color="primary").classes("text-4xl opacity-80")
                ui.label("Service Calendar & Route Timeline").classes("text-lg font-semibold")
                ui.label(
                    "Upload a GTFS ZIP archive in Feed A or Feed B to inspect the year-round service calendar, calendar_dates exceptions, and daily route trip timelines."
                ).classes("text-sm text-slate-500 dark:text-slate-400 max-w-xl")
                if self.on_open_feeds is not None:
                    ui.button(
                        "Open Feeds Bar",
                        icon="folder_zip",
                        color="primary",
                        on_click=self.on_open_feeds,
                    ).props("unelevated no-caps dense")

            self._shell_container = ui.column().classes("w-full")
            with self._shell_container:
                ui.html(
                    '<div id="gtfs-schedule-root" class="sched-root"></div>',
                    sanitize=False,
                ).classes("w-full")

        self.update_visibility()

    def _run_js(self, code: str):
        client = self.root.client
        if not client.is_deleted:
            client.run_javascript(code)

    def _resolve_active_prefix(self) -> str | None:
        has_a = bool(self.state.feed_a.tables)
        has_b = bool(self.state.feed_b.tables)
        if not has_a and not has_b:
            return None
        if self.active_prefix == "feed_a" and has_a:
            return "feed_a"
        if self.active_prefix == "feed_b" and has_b:
            return "feed_b"
        return "feed_a" if has_a else "feed_b"

    def update_visibility(self):
        has_a = bool(self.state.feed_a.tables)
        has_b = bool(self.state.feed_b.tables)
        has_any = has_a or has_b
        self._empty_card.visible = not has_any
        self._shell_container.visible = has_any
        self._feed_switch_row.visible = has_any
        if not has_any:
            return

        resolved = self._resolve_active_prefix() or "feed_a"
        self.active_prefix = resolved
        both = has_a and has_b
        self._feed_toggle.visible = both
        if both and self._feed_toggle.value != resolved:
            self._feed_toggle.value = resolved
        self._single_feed_pill.visible = not both
        if not both:
            feed = self.state.get_feed(resolved)
            self._single_feed_pill.text = f"{feed.label}: {feed.filename or 'Loaded'}"

    def _on_feed_toggle(self, val: str | None):
        if not val or val == self.active_prefix:
            return
        self.active_prefix = val
        self._last_rendered_key = None
        self.ensure_fresh()

    def invalidate_cache(self, prefix: str | None = None):
        if prefix is None or prefix == self.active_prefix:
            self._last_rendered_key = None
        self.update_visibility()

    def ensure_fresh(self):
        self.update_visibility()
        resolved = self._resolve_active_prefix()
        if resolved is None:
            return
        feed = self.state.get_feed(resolved)
        key = (resolved, feed.schedule_version)
        if self._last_rendered_key == key:
            return
        self._last_rendered_key = key
        self._run_js(
            f"window.loadGtfsSchedule && window.loadGtfsSchedule("
            f"{json.dumps(self.state.session_id)}, "
            f"{json.dumps(resolved)}, "
            f"{int(feed.schedule_version)});"
        )
