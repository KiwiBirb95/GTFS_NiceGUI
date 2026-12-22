import asyncio
import contextlib
import ctypes
import gc
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


MAX_UPLOAD_MB = max(1, _env_int("GTFS_MAX_UPLOAD_MB", 100))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MAX_UNZIPPED_MB = max(1, _env_int("GTFS_MAX_UNZIPPED_MB", 1500))
MAX_UNZIPPED_BYTES = MAX_UNZIPPED_MB * 1024 * 1024
RAM_SOFT_PCT = _env_float("GTFS_RAM_SOFT_PCT", 75.0)
RAM_HARD_PCT = _env_float("GTFS_RAM_HARD_PCT", 88.0)
IDLE_TIMEOUT_SEC = max(60, _env_int("GTFS_IDLE_TIMEOUT_SEC", 1800))
MAX_LOADED_SESSIONS = max(1, _env_int("GTFS_MAX_LOADED_SESSIONS", 20))
MAX_VALIDATORS = max(1, _env_int("GTFS_MAX_VALIDATORS", 1))
JAVA_XMX = os.environ.get("GTFS_JAVA_XMX", "2g").strip() or "2g"
RAM_ENFORCE_WINDOWS = os.environ.get("GTFS_RAM_ENFORCE_WINDOWS", "").strip().lower() in {"1", "true", "yes"}

VALIDATOR_STATS: dict[str, int] = {"running": 0, "queued": 0}
_SEMAPHORE_BY_LOOP: dict[int, asyncio.Semaphore] = {}


def get_validator_semaphore() -> asyncio.Semaphore:
    """Return a validator semaphore bound to the active asyncio event loop."""
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    sem = _SEMAPHORE_BY_LOOP.get(loop_id)
    if sem is None:
        sem = asyncio.Semaphore(MAX_VALIDATORS)
        _SEMAPHORE_BY_LOOP[loop_id] = sem
    return sem


def _read_int_file(path: str) -> int | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        if not raw or raw == "max":
            return None
        return int(raw)
    except (OSError, ValueError):
        return None


def _read_cgroup_v2_memory() -> tuple[int, int] | None:
    limit = _read_int_file("/sys/fs/cgroup/memory.max")
    current = _read_int_file("/sys/fs/cgroup/memory.current")
    if limit is None or current is None or limit <= 0 or limit > (1 << 50):
        return None
    # Subtract reclaimable page cache when available so container memory matches active usage.
    stat_path = "/sys/fs/cgroup/memory.stat"
    inactive_file = 0
    try:
        with open(stat_path, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[0] == "inactive_file":
                    inactive_file = int(parts[1])
                    break
    except (OSError, ValueError):
        pass
    used = max(0, current - inactive_file)
    return used, limit


def _read_cgroup_v1_memory() -> tuple[int, int] | None:
    limit = _read_int_file("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    current = _read_int_file("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if limit is None or current is None or limit <= 0 or limit > (1 << 50):
        return None
    return max(0, current), limit


def _read_proc_meminfo() -> tuple[int, int] | None:
    try:
        info: dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                parts = rest.strip().split()
                if parts:
                    info[key] = int(parts[0]) * 1024
        total = info.get("MemTotal")
        available = info.get("MemAvailable")
        if total and available is not None and total > 0:
            return max(0, total - available), total
    except (OSError, ValueError):
        pass
    return None


def _read_windows_memory() -> tuple[int, int] | None:
    if os.name != "nt":
        return None

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    with contextlib.suppress(Exception):
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            total = int(status.ullTotalPhys)
            avail = int(status.ullAvailPhys)
            if total > 0:
                return max(0, total - avail), total
    return None


def get_memory_usage() -> dict[str, Any]:
    """Return memory usage stats preferring cgroup container limits over host RAM."""
    for source, reader in (
        ("cgroup_v2", _read_cgroup_v2_memory),
        ("cgroup_v1", _read_cgroup_v1_memory),
        ("proc_meminfo", _read_proc_meminfo),
        ("windows", _read_windows_memory),
    ):
        res = reader()
        if res is not None:
            used_bytes, total_bytes = res
            pct = (used_bytes / total_bytes) * 100.0 if total_bytes > 0 else 0.0
            return {
                "source": source,
                "used_mb": round(used_bytes / (1024 * 1024), 1),
                "total_mb": round(total_bytes / (1024 * 1024), 1),
                "pct": round(pct, 1),
            }
    return {"source": "unknown", "used_mb": 0.0, "total_mb": 0.0, "pct": 0.0}


def evict_idle_sessions(
    sessions: dict[str, Any],
    *,
    exclude_session_id: str | None = None,
    idle_timeout_sec: int = IDLE_TIMEOUT_SEC,
    max_loaded_sessions: int = MAX_LOADED_SESSIONS,
    force_evict_lru: bool = False,
) -> dict[str, int]:
    """Clear heavy feeds from timed-out, over-cap, or LRU sessions and notify open tabs."""
    now = time.monotonic()
    expired_cleared = 0
    lru_cleared = 0
    evicted: list[tuple[Any, str]] = []

    for sid, st in list(sessions.items()):
        client = getattr(st, "client", None)
        if client is not None and getattr(client, "is_deleted", False):
            if st.has_loaded_feeds():
                st.clear_all_feeds()
            sessions.pop(sid, None)
            continue
        if sid == exclude_session_id:
            continue
        last_active = getattr(st, "last_active", now)
        if (now - last_active) >= idle_timeout_sec:
            if st.has_loaded_feeds():
                st.clear_all_feeds()
                expired_cleared += 1
                evicted.append((st, "idle"))

    loaded = [
        (getattr(st, "last_active", 0.0), sid, st)
        for sid, st in list(sessions.items())
        if sid != exclude_session_id and st.has_loaded_feeds()
    ]
    loaded.sort(key=lambda item: item[0])

    excess = max(0, len(loaded) - max_loaded_sessions)
    if force_evict_lru and excess == 0 and loaded:
        excess = 1

    for _, _, st in loaded[:excess]:
        st.clear_all_feeds()
        lru_cleared += 1
        evicted.append((st, "memory"))

    if expired_cleared or lru_cleared:
        gc.collect()

    for st, reason in evicted:
        try:
            handler = getattr(st, "on_feeds_evicted", None)
            if not callable(handler):
                continue
            client = getattr(st, "client", None)
            if client is not None:
                if getattr(client, "is_deleted", False):
                    continue
                with client:
                    handler(reason)
            else:
                handler(reason)
        except Exception:
            logger.exception("Failed to notify session %s of %s eviction", getattr(st, "session_id", "?"), reason)

    return {"expired_cleared": expired_cleared, "lru_cleared": lru_cleared}


def check_capacity_for_heavy_op(
    sessions: dict[str, Any],
    current_session_id: str,
    op_name: str,
) -> tuple[bool, str | None]:
    """Enforce soft/hard memory limits and loaded-session caps before heavy operations."""
    evict_idle_sessions(sessions, exclude_session_id=current_session_id)
    mem = get_memory_usage()
    # On local Windows desktops, GlobalMemoryStatusEx reflects all user desktop apps rather than a
    # dedicated server/container budget, so skip RAM-percentage blocking unless explicitly enabled.
    if mem["source"] == "windows" and not RAM_ENFORCE_WINDOWS:
        return True, None
    pct = mem["pct"]

    if pct >= RAM_HARD_PCT:
        evict_idle_sessions(sessions, exclude_session_id=current_session_id, force_evict_lru=True)
        mem = get_memory_usage()
        pct = mem["pct"]

    if pct >= RAM_HARD_PCT:
        return (
            False,
            f"Server memory is at {pct:.0f}% ({mem['used_mb']:.0f}/{mem['total_mb']:.0f} MB). "
            f"{op_name} is temporarily paused until active sessions finish or free memory.",
        )

    if pct >= RAM_SOFT_PCT:
        return (
            False,
            f"Server memory is high ({pct:.0f}%, limit {RAM_SOFT_PCT:.0f}%). "
            f"Please wait a moment and retry {op_name}.",
        )

    return True, None


def build_health_payload(sessions: dict[str, Any]) -> dict[str, Any]:
    """Return structured health and resource telemetry for `/api/health`."""
    mem = get_memory_usage()
    loaded_count = sum(1 for st in sessions.values() if st.has_loaded_feeds())
    status = "degraded" if mem["pct"] >= RAM_HARD_PCT else ("busy" if mem["pct"] >= RAM_SOFT_PCT else "ok")
    return {
        "status": status,
        "memory": mem,
        "sessions": {
            "total": len(sessions),
            "loaded": loaded_count,
            "max_loaded": MAX_LOADED_SESSIONS,
            "idle_timeout_sec": IDLE_TIMEOUT_SEC,
        },
        "validator": {
            "running": VALIDATOR_STATS["running"],
            "queued": VALIDATOR_STATS["queued"],
            "max_concurrent": MAX_VALIDATORS,
            "java_xmx": JAVA_XMX,
        },
        "limits": {
            "max_upload_mb": MAX_UPLOAD_MB,
            "max_unzipped_mb": MAX_UNZIPPED_MB,
            "ram_soft_pct": RAM_SOFT_PCT,
            "ram_hard_pct": RAM_HARD_PCT,
        },
    }
