"""Retiming helpers for the editors (times past 24:00:00 are valid in GTFS)."""
import pandas as pd

from gtfs_app.core.common import parse_time_sec


def seconds_to_gtfs_time(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def shift_gtfs_time(time_str: str, delta_sec: int) -> str:
    """Shift a time, leaving blank or unreadable values as they are."""
    sec = parse_time_sec(time_str)
    return time_str if sec is None else seconds_to_gtfs_time(sec + delta_sec)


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
