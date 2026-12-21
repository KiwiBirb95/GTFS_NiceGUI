"""Small parsing and formatting helpers shared by the core modules."""
import re
from datetime import date, datetime
from typing import Any

import pandas as pd


def clean_series(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip()


def column_list(df: pd.DataFrame, col: str, default: str = "") -> list[str]:
    """Return a column as clean strings, or `default` for every row if the column is missing."""
    return clean_series(df[col]).tolist() if col in df.columns else [default] * len(df)


def natural_sort_key(text: Any) -> list[tuple[int, Any]]:
    """Sort key that puts route 2 before route 10."""
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(text or ""))
        if part
    ]


def route_label(short_name: str, long_name: str, fallback: str) -> str:
    if short_name and long_name and short_name != long_name:
        return f"{short_name} — {long_name}"
    return short_name or long_name or fallback


def hex_digits(raw: Any) -> str | None:
    """Return a route colour as 6 uppercase hex digits, or None if it is not a valid colour."""
    s = str(raw or "").strip().lstrip("#")
    return s.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", s) else None


def parse_hex_color(raw: Any, default_rgb: list[int]) -> list[int]:
    digits = hex_digits(raw)
    return [int(digits[i : i + 2], 16) for i in (0, 2, 4)] if digits else default_rgb


def parse_gtfs_date(val: Any) -> date | None:
    s = str(val or "").strip()
    if len(s) != 8 or not s.isdigit():
        return None
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


def parse_time_sec(val: Any) -> int | None:
    """Parse H:MM[:SS] into seconds after midnight (hours may pass 24), or None if it is not a time."""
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
