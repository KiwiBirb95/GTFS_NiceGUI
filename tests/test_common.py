from datetime import date, timedelta

import pandas as pd
import pytest

from gtfs_app.core.common import hex_digits, natural_sort_key, parse_time_sec, route_label
from gtfs_app.core.editing import shift_gtfs_time
from gtfs_app.core.schedule import get_gtfs_service_date_range


@pytest.mark.parametrize(
    "raw, expected",
    [("08:05:09", 29109), ("8:05", 29100), ("25:00:00", 90000), ("", None), (None, None), ("abc", None), ("08:75:00", None)],
)
def test_parse_time_sec(raw, expected):
    assert parse_time_sec(raw) == expected


@pytest.mark.parametrize(
    "raw, delta, expected",
    [("23:58:00", 300, "24:03:00"), ("00:01:00", -300, "00:00:00"), ("", 300, ""), ("abc", 300, "abc")],
)
def test_shift_leaves_unreadable_times_alone(raw, delta, expected):
    assert shift_gtfs_time(raw, delta) == expected


@pytest.mark.parametrize("last_day_offset, status", [(0, "Active"), (-1, "Expired")])
def test_feed_is_active_through_its_last_day(last_day_offset, status):
    end = date.today() + timedelta(days=last_day_offset)
    start = end - timedelta(days=30)
    calendar = pd.DataFrame({"start_date": [f"{start:%Y%m%d}"], "end_date": [f"{end:%Y%m%d}"]})
    assert get_gtfs_service_date_range({"calendar.txt": calendar})[2] == status


def test_labels_colours_and_sorting():
    assert route_label("10", "Main St", "r1") == "10 — Main St"
    assert route_label("", "", "r1") == "r1"
    assert hex_digits(" #00ff00") == "00FF00"
    assert hex_digits("12345") is None
    assert sorted(["10", "2", "A"], key=natural_sort_key) == ["2", "10", "A"]
