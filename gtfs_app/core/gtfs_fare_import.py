import csv
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from gtfs_app.core.ctl_parser import ZoneFareRow

MAX_STOPS_ZONES = 99
ZONE_MAPPING_FIELDNAMES = ["stops_zone", "gtfs_stop_id", "gtfs_zone_id", "stop_name"]


@dataclass
class GtfsZoneImportResult:
    suffix: str
    zone_fares: list[ZoneFareRow]
    zone_count: int
    zone_names: dict[int, str]
    zone_to_num: dict[str, int]
    missing_pairs: list[tuple[int, int]]
    mapping_rows: list[dict[str, str]]


def _cell_str(row: Mapping[str, Any], key: str) -> str:
    val = row.get(key)
    if val is None:
        return ""
    return str(val).strip()


def _require_columns(fieldnames: Sequence[str], required: set[str], table_name: str) -> None:
    missing = sorted(required - set(fieldnames))
    if missing:
        raise ValueError(f"{table_name} is missing required column(s): {', '.join(missing)}.")


def import_gtfs_zone_fares_from_rows(
    stops_rows: Sequence[Mapping[str, Any]],
    stops_fieldnames: Sequence[str],
    fare_rules_rows: Sequence[Mapping[str, Any]],
    fare_rules_fieldnames: Sequence[str],
    fare_attributes_rows: Sequence[Mapping[str, Any]],
    fare_attributes_fieldnames: Sequence[str],
    suffix: str = "&L",
) -> GtfsZoneImportResult:
    """Build sequential 1..N STOPS ZoneFare rows and mapping data from GTFS table rows."""
    stops_cols = list(stops_fieldnames)
    _require_columns(stops_cols, {"stop_id", "zone_id"}, "stops.txt")
    _require_columns(fare_rules_fieldnames, {"fare_id", "origin_id", "destination_id"}, "fare_rules.txt")
    _require_columns(fare_attributes_fieldnames, {"fare_id", "price"}, "fare_attributes.txt")

    # 1. Deduplicate non-empty zone_id values in stops.txt order and number 1..N
    zone_to_num: dict[str, int] = {}
    zone_name_lists: dict[int, list[str]] = {}
    zone_name_sets: dict[int, set[str]] = {}
    zone_fallback_label: dict[int, str] = {}

    for row in stops_rows:
        zid = _cell_str(row, "zone_id")
        if not zid:
            continue
        if zid not in zone_to_num:
            znum = len(zone_to_num) + 1
            zone_to_num[zid] = znum
            zone_name_lists[znum] = []
            zone_name_sets[znum] = set()
            zone_fallback_label[znum] = zid
        znum = zone_to_num[zid]
        sname = _cell_str(row, "stop_name")
        if sname and sname not in zone_name_sets[znum]:
            zone_name_sets[znum].add(sname)
            zone_name_lists[znum].append(sname)

    zone_count = len(zone_to_num)
    if zone_count == 0:
        raise ValueError("No non-empty zone_id values found in stops.txt.")
    if zone_count > MAX_STOPS_ZONES:
        raise ValueError(
            f"Found {zone_count} unique zones in stops.txt, but STOPS ZoneFare only supports 1-{MAX_STOPS_ZONES}."
        )

    zone_names: dict[int, str] = {
        znum: (" / ".join(zone_name_lists[znum]) if zone_name_lists[znum] else zone_fallback_label[znum])
        for znum in range(1, zone_count + 1)
    }

    # 2. Build zone mapping rows
    mapping_rows: list[dict[str, str]] = []
    for row in stops_rows:
        orig_zid = _cell_str(row, "zone_id")
        if orig_zid:
            mapping_rows.append(
                {
                    "stops_zone": str(zone_to_num[orig_zid]),
                    "gtfs_stop_id": _cell_str(row, "stop_id"),
                    "gtfs_zone_id": orig_zid,
                    "stop_name": _cell_str(row, "stop_name"),
                }
            )

    # 3. Map fare_id -> price
    fare_prices: dict[str, float] = {}
    for row in fare_attributes_rows:
        fid = _cell_str(row, "fare_id")
        price_s = _cell_str(row, "price")
        if not fid or not price_s:
            continue
        try:
            fare_prices[fid] = float(price_s)
        except ValueError as exc:
            raise ValueError(f"Invalid price '{price_s}' for fare_id '{fid}' in fare_attributes.txt.") from exc

    # 4. Map (from_zone, to_zone) -> price using fare_rules.txt
    od_prices: dict[tuple[int, int], float] = {}
    for row in fare_rules_rows:
        fid = _cell_str(row, "fare_id")
        orig = _cell_str(row, "origin_id")
        dest = _cell_str(row, "destination_id")
        if not fid or not orig or not dest:
            continue
        if fid not in fare_prices or orig not in zone_to_num or dest not in zone_to_num:
            continue
        od_prices[(zone_to_num[orig], zone_to_num[dest])] = fare_prices[fid]

    # 5. Emit ZoneFare rows ordered by to_zone then from_zone; 0.00 diagonal; omit missing off-diagonals
    zone_fares: list[ZoneFareRow] = []
    missing_pairs: list[tuple[int, int]] = []
    for to_z in range(1, zone_count + 1):
        for from_z in range(1, zone_count + 1):
            if from_z == to_z:
                zone_fares.append(
                    ZoneFareRow(enabled=True, suffix=suffix, from_zone=from_z, to_zone=to_z, fare=0.0)
                )
            elif (from_z, to_z) in od_prices:
                zone_fares.append(
                    ZoneFareRow(
                        enabled=True,
                        suffix=suffix,
                        from_zone=from_z,
                        to_zone=to_z,
                        fare=od_prices[(from_z, to_z)],
                    )
                )
            else:
                missing_pairs.append((from_z, to_z))

    return GtfsZoneImportResult(
        suffix=suffix,
        zone_fares=zone_fares,
        zone_count=zone_count,
        zone_names=zone_names,
        zone_to_num=zone_to_num,
        missing_pairs=missing_pairs,
        mapping_rows=mapping_rows,
    )


def _read_csv_file(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    if not path.is_file():
        raise ValueError(f"Required GTFS file not found: {path.name}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    return rows, fieldnames


def import_gtfs_zone_fares(folder: str | Path, suffix: str = "&L") -> GtfsZoneImportResult:
    """Import GTFS zone fares from a folder containing stops.txt, fare_rules.txt, and fare_attributes.txt."""
    base = Path(folder)
    if not base.is_dir():
        raise ValueError(f"GTFS folder not found: {base}")
    stops_rows, stops_cols = _read_csv_file(base / "stops.txt")
    rules_rows, rules_cols = _read_csv_file(base / "fare_rules.txt")
    attrs_rows, attrs_cols = _read_csv_file(base / "fare_attributes.txt")
    return import_gtfs_zone_fares_from_rows(
        stops_rows,
        stops_cols,
        rules_rows,
        rules_cols,
        attrs_rows,
        attrs_cols,
        suffix=suffix,
    )


def import_gtfs_zone_fares_from_tables(
    tables: Mapping[str, Any],
    suffix: str = "&L",
) -> GtfsZoneImportResult:
    """Import GTFS zone fares from loaded FeedState.tables without requiring a pandas import."""
    for req in ("stops.txt", "fare_rules.txt", "fare_attributes.txt"):
        if req not in tables:
            raise ValueError(f"Loaded GTFS feed is missing '{req}'.")

    stops_df = tables["stops.txt"]
    rules_df = tables["fare_rules.txt"]
    attrs_df = tables["fare_attributes.txt"]
    return import_gtfs_zone_fares_from_rows(
        stops_df.to_dict(orient="records"),
        list(stops_df.columns),
        rules_df.to_dict(orient="records"),
        list(rules_df.columns),
        attrs_df.to_dict(orient="records"),
        list(attrs_df.columns),
        suffix=suffix,
    )


def build_zone_mapping_csv(result: GtfsZoneImportResult) -> str:
    """Export stops_zone,gtfs_stop_id,gtfs_zone_id,stop_name mapping CSV."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=ZONE_MAPPING_FIELDNAMES, lineterminator="\n")
    writer.writeheader()
    writer.writerows(result.mapping_rows)
    return buf.getvalue()
