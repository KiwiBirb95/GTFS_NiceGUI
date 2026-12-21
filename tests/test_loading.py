import pytest
from conftest import make_zip

from gtfs_app.core.feed_io import (FeedLoadError, create_gtfs_zip_bytes, load_gtfs_tables_from_bytes,
                                   reload_single_table_from_bytes)


def test_round_trip(small_feed_zip):
    tables, non_utf8 = load_gtfs_tables_from_bytes(small_feed_zip)
    assert non_utf8 == []
    assert len(tables) == 7
    again, _ = load_gtfs_tables_from_bytes(create_gtfs_zip_bytes(tables))
    assert all(again[name].equals(df) for name, df in tables.items())


def test_not_a_zip():
    with pytest.raises(FeedLoadError, match="valid ZIP"):
        load_gtfs_tables_from_bytes(b"not a zip")


def test_malformed_csv_names_the_file():
    with pytest.raises(FeedLoadError, match="stops.txt"):
        load_gtfs_tables_from_bytes(make_zip({"stops.txt": "a,b\n1,2\n1,2,3,4\n"}))


def test_non_utf8_table_loads_and_is_reported():
    raw = make_zip({"stops.txt": "stop_id,stop_name\n1,Café\n".encode("cp1252"), "agency.txt": "agency_id\n1\n"})
    tables, non_utf8 = load_gtfs_tables_from_bytes(raw)
    assert non_utf8 == ["stops.txt"]
    assert tables["stops.txt"]["stop_name"].tolist() == ["Café"]
    assert reload_single_table_from_bytes(raw, "stops.txt").equals(tables["stops.txt"])


def test_unzipped_size_limit():
    raw = make_zip({"stops.txt": "stop_id\n" + "0\n" * 2_000_000})
    assert len(raw) < 100_000
    with pytest.raises(FeedLoadError, match="unzipped limit"):
        load_gtfs_tables_from_bytes(raw, max_unzipped_bytes=1024 * 1024)
