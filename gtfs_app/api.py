"""HTTP endpoints the page's JavaScript and download buttons call."""
import urllib.parse

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, Response

from gtfs_app.core.feed_io import create_gtfs_zip_bytes
from gtfs_app.core.schedule import get_schedule_calendar_json, get_schedule_day_json
from gtfs_app.core.spatial import get_metro_reference_bytes
from gtfs_app.guardrails import build_health_payload
from gtfs_app.state import SESSIONS, AppState, FeedState

router = APIRouter(prefix="/api")


def _get_session(session_id: str) -> AppState:
    state = SESSIONS.get(session_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    state.touch()
    return state


def _get_feed(session_id: str, prefix: str) -> FeedState:
    state = _get_session(session_id)
    if prefix not in ("feed_a", "feed_b"):
        raise HTTPException(status_code=404, detail="Feed not found.")
    return state.get_feed(prefix)


def _json(content: bytes, cache_control: str = "no-store") -> Response:
    return Response(content=content, media_type="application/json", headers={"Cache-Control": cache_control})


@router.get("/health")
def health():
    return build_health_payload(SESSIONS)


@router.get("/gtfs-map/metro-reference")
def metro_reference():
    return _json(get_metro_reference_bytes(), "public, max-age=86400")


@router.get("/gtfs-map/{session_id}/{prefix}")
def map_feed(session_id: str, prefix: str):
    return _json(_get_feed(session_id, prefix).map_payload_bytes or b"{}")


@router.get("/route-diff/{session_id}")
def route_diff(session_id: str):
    return _json(_get_session(session_id).route_diff_bytes)


@router.get("/schedule/{session_id}/{prefix}/calendar")
def schedule_calendar(session_id: str, prefix: str):
    return _json(get_schedule_calendar_json(_get_feed(session_id, prefix)))


@router.get("/schedule/{session_id}/{prefix}/day")
def schedule_day(session_id: str, prefix: str, date: str = "", routes: str = ""):
    return _json(get_schedule_day_json(_get_feed(session_id, prefix), date, routes))


@router.get("/download-gtfs/{session_id}/{prefix}")
def download_gtfs(session_id: str, prefix: str):
    feed = _get_feed(session_id, prefix)
    if not feed.tables:
        raise HTTPException(status_code=404, detail="No feed loaded.")
    fname = urllib.parse.quote(f"{feed.base_name}_modified.zip", safe="")
    return Response(
        content=create_gtfs_zip_bytes(feed.tables),
        media_type="application/zip",
        # RFC 5987 form: raw header values cannot hold non-Latin-1 characters or quotes.
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
    )


@router.get("/validator-report/{session_id}/{prefix}")
def validator_report(session_id: str, prefix: str):
    result = _get_feed(session_id, prefix).validation_result
    if not result or not result.get("html_content"):
        return HTMLResponse("No HTML report available.", status_code=404)
    return HTMLResponse(result["html_content"])
