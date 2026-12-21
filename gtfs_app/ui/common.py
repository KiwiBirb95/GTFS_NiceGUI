"""UI helpers shared by the panels."""
from typing import Callable

from nicegui import ui


def run_js(element: ui.element, code: str) -> None:
    """Run JavaScript on the element's page, unless that page is already gone."""
    client = element.client
    if not client.is_deleted:
        client.run_javascript(code)


def empty_state(
    icon: str,
    title: str,
    text: str,
    on_open_feeds: Callable | None = None,
    extra: Callable[[], None] | None = None,
) -> None:
    """Fill the current container with a placeholder shown until feeds are loaded."""
    ui.icon(icon, color="primary").classes("text-4xl opacity-80")
    ui.label(title).classes("text-lg font-semibold")
    ui.label(text).classes("text-sm text-slate-500 dark:text-slate-400 max-w-xl")
    if extra is not None:
        extra()
    if on_open_feeds is not None:
        ui.button("Open Feeds Bar", icon="folder_zip", color="primary", on_click=on_open_feeds).props(
            "unelevated no-caps dense"
        )
