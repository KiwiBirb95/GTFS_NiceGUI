import re
import urllib.parse

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, Response

from gtfs_app.core.feed_io import create_gtfs_zip_bytes
from gtfs_app.core.schedule import (get_schedule_calendar_json,
                                    get_schedule_day_json)
from gtfs_app.core.spatial import get_metro_reference_bytes
from gtfs_app.guardrails import build_health_payload
from gtfs_app.state import SESSIONS


def _content_disposition_attachment(filename: str) -> str:
    clean = re.sub(r"[\r\n\x00]+", "", filename or "gtfs_feed.zip").strip()
    if not clean:
        clean = "gtfs_feed.zip"
    ascii_fallback = re.sub(r'[^ -~]|["\\;]', "_", clean).strip() or "gtfs_feed.zip"
    encoded = urllib.parse.quote(clean, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def create_api_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/health")
    def api_health():
        return build_health_payload(SESSIONS)

    @router.get("/api/gtfs-map/metro-reference")
    def api_map_metro_reference():
        return Response(
            content=get_metro_reference_bytes(),
            media_type="application/json",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @router.get("/api/gtfs-map/{session_id}/{prefix}")
    def api_map_feed_data(session_id: str, prefix: str):
        state = SESSIONS.get(session_id)
        if not state or prefix not in ("feed_a", "feed_b"):
            return Response(status_code=404)
        state.touch()
        feed = state.get_feed(prefix)
        return Response(
            content=feed.map_payload_bytes or b"{}",
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/route-diff/{session_id}")
    def api_route_diff_data(session_id: str):
        state = SESSIONS.get(session_id)
        if not state:
            return Response(content=b"{}", media_type="application/json")
        state.touch()
        return Response(
            content=state.route_diff_bytes,
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/schedule/{session_id}/{prefix}/calendar")
    def api_schedule_calendar(session_id: str, prefix: str):
        state = SESSIONS.get(session_id)
        if not state or prefix not in ("feed_a", "feed_b"):
            return Response(status_code=404)
        state.touch()
        feed = state.get_feed(prefix)
        return Response(
            content=get_schedule_calendar_json(feed),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/schedule/{session_id}/{prefix}/day")
    def api_schedule_day(session_id: str, prefix: str, date: str = "", routes: str = ""):
        state = SESSIONS.get(session_id)
        if not state or prefix not in ("feed_a", "feed_b"):
            return Response(status_code=404)
        state.touch()
        feed = state.get_feed(prefix)
        return Response(
            content=get_schedule_day_json(feed, date, routes),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/download-gtfs/{session_id}/{prefix}")
    def api_download_gtfs(session_id: str, prefix: str):
        state = SESSIONS.get(session_id)
        if not state or prefix not in ("feed_a", "feed_b"):
            return Response(status_code=404)
        state.touch()
        feed = state.get_feed(prefix)
        if not feed.tables:
            return Response(status_code=404)
        zip_bytes = create_gtfs_zip_bytes(feed.tables)
        fname = f"{feed.base_name}_modified.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": _content_disposition_attachment(fname)},
        )

    @router.get("/api/validator-report/{session_id}/{prefix}")
    def api_validator_report(session_id: str, prefix: str):
        state = SESSIONS.get(session_id)
        if not state or prefix not in ("feed_a", "feed_b"):
            return HTMLResponse("Session not found.", status_code=404)
        state.touch()
        feed = state.get_feed(prefix)
        if not feed.validation_result or not feed.validation_result.get("html_content"):
            return HTMLResponse("No HTML report available.", status_code=404)
        return HTMLResponse(feed.validation_result["html_content"])

    return router
