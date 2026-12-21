"""Read and write GTFS ZIP archives."""
import io
import zipfile
import zlib

import pandas as pd

from gtfs_app.guardrails import MAX_UNZIPPED_BYTES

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


class FeedLoadError(ValueError):
    """A GTFS ZIP that cannot be loaded; the message is safe to show to the user."""


def sort_gtfs_filenames(filenames) -> list[str]:
    return sorted(
        filenames,
        key=lambda x: (PRIORITY_ORDER.index(x) if x in PRIORITY_ORDER else 999, x),
    )


def _read_gtfs_csv(z: zipfile.ZipFile, file_info: zipfile.ZipInfo) -> tuple[pd.DataFrame, bool]:
    """Read one table as strings, returning (df, True) if it was not valid UTF-8."""
    try:
        with z.open(file_info) as f:
            return pd.read_csv(f, dtype=str, keep_default_na=False), False
    except UnicodeDecodeError:
        # GTFS requires UTF-8, but older exports are often Windows-1252.
        with z.open(file_info) as f:
            df = pd.read_csv(f, dtype=str, keep_default_na=False, encoding="cp1252", encoding_errors="replace")
            return df, True


def load_gtfs_tables_from_bytes(
    zip_bytes: bytes,
    max_unzipped_bytes: int = MAX_UNZIPPED_BYTES,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Return (tables, names of tables that were not valid UTF-8), or raise FeedLoadError."""
    tables: dict[str, pd.DataFrame] = {}
    non_utf8: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
            members = [
                i for i in z.infolist()
                if i.filename.endswith(".txt") and not i.filename.startswith("__MACOSX") and i.file_size > 0
            ]
            # zipfile never yields more than the declared size, so this check cannot be bypassed by lying headers.
            if sum(i.file_size for i in members) > max_unzipped_bytes:
                raise FeedLoadError(
                    f"its tables exceed the {max(1, max_unzipped_bytes // (1024 * 1024))} MB unzipped limit."
                )
            for file_info in members:
                clean_name = file_info.filename.split("/")[-1]
                try:
                    tables[clean_name], was_fallback = _read_gtfs_csv(z, file_info)
                except pd.errors.EmptyDataError:
                    continue
                except pd.errors.ParserError as exc:
                    raise FeedLoadError(f"{clean_name} is not valid CSV ({exc}).") from exc
                if was_fallback:
                    non_utf8.append(clean_name)
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise FeedLoadError("it is not a valid ZIP archive, or it is damaged.") from exc
    except (RuntimeError, NotImplementedError) as exc:
        raise FeedLoadError("it is encrypted or uses an unsupported compression method.") from exc
    return tables, non_utf8


def reload_single_table_from_bytes(zip_bytes: bytes, filename: str) -> pd.DataFrame:
    if not zip_bytes:
        return pd.DataFrame()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as z:
        for file_info in z.infolist():
            if not file_info.filename.startswith("__MACOSX"):
                clean_name = file_info.filename.split("/")[-1]
                if clean_name == filename:
                    if file_info.file_size == 0:
                        return pd.DataFrame()
                    try:
                        return _read_gtfs_csv(z, file_info)[0]
                    except pd.errors.EmptyDataError:
                        return pd.DataFrame()
    return pd.DataFrame()


def create_gtfs_zip_bytes(tables_dict: dict[str, pd.DataFrame]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for filename, df in tables_dict.items():
            z.writestr(filename, df.to_csv(index=False, encoding="utf-8"))
    return buffer.getvalue()
