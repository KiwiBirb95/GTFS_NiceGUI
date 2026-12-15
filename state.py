import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import pandas as pd

MAX_HISTORY = 20
SPATIAL_TABLES = {"shapes.txt", "stops.txt", "trips.txt", "routes.txt", "stop_times.txt"}
SCHEDULE_TABLES = {
    "calendar.txt",
    "calendar_dates.txt",
    "trips.txt",
    "routes.txt",
    "stop_times.txt",
    "frequencies.txt",
    "feed_info.txt",
}

# Global per-tab session registry used by FastAPI HTTP routes (map JSON, ZIP, reports)
SESSIONS: dict[str, "AppState"] = {}


def get_bundle_dir() -> Path:
    """Return directory holding bundled data files (PyInstaller _MEIPASS or source dir)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def get_app_dir() -> Path:
    """Return directory containing the running executable (or source dir in dev mode)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(*parts: str) -> Path:
    """Resolve a bundled or app-local resource path in both dev and frozen modes."""
    bundled = get_bundle_dir().joinpath(*parts)
    if bundled.exists():
        return bundled
    local = get_app_dir().joinpath(*parts)
    if local.exists():
        return local
    return bundled


async def read_upload_event(e) -> tuple[str, bytes]:
    """Read filename and raw bytes from a NiceGUI 4.x upload event."""
    return e.file.name, await e.file.read()


@dataclass
class FeedState:
    prefix: str
    label: str
    filename: str | None = None
    raw_zip_bytes: bytes | None = None
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    history_idx: int = -1
    validation_result: dict[str, Any] | None = None
    spatial_version: int = 0
    map_payload_bytes: bytes | None = None
    map_payload_version: int = -1
    map_payload_center: tuple[float, float, int] | None = None
    schedule_version: int = 0
    schedule_calendar_cache: dict[str, Any] | None = None
    schedule_calendar_version: int = -1
    schedule_trip_spans_cache: pd.DataFrame | None = None
    schedule_trip_spans_version: int = -1

    def mark_spatial_dirty(self):
        self.spatial_version += 1
        self.map_payload_bytes = None
        self.map_payload_version = -1
        self.map_payload_center = None

    def mark_schedule_dirty(self):
        self.schedule_version += 1
        self.schedule_calendar_cache = None
        self.schedule_calendar_version = -1
        self.schedule_trip_spans_cache = None
        self.schedule_trip_spans_version = -1

    def clear(self):
        self.filename = None
        self.raw_zip_bytes = None
        self.tables = {}
        self.history = []
        self.history_idx = -1
        self.validation_result = None
        self.mark_spatial_dirty()
        self.mark_schedule_dirty()

    @property
    def base_name(self) -> str:
        if self.filename:
            return self.filename.rsplit(".", 1)[0]
        return f"{self.prefix}_gtfs_feed"


class AppState:
    def __init__(self):
        self.session_id: str = uuid.uuid4().hex
        self.feed_a = FeedState(prefix="feed_a", label="Feed A")
        self.feed_b = FeedState(prefix="feed_b", label="Feed B")
        self.map_json_bytes: bytes = b"{}"
        self.route_diff_bytes: bytes = b"{}"
        self.last_active: float = time.monotonic()
        self._listeners: list[Callable[[str, str | None], None]] = []

    def touch(self):
        self.last_active = time.monotonic()

    def has_loaded_feeds(self) -> bool:
        return bool(self.feed_a.tables or self.feed_b.tables)

    def clear_all_feeds(self):
        self.feed_a.clear()
        self.feed_b.clear()
        self.map_json_bytes = b"{}"
        self.route_diff_bytes = b"{}"

    def get_feed(self, prefix: str) -> FeedState:
        return self.feed_a if prefix == "feed_a" else self.feed_b

    def subscribe(self, fn: Callable[[str, str | None], None]):
        """Register a listener(event_type, target_prefix)."""
        self._listeners.append(fn)

    def notify(self, event_type: str, prefix: str | None = None):
        for fn in self._listeners:
            fn(event_type, prefix)

    def record_change(
        self,
        prefix: str,
        filename: str,
        description: str,
        new_df: pd.DataFrame,
        silent_editor: bool = False,
    ) -> bool:
        feed = self.get_feed(prefix)
        if filename not in feed.tables:
            return False

        current_df = feed.tables[filename]
        if current_df.equals(new_df):
            return False

        if feed.history_idx < len(feed.history) - 1:
            feed.history = feed.history[: feed.history_idx + 1]

        feed.history.append(
            {
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "filename": filename,
                "description": description,
                "prev_df": current_df.copy(),
                "new_df": new_df.copy(),
            }
        )

        if len(feed.history) > MAX_HISTORY:
            feed.history.pop(0)

        feed.history_idx = len(feed.history) - 1
        feed.tables[filename] = new_df
        if filename in SPATIAL_TABLES:
            feed.mark_spatial_dirty()
        if filename in SCHEDULE_TABLES:
            feed.mark_schedule_dirty()
        self.touch()

        event = "cell_edit" if silent_editor else "table_mutated"
        self.notify(event, f"{prefix}:{filename}")
        return True

    def undo(self, prefix: str) -> str | None:
        feed = self.get_feed(prefix)
        if feed.history_idx < 0:
            return None
        entry = feed.history[feed.history_idx]
        feed.tables[entry["filename"]] = entry["prev_df"].copy()
        feed.history_idx -= 1
        if entry["filename"] in SPATIAL_TABLES:
            feed.mark_spatial_dirty()
        if entry["filename"] in SCHEDULE_TABLES:
            feed.mark_schedule_dirty()
        self.touch()
        self.notify("history_changed", f"{prefix}:{entry['filename']}")
        return entry["filename"]

    def redo(self, prefix: str) -> str | None:
        feed = self.get_feed(prefix)
        if feed.history_idx >= len(feed.history) - 1:
            return None
        feed.history_idx += 1
        entry = feed.history[feed.history_idx]
        feed.tables[entry["filename"]] = entry["new_df"].copy()
        if entry["filename"] in SPATIAL_TABLES:
            feed.mark_spatial_dirty()
        if entry["filename"] in SCHEDULE_TABLES:
            feed.mark_schedule_dirty()
        self.touch()
        self.notify("history_changed", f"{prefix}:{entry['filename']}")
        return entry["filename"]