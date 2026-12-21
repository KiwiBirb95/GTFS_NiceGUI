import json

import pandas as pd
import pytest

from gtfs_app.core import schedule as sc
from gtfs_app.core.feed_io import load_gtfs_tables_from_bytes
from gtfs_app.state import FeedState


def freq(*windows):
    return pd.DataFrame(
        [("t1", *w) for w in windows], columns=["trip_id", "start_time", "end_time", "headway_secs"]
    )


@pytest.mark.parametrize(
    "windows, expected",
    [
        ([("06:00:00", "07:00:00", "600")], 6),
        ([("06:00:00", "07:00:00", "600"), ("07:00:00", "08:00:00", "600")], 12),
        ([("06:00:00", "06:25:00", "600")], 3),
        ([("05:00:00", "25:00:00", "180")], 400),
        ([("06:00:00", "06:00:00", "600")], 0),
        ([("06:00:00", "07:00:00", "0")], 0),
        ([("06:00:00", "07:00:00", "bad")], 0),
        ([("00:00:00", "30:00:00", "1")], sc._MAX_FREQ_DEPARTURES_PER_TRIP),
    ],
)
def test_calendar_and_timeline_agree_on_trip_count(small_feed_zip, windows, expected):
    tables, _ = load_gtfs_tables_from_bytes(small_feed_zip)
    tables["frequencies.txt"] = freq(*windows)
    feed = FeedState(prefix="feed_a", label="Feed A", tables=tables)
    calendar = json.loads(sc.get_schedule_calendar_json(feed))
    day = json.loads(sc.get_schedule_day_json(feed, "2026-01-05"))
    # Without a usable window the trip is shown once, as scheduled in stop_times.
    assert calendar["days"]["2026-01-05"]["trips"] == day["total_trips"] == (expected or 1)


def test_weekend_has_no_service(small_feed_zip):
    tables, _ = load_gtfs_tables_from_bytes(small_feed_zip)
    cal = sc.build_schedule_calendar(tables)
    assert cal["days"]["2026-01-10"]["trips"] == 0
