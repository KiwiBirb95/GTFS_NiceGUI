import json

from nicegui import ui

from gtfs_app.state import AppState
from gtfs_app.ui.common import empty_state, run_js


class SchedulePanel:
    """Dedicated Schedule tab showing Year Heatmap, Month Calendar, and Daily Route Timeline."""

    def __init__(self, state: AppState, on_open_feeds=None):
        self.state = state
        self.on_open_feeds = on_open_feeds
        self.active_prefix: str = "feed_a"
        self._last_rendered_key: tuple | None = None

        self.root = ui.card().classes("w-full app-card p-3 gap-2").props("flat bordered")
        with self.root:
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("calendar_month", color="primary").classes("text-xl")
                    ui.label("Service Calendar & Route Timeline").classes("text-base font-semibold")

                self._feed_switch_row = ui.row().classes("items-center gap-2")
                with self._feed_switch_row:
                    self._feed_toggle = ui.toggle(
                        {"feed_a": "Feed A", "feed_b": "Feed B"},
                        value=self.active_prefix,
                        on_change=lambda e: self._on_feed_toggle(e.value),
                    ).props("dense no-caps unelevated toggle-color=primary")
                    self._single_feed_pill = ui.label("").classes(
                        "app-pill text-xs bg-blue-500/10 text-blue-700 dark:text-blue-300 border border-blue-500/20"
                    )

            self._empty_card = ui.column().classes("w-full items-center text-center py-10 gap-3")
            with self._empty_card:
                empty_state(
                    "calendar_month",
                    "Service Calendar & Route Timeline",
                    "Upload a GTFS ZIP archive in Feed A or Feed B to inspect the year-round service calendar, "
                    "calendar_dates exceptions, and daily route trip timelines.",
                    self.on_open_feeds,
                )

            self._shell_container = ui.column().classes("w-full")
            with self._shell_container:
                ui.html(
                    '<div id="gtfs-schedule-root" class="sched-root"></div>',
                    sanitize=False,
                ).classes("w-full")

        self.update_visibility()

    def _resolve_active_prefix(self) -> str | None:
        has_a = bool(self.state.feed_a.tables)
        has_b = bool(self.state.feed_b.tables)
        if not has_a and not has_b:
            return None
        if self.active_prefix == "feed_a" and has_a:
            return "feed_a"
        if self.active_prefix == "feed_b" and has_b:
            return "feed_b"
        return "feed_a" if has_a else "feed_b"

    def update_visibility(self):
        has_a = bool(self.state.feed_a.tables)
        has_b = bool(self.state.feed_b.tables)
        has_any = has_a or has_b
        self._empty_card.visible = not has_any
        self._shell_container.visible = has_any
        self._feed_switch_row.visible = has_any
        if not has_any:
            return

        resolved = self._resolve_active_prefix() or "feed_a"
        self.active_prefix = resolved
        both = has_a and has_b
        self._feed_toggle.visible = both
        if both and self._feed_toggle.value != resolved:
            self._feed_toggle.value = resolved
        self._single_feed_pill.visible = not both
        if not both:
            feed = self.state.get_feed(resolved)
            self._single_feed_pill.text = f"{feed.label}: {feed.filename or 'Loaded'}"

    def _on_feed_toggle(self, val: str | None):
        if not val or val == self.active_prefix:
            return
        self.active_prefix = val
        self._last_rendered_key = None
        self.ensure_fresh()

    def invalidate_cache(self, prefix: str | None = None):
        if prefix is None or prefix == self.active_prefix:
            self._last_rendered_key = None
        self.update_visibility()

    def ensure_fresh(self):
        self.update_visibility()
        resolved = self._resolve_active_prefix()
        if resolved is None:
            return
        feed = self.state.get_feed(resolved)
        key = (resolved, feed.schedule_version)
        if self._last_rendered_key == key:
            return
        self._last_rendered_key = key
        run_js(
            self.root,
            f"window.loadGtfsSchedule && window.loadGtfsSchedule("
            f"{json.dumps(self.state.session_id)}, "
            f"{json.dumps(resolved)}, "
            f"{int(feed.schedule_version)});"
        )
