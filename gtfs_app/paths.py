import sys
from pathlib import Path


def get_bundle_dir() -> Path:
    """Return directory holding bundled data files (PyInstaller _MEIPASS or project root)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def get_app_dir() -> Path:
    """Return directory containing the running executable (or project root in dev mode)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_path(*parts: str) -> Path:
    """Resolve a bundled or app-local resource path in both dev and frozen modes."""
    bundled = get_bundle_dir().joinpath(*parts)
    if bundled.exists():
        return bundled
    local = get_app_dir().joinpath(*parts)
    if local.exists():
        return local
    return bundled
