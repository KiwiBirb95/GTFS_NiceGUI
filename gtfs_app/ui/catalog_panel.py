import logging
from typing import Any, Awaitable, Callable

from nicegui import background_tasks, run, ui

from gtfs_app.core.mobility_db import MOBILITY_DB, resolve_socal_operators
from gtfs_app.state import AppState

logger = logging.getLogger(__name__)


class FeedCatalogPanel:
    """Operators Catalog tab: Download ZIPs or 1-click Load into Feed A / Feed B."""

    def __init__(
        self,
        state: AppState,
        on_load_feed_bytes: Callable[[str, str, bytes], Awaitable[None]],
    ):
        self.state = state
        self.on_load_feed_bytes = on_load_feed_bytes
        self._ca_feeds: list[dict[str, Any]] = []
        self._source_mode: str = ""
        self._search: str = ""
        self._show_all_ca: bool = False
        self._loaded_once: bool = False
        self._datasets_by_id: dict[str, list[dict[str, Any]]] = {}

        self.root = ui.card().classes("w-full app-card p-3 gap-3").props("flat bordered")
        with self.root:
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("cloud_download", color="primary").classes("text-xl")
                    ui.label("SoCal GTFS Feed Directory").classes("text-base font-semibold")
                    self._source_pill = ui.label("").classes(
                        "app-pill text-xs bg-blue-500/10 text-blue-700 dark:text-blue-300 border border-blue-500/20"
                    )
                    self._source_pill.visible = False

                with ui.row().classes("items-center gap-2"):
                    ui.input(
                        placeholder="Filter operators...",
                        on_change=lambda e: (setattr(self, "_search", (e.value or "").strip().lower()), self._render_list.refresh()),
                    ).props("outlined dense clearable").classes("w-56")
                    ui.switch(
                        "All California",
                        value=self._show_all_ca,
                        on_change=lambda e: (setattr(self, "_show_all_ca", bool(e.value)), self._render_list.refresh()),
                    ).props("dense")
                    ui.button(
                        "Refresh Catalog",
                        icon="refresh",
                        on_click=lambda: background_tasks.create(
                            self.ensure_fresh(force=True), name="gtfs-catalog-refresh", context=self.root
                        ),
                    ).props("flat dense no-caps")

            self._loading_row = ui.row().classes("items-center gap-2 py-2")
            with self._loading_row:
                ui.spinner(size="sm")
                ui.label("Fetching Mobility Database catalog...").classes("text-sm text-slate-500")
            self._loading_row.visible = False

            self._render_list()

    async def ensure_fresh(self, force: bool = False):
        if self._loaded_once and not force:
            return
        self._loading_row.visible = True
        try:
            feeds, mode = await run.io_bound(MOBILITY_DB.get_california_feeds, force)
            self._ca_feeds = feeds
            self._source_mode = mode
            self._loaded_once = True
            self._source_pill.text = (
                f"Mobility DB API ({len(feeds)} CA feeds)"
                if mode == "api"
                else f"Public CSV Fallback ({len(feeds)} CA feeds)"
            )
            self._source_pill.visible = True
            self._render_list.refresh()
        except Exception as exc:
            logger.exception("Failed to load Mobility Database catalog")
            ui.notify(f"Catalog load failed: {exc}", type="negative")
        finally:
            self._loading_row.visible = False

    async def _load_url_into_feed(self, prefix: str, label: str, url: str):
        if not url:
            ui.notify(f"No download URL available for {label}.", type="warning")
            return
        ui.notify(f"Downloading {label}...", type="info")
        try:
            raw_bytes = await run.io_bound(MOBILITY_DB.fetch_zip_bytes, url)
            safe_name = "".join(c if c.isalnum() or c in " -_" else "_" for c in label).strip() + ".zip"
            await self.on_load_feed_bytes(prefix, safe_name, raw_bytes)
        except ValueError as exc:
            ui.notify(f"Download failed for {label}: {exc}", type="negative")
        except Exception:
            logger.exception("Failed to fetch remote GTFS ZIP for %s", label)
            ui.notify(f"Download failed for {label}. Please try again later.", type="negative")

    async def _toggle_versions(self, feed_id: str):
        if not feed_id:
            return
        if feed_id in self._datasets_by_id:
            self._datasets_by_id.pop(feed_id, None)
            self._render_list.refresh()
            return
        try:
            ds_list = await run.io_bound(MOBILITY_DB.get_feed_datasets, feed_id, 10)
            self._datasets_by_id[feed_id] = ds_list
            self._render_list.refresh()
        except Exception as exc:
            ui.notify(f"Could not fetch versions for {feed_id}: {exc}", type="negative")

    @ui.refreshable_method
    def _render_list(self):
        if not self._loaded_once:
            ui.label("Open this tab to load the Southern California GTFS operator directory.").classes(
                "text-sm text-slate-500 py-4"
            )
            return

        rows = (
            [
                {
                    "label": f"{f['provider']}{(' — ' + f['feed_name']) if f['feed_name'] else ''}",
                    "mdb_id": f["id"],
                    "download_url": f["download_url"],
                    "producer_url": f["producer_url"],
                    "downloaded_at": f["downloaded_at"],
                    "start_date": f["start_date"],
                    "end_date": f["end_date"],
                }
                for f in sorted(self._ca_feeds, key=lambda x: x["provider"].lower())
            ]
            if self._show_all_ca
            else resolve_socal_operators(self._ca_feeds)
        )

        if self._search:
            rows = [r for r in rows if self._search in r["label"].lower() or self._search in r["mdb_id"].lower()]

        with ui.column().classes("w-full gap-1.5"):
            for item in rows:
                url = item["download_url"]
                fid = item["mdb_id"]
                with ui.card().classes("w-full p-2.5 gap-1.5 border border-[var(--app-border)]").props("flat"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        with ui.column().classes("gap-0.5 min-w-0"):
                            with ui.row().classes("items-center gap-2"):
                                ui.label(item["label"]).classes("text-sm font-semibold")
                                if fid:
                                    ui.label(fid).classes("app-pill text-xs bg-slate-500/10 border border-[var(--app-border)]")
                                if not url:
                                    ui.label("Not matched — set override_url").classes("text-xs text-amber-600")
                            meta_parts = []
                            if item["start_date"] and item["end_date"]:
                                meta_parts.append(f"Service: {item['start_date']} → {item['end_date']}")
                            if item["downloaded_at"]:
                                meta_parts.append(f"Snapshot: {item['downloaded_at']}")
                            if meta_parts:
                                ui.label(" · ".join(meta_parts)).classes("text-xs text-slate-500 dark:text-slate-400")

                        with ui.row().classes("items-center gap-1.5 no-wrap shrink-0"):
                            if url:
                                ui.button(
                                    "Download ZIP",
                                    icon="download",
                                    on_click=lambda u=url: ui.navigate.to(u, new_tab=True),
                                ).props("outline dense no-caps").classes("min-w-[124px]")
                                ui.button(
                                    "Load → A",
                                    on_click=lambda u=url, lbl=item["label"]: self._load_url_into_feed("feed_a", lbl, u),
                                ).props("unelevated dense no-caps color=primary").classes("min-w-[84px]")
                                ui.button(
                                    "Load → B",
                                    on_click=lambda u=url, lbl=item["label"]: self._load_url_into_feed("feed_b", lbl, u),
                                ).props("unelevated dense no-caps color=deep-orange-7").classes("min-w-[84px]")
                            if self._source_mode == "api":
                                if fid:
                                    is_open = fid in self._datasets_by_id
                                    ui.button(
                                        "Hide Versions" if is_open else "Versions",
                                        icon="history",
                                        on_click=lambda f_id=fid: self._toggle_versions(f_id),
                                    ).props("flat dense no-caps").classes("min-w-[108px]")
                                else:
                                    ui.element("div").classes("w-[108px]")

                    if fid and fid in self._datasets_by_id:
                        ds_list = self._datasets_by_id[fid]
                        with ui.column().classes("w-full pl-3 pt-1 gap-1 border-t border-[var(--app-border)]"):
                            if not ds_list:
                                ui.label("No historical snapshots returned.").classes("text-xs text-slate-500")
                            for ds in ds_list:
                                ds_url = ds["hosted_url"]
                                ds_label = f"{item['label']} ({ds['downloaded_at']})"
                                with ui.row().classes("w-full items-center justify-between text-xs gap-2"):
                                    ui.label(
                                        f"{ds['downloaded_at']}  |  Service: {ds['start_date'] or '?'} → {ds['end_date'] or '?'}  ({ds['id']})"
                                    ).classes("tabular-nums text-slate-600 dark:text-slate-300")
                                    with ui.row().classes("items-center gap-1"):
                                        ui.button("ZIP", on_click=lambda u=ds_url: ui.navigate.to(u, new_tab=True)).props("flat dense no-caps")
                                        ui.button("→ A", on_click=lambda u=ds_url, l=ds_label: self._load_url_into_feed("feed_a", l, u)).props("outline dense no-caps color=primary")
                                        ui.button("→ B", on_click=lambda u=ds_url, l=ds_label: self._load_url_into_feed("feed_b", l, u)).props("outline dense no-caps color=deep-orange-7")
