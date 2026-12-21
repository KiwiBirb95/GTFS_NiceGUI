import pandas as pd
import pytest

from gtfs_app.core.diff import compute_table_diff_duckdb


def test_statuses():
    a = pd.DataFrame({"stop_id": ["1", "2", "3"], "stop_name": ["x", "y", "z"]})
    b = pd.DataFrame({"stop_id": ["1", "2", "4"], "stop_name": ["x", "CHANGED", "w"]})
    merged, _, _, summary, err = compute_table_diff_duckdb(a, b, "stops.txt")
    assert err is None
    assert dict(zip(merged["stop_id"], merged["_diff_status"])) == {
        "1": "UNCHANGED", "2": "MODIFIED", "3": "REMOVED", "4": "ADDED",
    }
    assert (summary["added"], summary["removed"], summary["modified"], summary["unchanged"]) == (1, 1, 1, 1)


@pytest.mark.parametrize("col", ['we"ird', '"', 'x") AS _occ FROM tbl_a) SELECT 1; --', "a'b", "semi;colon"])
@pytest.mark.parametrize("position", ["value", "key", "only_in_a"])
def test_column_names_are_never_run_as_sql(col, position):
    a = pd.DataFrame({"zone_id": ["1"], col: ["old"]})
    b = pd.DataFrame({"zone_id": ["1"], col: ["new"]})
    if position == "only_in_a":
        b = b.drop(columns=[col])
    keys = [col] if position == "key" else ["zone_id"]
    merged, _, _, _, err = compute_table_diff_duckdb(a, b, "zones.txt", match_keys=keys)
    assert err is None
    assert (col if position == "key" else f"a_{col}") in merged.columns
    expected = {"value": ["MODIFIED"], "key": ["ADDED", "REMOVED"], "only_in_a": ["UNCHANGED"]}[position]
    assert sorted(merged["_diff_status"]) == expected
