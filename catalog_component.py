import csv
import io
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable

from nicegui import background_tasks, run, ui

from guardrails import MAX_UPLOAD_BYTES, MAX_UPLOAD_MB
from state import AppState

logger = logging.getLogger(__name__)

MDB_API_BASE = "https://api.mobilitydatabase.org/v1"
MDB_CSV_FALLBACK_URL = "https://files.mobilitydatabase.org/feeds_v2.csv"
CATALOG_TTL_SEC = 6 * 3600
TOKEN_TTL_SEC = 50 * 60

SOCAL_OPERATORS: list[dict[str, Any]] = [
    {"label": "LA Metro Bus", "mdb_id": "mdb-29", "match_terms": ["los angeles county metropolitan", "metro bus"], "override_url": ""},
    {"label": "LA Metro Rail", "mdb_id": "mdb-30", "match_terms": ["los angeles county metropolitan", "metro rail"], "override_url": ""},
    {"label": "Big Blue Bus (Santa Monica)", "mdb_id": "mdb-37", "match_terms": ["big blue bus", "santa monica"], "override_url": ""},
    {"label": "Long Beach Transit", "mdb_id": "", "match_terms": ["long beach transit"], "override_url": ""},
    {"label": "Culver CityBus", "mdb_id": "", "match_terms": ["culver city"], "override_url": ""},
    {"label": "LADOT (DASH / Commuter Express)", "mdb_id": "mdb-1210", "match_terms": ["ladot", "los angeles department of transportation"], "override_url": ""},
    {"label": "GTrans (Gardena)", "mdb_id": "", "match_terms": ["gtrans", "gardena"], "override_url": ""},
    {"label": "Foothill Transit", "mdb_id": "mdb-101", "match_terms": ["foothill transit"], "override_url": ""},
    {"label": "Glendale Beeline", "mdb_id": "", "match_terms": ["glendale beeline", "city of glendale"], "override_url": ""},
    {"label": "City of Commerce", "mdb_id": "", "match_terms": ["commerce municipal", "city of commerce"], "override_url": ""},
    {"label": "Montebello Bus Lines", "mdb_id": "", "match_terms": ["montebello"], "override_url": ""},
    {"label": "Metrolink", "mdb_id": "", "match_terms": ["metrolink", "southern california regional rail"], "override_url": ""},
    {"label": "Torrance Transit", "mdb_id": "", "match_terms": ["torrance transit"], "override_url": ""},
    {"label": "OCTA (Orange County)", "mdb_id": "", "match_terms": ["orange county transportation authority", "octa"], "override_url": ""},
    {"label": "Pasadena Transit", "mdb_id": "", "match_terms": ["pasadena transit", "city of pasadena"], "override_url": ""},
    {"label": "Santa Clarita Transit", "mdb_id": "", "match_terms": ["santa clarita"], "override_url": ""},
    {"label": "Norwalk Transit", "mdb_id": "", "match_terms": ["norwalk transit"], "override_url": ""},
]

def _load_refresh_token() -> str:
    tok = os.environ.get("MOBILITY_DB_REFRESH_TOKEN", "").strip()
    if tok:
        return tok
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "MOBILITY_DB_REFRESH_TOKEN":
                return v.strip().strip('"').strip("'")
    return ""

class MobilityDBClient:
    def __init__(self):
        self._lock = threading.Lock()
        self._access_token: str = ""
        self._token_expires_at: float = 0.0
        self._ca_feeds_cache: list[dict[str, Any]] | None = None
        self._ca_feeds_fetched_at: float = 0.0
        self._allowed_urls: set[str] = set()

    def has_token(self) -> bool:
        return bool(_load_refresh_token())

    def _get_access_token(self) -> str:
        with self._lock:
            now = time.monotonic()
            if self._access_token and now < self._token_expires_at:
                return self._access_token

            refresh_token = _load_refresh_token()
            if not refresh_token:
                raise RuntimeError("MOBILITY_DB_REFRESH_TOKEN is not configured.")

            body = json.dumps({"refresh_token": refresh_token}).encode("utf-8")
            req = urllib.request.Request(
                f"{MDB_API_BASE}/tokens",
                data=body,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))

            token = data.get("access_token", "")
            if not token:
                raise RuntimeError("Mobility Database /v1/tokens did not return an access_token.")

            self._access_token = token
            self._token_expires_at = now + TOKEN_TTL_SEC
            return token

    def _api_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        token = self._get_access_token()
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        req = urllib.request.Request(
            f"{MDB_API_BASE}{path}{qs}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            method = "GET",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_california_feeds(self, force_refresh: bool = False) -> tuple[list[dict[str, Any]], str]:
        now = time.monotonic()
        if(
            not force_refresh
            and self._ca_feeds_cache is not None
            and (now - self._ca_feeds_fetched_at) < CATALOG_TTL_SEC
        ):
            return self._ca_feeds_cache, ("api" if self.has_token() else "csv")

        feeds: list[dict[str, Any]] = []
        source = "api"
        if self.has_token():
            raw = self._api_get(
                "/gtfs_feeds",
                {"country_code": "US", "subdivision_name": "California", "status": "active", "limit": 500},
            )
            for item in raw if isinstance(raw, list) else []:
                fid = str(item.get("id") or "").strip()
                provider = str(item.get("provider") or "").strip()
                feed_name = str(item.get("feed_name") or "").strip()
                src_info = item.get("source_info") or {}
                latest = item.get("latest_dataset") or {}
                producer_url = str(src_info.get("producer_url") or "").strip()
                hosted_url = str(latest.get("hosted_url") or "").strip()
                feeds.append(
                    {
                        "id": fid,
                        "provider": provider,
                        "feed_name": feed_name,
                        "producer_url": producer_url,
                        "hosted_url": hosted_url,
                        "download_url": hosted_url or producer_url,
                        "downloaded_at": str(latest.get("downloaded_at") or "")[:10],
                        "start_date": str(latest.get("service_date_range_start") or "")[:10],
                        "end_date": str(latest.get("service_date_range_end") or "")[:10],
                    }
                )
        else:
            source = "csv"
            req = urllib.request.Request(MDB_CSV_FALLBACK_URL, headers={"User-Agent": "GTFS-Workbench/1.0"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            for row in csv.DictReader(io.StringIO(text)):
                if row.get("data_type") != "gtfs":
                    continue
                if "california" not in (row.get("location.subdivision_name") or "").lower():
                    continue
                if (row.get("status") or "active").lower() not in ("active", ""):
                    continue
                prod = (row.get("urls.direct_download") or "").strip()
                latest_u = (row.get("urls.latest") or "").strip()
                feeds.append(
                    {
                        "id": (row.get("mdb_source_id") or row.get("id") or "").strip(),
                        "provider": (row.get("provider") or "").strip(),
                        "feed_name": (row.get("name") or "").strip(),
                        "producer_url": prod,
                        "hosted_url": latest_u,
                        "download_url": latest_u or prod,
                        "downloaded_at": "",
                        "start_date": "",
                        "end_date": "",
                    }
                )

        allowed = set()
        for f in feeds:
            for u in (f["producer_url"], f["hosted_url"], f["download_url"]):
                if u.startswith(("https://", "http://")):
                    allowed.add(u)
        for op in SOCAL_OPERATORS:
            if op.get("override_url", "").startswith(("https://", "http://")):
                allowed.add(op["override_url"])

        with self._lock:
            self._ca_feeds_cache = feeds
            self._ca_feeds_fetched_at = now
            self._allowed_urls.update(allowed)
        return feeds, source

    def get_feed_datasets(self, feed_id: str, limit: int = 12) -> list[dict[str, Any]]:
        if not feed_id or not self.has_token():
            return []
        raw = self._api_get(f"/gtfs_feeds/{urllib.parse.quote(feed_id)}/datasets", {"limit": limit})
        out: list[dict[str, Any]] = []
        for ds in raw if isinstance(raw, list) else []:
            url = str(ds.get("hosted_url") or "").strip()
            if url.startswith(("https://", "http://")):
                with self._lock:
                    self._allowed_urls.add(url)
            out.append(
                {
                    "id": str(ds.get("id") or ""),
                    "hosted_url": url,
                    "downloaded_at": str(ds.get("downloaded_at") or "")[:10],
                    "start_date": str(ds.get("service_date_range_start") or "")[:10],
                    "end_date": str(ds.get("service_date_range_end") or "")[:10],
                }
            )
        return out

    def fetch_zip_bytes(self, url: str) -> bytes:
        with self._lock:
            is_allowed = url in self._allowed_urls
        if not is_allowed or not url.startswith(("https://", "http://")):
            raise ValueError("URL is not in the approved GTFS catalog allowlist.")

        req = urllib.request.Request(url, headers={"User-Agent": "GTFS-Workbench/1.0"})
        chunks: list[bytes] = []
        total = 0
        with urllib.request.urlopen(req, timeout=30) as resp:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise ValueError(f"Feed exceeds the {MAX_UPLOAD_MB} MB download limit.")
                chunks.append(chunk)
        return b"".join(chunks)

MOBILITY_DB = MobilityDBClient()

def resolve_socal_operators(ca_feeds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {f["id"].lower(): f for f in ca_feeds if f.get("id")}
    resolved: list[dict[str, Any]] = []

    for op in SOCAL_OPERATORS:
        matched = None
        if op["mdb_id"]:
            matched = by_id.get(op["mdb_id"].lower())
        if matched is None:
            terms = [t.lower() for t in op.get("match_terms", [])]
            for f in ca_feeds:
                hay = f"{f['provider']} {f['feed_name']}".lower()
                if any(t in hay for t in terms):
                    matched = f
                    break

        override = op.get("override_url", "").strip()
        download_url = override or (matched["download_url"] if matched else "")
        producer_url = override or (matched["producer_url"] if matched else "")
        resolved.append(
            {
                "label": op["label"],
                "mdb_id": matched["id"] if matched else op["mdb_id"],
                "provider": matched["provider"] if matched else op["label"],
                "download_url": download_url,
                "producer_url": producer_url,
                "downloaded_at": matched["downloaded_at"] if matched else "",
                "start_date": matched["start_date"] if matched else "",
                "end_date": matched["end_date"] if matched else "",
            }
        )
    return resolved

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
        except Exception as exc:
            logger.exception("Failed to fetch remote GTFS ZIP")
            ui.notify(f"Download failed for {label}: {exc}", type="negative")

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

                    # Optional expanded historical snapshots drawer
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

