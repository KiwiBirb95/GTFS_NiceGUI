from typing import Callable

from nicegui import ui


async def read_upload_event(e) -> tuple[str, bytes]:
    """Read filename and raw bytes from a NiceGUI 4.x upload event."""
    return e.file.name, await e.file.read()


def run_js(element, code: str) -> None:
    """Execute JavaScript on the element's client if it has not been deleted."""
    client = element.client
    if not client.is_deleted:
        client.run_javascript(code)


def render_empty_state(
    icon: str,
    title: str,
    description: str,
    *,
    on_open_feeds: Callable | None = None,
    card: bool = False,
    extra_builder: Callable[[], None] | None = None,
):
    """Render a consistent centered empty state with optional extra content and CTA."""
    if card:
        container = ui.card().classes("w-full app-card p-8 items-center text-center gap-3").props(
            "flat bordered"
        )
    else:
        container = ui.column().classes("w-full items-center text-center py-10 gap-3")

    with container:
        ui.icon(icon, color="primary").classes("text-4xl opacity-80")
        ui.label(title).classes("text-lg font-semibold")
        ui.label(description).classes("text-sm text-slate-500 dark:text-slate-400 max-w-xl")
        if extra_builder is not None:
            extra_builder()
        if on_open_feeds is not None:
            ui.button(
                "Open Feeds Bar",
                icon="folder_zip",
                color="primary",
                on_click=on_open_feeds,
            ).props("unelevated no-caps dense")
    return container
