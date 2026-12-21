"""Locate bundled files, both from source and in a PyInstaller build."""
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent


def get_bundle_dir() -> Path:
    """Return directory holding bundled data files (PyInstaller _MEIPASS or source dir)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return PROJECT_DIR


def get_app_dir() -> Path:
    """Return directory containing the running executable (or source dir in dev mode)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return PROJECT_DIR


def resource_path(*parts: str) -> Path:
    """Resolve a bundled or app-local resource path in both dev and frozen modes."""
    bundled = get_bundle_dir().joinpath(*parts)
    if bundled.exists():
        return bundled
    local = get_app_dir().joinpath(*parts)
    if local.exists():
        return local
    return bundled
