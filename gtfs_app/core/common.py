import contextlib
import re
from datetime import date, datetime
from typing import Any

import pandas as pd

FALLBACK_ROUTE_PALETTE = [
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

_GTFS_TIME_STRICT_RE = re.compile(r"^(\d+):([0-5]\d):([0-5]\d)$")
_HEX_CHARS = set("0123456789abcdefABCDEF")


def clean_series(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip()


def clean_str(val: Any) -> str:
    if val is None or pd.isna(val):
        return ""
    return str(val).strip()


def natural_sort_key(text: Any) -> list[tuple[int, int | str]]:
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(text or ""))
        if part
    ]


def format_route_label(short_name: str, long_name: str, route_id: str) -> str:
    sn = clean_str(short_name)
    ln = clean_str(long_name)
    rid = clean_str(route_id)
    if sn and ln and sn != ln:
        return f"{sn} — {ln}"
    return sn or ln or rid


def is_valid_hex_color(raw: Any) -> bool:
    s = str(raw or "").strip().lstrip("#")
    return len(s) == 6 and all(c in _HEX_CHARS for c in s)


def parse_hex_rgb(hex_str: Any, default_rgb: list[int]) -> list[int]:
    if not isinstance(hex_str, str):
        return default_rgb
    s = hex_str.strip().lstrip("#")
    if len(s) == 6 and all(c in _HEX_CHARS for c in s):
        return [int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)]
    return default_rgb


def normalize_hex_color(raw: Any, fallback_idx: int) -> str:
    s = str(raw or "").strip().lstrip("#")
    if len(s) == 6 and all(c in _HEX_CHARS for c in s):
        return f"#{s.upper()}"
    return FALLBACK_ROUTE_PALETTE[fallback_idx % len(FALLBACK_ROUTE_PALETTE)]


def parse_gtfs_date(d_str: Any) -> date | None:
    with contextlib.suppress(ValueError):
        s = str(d_str or "").strip()
        if len(s) == 8 and s.isdigit():
            return datetime.strptime(s, "%Y%m%d").date()
    return None


def gtfs_time_to_seconds(time_str: Any, *, strict: bool = True) -> int | None:
    if time_str is None or pd.isna(time_str):
        return None
    s = str(time_str).strip()
    if not s:
        return None
    if strict:
        match = _GTFS_TIME_STRICT_RE.match(s)
        if not match:
            return None
        h, m, sec = int(match.group(1)), int(match.group(2)), int(match.group(3))
        return h * 3600 + m * 60 + sec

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


def seconds_to_gtfs_time(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_gtfs_time_hm(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    return f"{h:02d}:{m:02d}"
