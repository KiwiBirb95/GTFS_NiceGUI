import time

import pandas as pd

from gtfs_app.guardrails import IDLE_TIMEOUT_SEC, evict_idle_sessions
from gtfs_app.state import AppState


def idle_session(loaded: bool, idle_for: float) -> AppState:
    state = AppState()
    if loaded:
        state.feed_a.tables = {"agency.txt": pd.DataFrame({"agency_id": ["1"]})}
    state.last_active = time.monotonic() - idle_for
    return state


def test_open_tab_stays_registered_however_long_it_is_idle():
    state = idle_session(loaded=False, idle_for=IDLE_TIMEOUT_SEC * 10)
    sessions = {state.session_id: state}
    evict_idle_sessions(sessions)
    assert sessions == {state.session_id: state}


def test_eviction_clears_feeds_and_tells_the_page():
    state = idle_session(loaded=True, idle_for=IDLE_TIMEOUT_SEC + 1)
    events = []
    state.subscribe(lambda *args: events.append(args))
    assert evict_idle_sessions({state.session_id: state})["expired_cleared"] == 1
    assert not state.has_loaded_feeds()
    assert events == [("feeds_evicted", "idle")]


def test_one_failing_page_does_not_stop_the_others():
    broken = idle_session(loaded=True, idle_for=IDLE_TIMEOUT_SEC + 1)
    other = idle_session(loaded=True, idle_for=IDLE_TIMEOUT_SEC + 1)

    def fail(*_):
        raise RuntimeError("page is gone")

    broken.subscribe(fail)
    evict_idle_sessions({broken.session_id: broken, other.session_id: other})
    assert not broken.has_loaded_feeds() and not other.has_loaded_feeds()


def test_active_session_is_left_alone():
    state = idle_session(loaded=True, idle_for=1)
    evict_idle_sessions({state.session_id: state})
    assert state.has_loaded_feeds()
