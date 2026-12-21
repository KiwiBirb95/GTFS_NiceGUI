"""Entry point: `python main.py`. The application itself lives in gtfs_app/."""
import multiprocessing
import os
import socket

from nicegui import ui

from gtfs_app.app import create_app


def find_free_port(preferred_port: int = 8080) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred_port))
            return preferred_port
        except OSError:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s2:
                s2.bind(("", 0))
                return s2.getsockname()[1]


if __name__ in {"__main__", "__mp_main__"}:
    multiprocessing.freeze_support()
    create_app()
    run_host = os.environ.get("HOST", "127.0.0.1")
    port_raw = os.environ.get("PORT", "").strip()
    run_port = int(port_raw) if port_raw.isdigit() else find_free_port(8080)
    show_raw = os.environ.get("SHOW_BROWSER", "").strip().lower()
    run_show = True if not show_raw else show_raw in {"1", "true", "yes"}
    ui.run(
        title="GTFS Workbench",
        host=run_host,
        port=run_port,
        reload=False,
        show=run_show,  # Opens one browser tab automatically; switch to native=True for a desktop window
    )
