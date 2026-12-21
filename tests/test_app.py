"""Runs the real page through NiceGUI's simulated browser."""
import time

from nicegui import ui

from conftest import make_zip
from gtfs_app.guardrails import IDLE_TIMEOUT_SEC, evict_idle_sessions
from gtfs_app.state import SESSIONS


async def upload(user, name: str, data: bytes):
    with user:
        # The page has one upload box per feed and `elements` is an unordered set; Feed A is created first.
        element = min(user.find(kind=ui.upload).elements, key=lambda el: el.id)
    await element.handle_uploads([ui.upload.SmallFileUpload(name, "application/zip", data)])


async def open_page(user):
    SESSIONS.clear()
    await user.open("/")
    return next(iter(SESSIONS.values()))


async def test_upload_then_download(user, small_feed_zip):
    state = await open_page(user)
    await upload(user, "metro – ñ.zip", small_feed_zip)
    await user.should_see("Loaded metro – ñ.zip (7 tables)", retries=20)

    base = f"/api/schedule/{state.session_id}/feed_a"
    assert (await user.http_client.get(f"{base}/calendar")).json()["has_schedule"] is True
    resp = await user.http_client.get(f"/api/download-gtfs/{state.session_id}/feed_a")
    assert resp.status_code == 200
    assert resp.content[:2] == b"PK"
    assert resp.headers["content-disposition"].isascii()


async def test_bad_upload_shows_a_message_and_keeps_the_current_feed(user, small_feed_zip):
    state = await open_page(user)
    await upload(user, "good.zip", small_feed_zip)
    await user.should_see("Loaded good.zip (7 tables)", retries=20)
    await upload(user, "broken.zip", b"not a zip")
    await user.should_see("Could not load broken.zip", retries=20)
    assert state.feed_a.filename == "good.zip"


async def test_non_utf8_upload_warns(user):
    await open_page(user)
    await upload(user, "old.zip", make_zip({"stops.txt": "stop_id,stop_name\n1,Café\n".encode("cp1252")}))
    await user.should_see("read as Windows-1252: stops.txt", retries=20)


async def test_idle_tab_is_told_and_can_be_used_again(user, small_feed_zip):
    state = await open_page(user)
    await upload(user, "first.zip", small_feed_zip)
    await user.should_see("Loaded: first.zip (7 files)", retries=20)

    state.last_active = time.monotonic() - IDLE_TIMEOUT_SEC * 3
    evict_idle_sessions(SESSIONS)
    evict_idle_sessions(SESSIONS)
    await user.should_see("Your feeds were cleared after a long idle period", retries=20)
    await user.should_not_see("Loaded: first.zip (7 files)", retries=20)

    await upload(user, "second.zip", small_feed_zip)
    await user.should_see("Loaded: second.zip (7 files)", retries=20)
    resp = await user.http_client.get(f"/api/download-gtfs/{state.session_id}/feed_a")
    assert resp.status_code == 200


async def test_visitors_cannot_choose_the_validator_jar(user, small_feed_zip):
    await open_page(user)
    await upload(user, "good.zip", small_feed_zip)
    await user.should_see("Loaded good.zip (7 tables)", retries=20)
    user.find("Editors").click()
    await user.should_see("Run Validation", retries=20)
    await user.should_not_see("JAR Path")


async def test_edit_undo_and_clear_refresh_the_page(user, small_feed_zip):
    state = await open_page(user)
    await upload(user, "good.zip", small_feed_zip)
    await user.should_see("(Expired)", retries=20)
    calendar_url = f"/api/schedule/{state.session_id}/feed_a/calendar"
    assert (await user.http_client.get(calendar_url)).json()["end_date"] == "2026-01-11"

    edited = state.feed_a.tables["calendar.txt"].assign(end_date="20991231")
    with user:
        state.record_change("feed_a", "calendar.txt", "Extended service", edited, silent_editor=True)
    await user.should_see("(Active)", retries=20)
    assert (await user.http_client.get(calendar_url)).json()["end_date"] != "2026-01-11"

    with user:
        state.undo("feed_a")
    await user.should_see("(Expired)", retries=20)
    assert (await user.http_client.get(calendar_url)).json()["end_date"] == "2026-01-11"

    map_version = state.feed_a.spatial_version
    with user:
        state.record_change(
            "feed_a", "stops.txt", "Moved", state.feed_a.tables["stops.txt"].assign(stop_lat="34.5"), silent_editor=True
        )
    assert state.feed_a.spatial_version == map_version + 1
