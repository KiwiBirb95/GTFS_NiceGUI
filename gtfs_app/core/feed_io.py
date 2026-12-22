import io
import zipfile
import zlib
from datetime import date

import pandas as pd

from gtfs_app.core.common import parse_gtfs_date
from gtfs_app.guardrails import MAX_UNZIPPED_BYTES, MAX_UNZIPPED_MB

PRIORITY_ORDER = [
    "agency.txt",
    "routes.txt",
    "trips.txt",
    "stop_times.txt",
    "stops.txt",
    "calendar.txt",
    "calendar_dates.txt",
    "shapes.txt",
    "frequencies.txt",
    "transfers.txt",
    "feed_info.txt",
]

_ZIP_READ_CHUNK_BYTES = 65536


class GTFSLoadError(Exception):
    """Raised when an uploaded GTFS archive cannot be safely parsed."""


def sort_gtfs_filenames(filenames) -> list[str]:
    return sorted(
        filenames,
        key=lambda x: (PRIORITY_ORDER.index(x) if x in PRIORITY_ORDER else 999, x),
    )


def _format_mb_limit(max_bytes: int) -> str:
    if max_bytes == MAX_UNZIPPED_BYTES:
        return str(MAX_UNZIPPED_MB)
    mb = max_bytes / (1024 * 1024)
    return f"{mb:.0f}" if mb >= 1 else f"{mb:.2f}"


def _read_zip_member_bounded(
    z: zipfile.ZipFile,
    file_info: zipfile.ZipInfo,
    clean_name: str,
    remaining_bytes: int,
    max_mb_label: str,
) -> bytes:
    if file_info.flag_bits & 0x1:
        raise GTFSLoadError("Password-protected or encrypted ZIP archives are not supported.")
    chunks: list[bytes] = []
    read_total = 0
    try:
        with z.open(file_info) as f:
            while True:
                chunk = f.read(_ZIP_READ_CHUNK_BYTES)
                if not chunk:
                    break
                read_total += len(chunk)
                if read_total > remaining_bytes:
                    raise GTFSLoadError(
                        f"Unzipped GTFS .txt files exceed the {max_mb_label} MB limit."
                    )
                chunks.append(chunk)
    except GTFSLoadError:
        raise
    except RuntimeError as exc:
        msg = str(exc).lower()
        if "encrypt" in msg or "password" in msg:
            raise GTFSLoadError(
                "Password-protected or encrypted ZIP archives are not supported."
            ) from exc
        raise GTFSLoadError(
            f"Could not extract '{clean_name}' (unsupported compression or damaged archive)."
        ) from exc
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, OSError) as exc:
        raise GTFSLoadError(
            f"Could not extract '{clean_name}': the ZIP archive appears damaged or incomplete."
        ) from exc
    return b"".join(chunks)


def _decode_csv_bytes(raw_bytes: bytes, clean_name: str) -> tuple[pd.DataFrame | None, bool]:
    used_cp1252 = False
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("cp1252", errors="replace")
        used_cp1252 = True
    try:
        df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    except pd.errors.EmptyDataError:
        return None, used_cp1252
    except (pd.errors.ParserError, ValueError) as exc:
        raise GTFSLoadError(
            f"Could not parse '{clean_name}' as a valid CSV table."
        ) from exc
    return df, used_cp1252


def _iter_gtfs_txt_entries(z: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str]]:
    entries: list[tuple[zipfile.ZipInfo, str]] = []
    for file_info in z.infolist():
        if file_info.is_dir():
            continue
        if file_info.filename.startswith("__MACOSX"):
            continue
        if not file_info.filename.endswith(".txt"):
            continue
        clean_name = file_info.filename.replace("\\", "/").split("/")[-1]
        if not clean_name:
            continue
        entries.append((file_info, clean_name))
    return entries


def load_gtfs_feed_from_bytes(
    zip_bytes: bytes,
    *,
    max_unzipped_bytes: int = MAX_UNZIPPED_BYTES,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    if not zip_bytes:
        raise GTFSLoadError("The uploaded file is empty.")
    max_mb_label = _format_mb_limit(max_unzipped_bytes)
    tables: dict[str, pd.DataFrame] = {}
    cp1252_files: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
            txt_entries = _iter_gtfs_txt_entries(z)
            for file_info, _ in txt_entries:
                if file_info.flag_bits & 0x1:
                    raise GTFSLoadError(
                        "Password-protected or encrypted ZIP archives are not supported."
                    )

            declared_total = sum(max(0, int(fi.file_size)) for fi, _ in txt_entries)
            if declared_total > max_unzipped_bytes:
                raise GTFSLoadError(
                    f"Unzipped GTFS .txt files exceed the {max_mb_label} MB limit."
                )

            remaining = max_unzipped_bytes
            for file_info, clean_name in txt_entries:
                if file_info.file_size == 0:
                    continue
                raw_bytes = _read_zip_member_bounded(
                    z, file_info, clean_name, remaining, max_mb_label
                )
                remaining -= len(raw_bytes)
                if not raw_bytes:
                    continue
                df, used_cp1252 = _decode_csv_bytes(raw_bytes, clean_name)
                if used_cp1252 and clean_name not in cp1252_files:
                    cp1252_files.append(clean_name)
                if df is not None:
                    tables[clean_name] = df
    except GTFSLoadError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, OSError) as exc:
        raise GTFSLoadError(
            "The uploaded file is not a valid ZIP archive or appears damaged."
        ) from exc
    return tables, sorted(cp1252_files)


def load_gtfs_tables_from_bytes(
    zip_bytes: bytes,
    *,
    max_unzipped_bytes: int = MAX_UNZIPPED_BYTES,
) -> dict[str, pd.DataFrame]:
    tables, _ = load_gtfs_feed_from_bytes(zip_bytes, max_unzipped_bytes=max_unzipped_bytes)
    return tables


def reload_single_table_from_bytes(
    zip_bytes: bytes,
    filename: str,
    *,
    max_unzipped_bytes: int = MAX_UNZIPPED_BYTES,
) -> pd.DataFrame:
    if not zip_bytes:
        return pd.DataFrame()
    max_mb_label = _format_mb_limit(max_unzipped_bytes)
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
            for file_info in z.infolist():
                if file_info.is_dir() or file_info.filename.startswith("__MACOSX"):
                    continue
                clean_name = file_info.filename.replace("\\", "/").split("/")[-1]
                if clean_name == filename:
                    if file_info.file_size == 0:
                        return pd.DataFrame()
                    if file_info.file_size > max_unzipped_bytes:
                        raise GTFSLoadError(
                            f"Unzipped GTFS .txt files exceed the {max_mb_label} MB limit."
                        )
                    raw_bytes = _read_zip_member_bounded(
                        z, file_info, clean_name, max_unzipped_bytes, max_mb_label
                    )
                    if not raw_bytes:
                        return pd.DataFrame()
                    df, _ = _decode_csv_bytes(raw_bytes, clean_name)
                    return df if df is not None else pd.DataFrame()
    except GTFSLoadError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, OSError) as exc:
        raise GTFSLoadError(
            f"Could not reload '{filename}': the original ZIP archive appears damaged."
        ) from exc
    return pd.DataFrame()


def create_gtfs_zip_bytes(tables_dict: dict[str, pd.DataFrame]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for filename, df in tables_dict.items():
            z.writestr(filename, df.to_csv(index=False, encoding="utf-8"))
    return buffer.getvalue()


def get_gtfs_service_date_range(tables: dict[str, pd.DataFrame]):
    if not tables:
        return None

    all_dates: list[date] = []

    if "calendar.txt" in tables and not tables["calendar.txt"].empty:
        cal = tables["calendar.txt"]
        for col in ["start_date", "end_date"]:
            if col in cal.columns:
                for val in pd.unique(cal[col].dropna()):
                    dt = parse_gtfs_date(val)
                    if dt:
                        all_dates.append(dt)

    if "calendar_dates.txt" in tables and not tables["calendar_dates.txt"].empty:
        cdates = tables["calendar_dates.txt"]
        if "date" in cdates.columns:
            valid_rows = cdates
            if "exception_type" in cdates.columns:
                added = cdates[cdates["exception_type"] != "2"]
                if not added.empty:
                    valid_rows = added
            for val in pd.unique(valid_rows["date"].dropna()):
                dt = parse_gtfs_date(val)
                if dt:
                    all_dates.append(dt)

    if not all_dates and "feed_info.txt" in tables and not tables["feed_info.txt"].empty:
        finfo = tables["feed_info.txt"]
        for col in ["feed_start_date", "feed_end_date"]:
            if col in finfo.columns:
                for val in pd.unique(finfo[col].dropna()):
                    dt = parse_gtfs_date(val)
                    if dt:
                        all_dates.append(dt)

    if not all_dates:
        return None

    min_d = min(all_dates)
    max_d = max(all_dates)
    today = date.today()

    if min_d <= today <= max_d:
        status = "Active"
    elif today < min_d:
        status = "Upcoming"
    else:
        status = "Expired"

    fmt_start = f"{min_d.strftime('%B')} {min_d.day}, {min_d.year}"
    fmt_end = f"{max_d.strftime('%B')} {max_d.day}, {max_d.year}"
    return fmt_start, fmt_end, status
