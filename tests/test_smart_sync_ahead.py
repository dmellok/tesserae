"""Smart sync sends a lineup's next step when the display it is aiming at
wakes just before the step's window opens.

A display that wakes on the clock checks in on the half hour, and a lineup
that changes on the half hour could only send once the window had opened.
The display collected the old dashboard, was called back about a minute
later for the new one, and so woke twice for every change.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.scheduler import SMART_SYNC_AHEAD_MAX_S, Scheduler
from app.state.deck_model import Deck, DeckPage
from app.state.deck_store import DeckStore
from app.state.schedule_store import ScheduleStore

DAY = datetime(2026, 6, 15, tzinfo=UTC)


def _at(hh: int, mm: int, ss: int = 0) -> datetime:
    return DAY.replace(hour=hh, minute=mm, second=ss)


def _deck(**kw) -> Deck:
    base = dict(
        id="d1",
        name="D",
        device_ids=["panel"],
        advance="timer",
        advance_interval_minutes=30,
        advance_anchor="00:00",
        advance_smart_sync=True,
        advance_smart_sync_lead_s=10,
        pages=[DeckPage(page_id="a"), DeckPage(page_id="b")],
    )
    base.update(kw)
    return Deck(**base)


@pytest.fixture
def wiring(tmp_path: Path):
    """A scheduler over one bound lineup, a push manager that records, and
    one trusted sleeping display whose predicted wake the test sets."""
    deck_store = DeckStore(tmp_path / "decks.json")
    push = MagicMock()
    push.push.return_value = MagicMock(status="sent", error=None, duration_s=0.01, event_id="e")
    push.promote_deck_page.return_value = False
    push.device_in_quiet_hours.return_value = False
    panel = SimpleNamespace(
        always_on=False, is_trusted=True, predicted_next_wake_at=None, last_wake_offset_s=0
    )
    scheduler = Scheduler(
        store=ScheduleStore(tmp_path / "s.json"),
        deck_store=deck_store,
        deck_nav_store=MagicMock(),
        push_manager=lambda: push,
        page_exists=lambda _pid: True,
        device_telemetry=SimpleNamespace(get=lambda _did: panel),
        timezone_provider=lambda: UTC,
    )
    return scheduler, push, deck_store, panel


def _sent(push: MagicMock) -> list[str]:
    pages = [call[0][0] for call in push.push.call_args_list]
    push.push.reset_mock()
    return pages


def test_the_next_step_goes_out_before_a_wake_that_lands_on_its_boundary(wiring) -> None:
    scheduler, push, store, panel = wiring
    store.upsert(_deck())
    # 09:00 to 09:30 is "a", 09:30 to 10:00 is "b". The display wakes ten
    # seconds before each half hour so that its check-in lands on it.
    panel.predicted_next_wake_at = _at(9, 29, 50).timestamp()

    scheduler._tick_once(_at(9, 29, 0))
    assert _sent(push) == []  # the wake is still too far off
    scheduler._tick_once(_at(9, 29, 30))
    assert _sent(push) == ["b"]  # the dashboard whose turn starts as it paints

    # The display checks in and is predicted for the next half hour.
    panel.predicted_next_wake_at = _at(9, 59, 50).timestamp()
    for when in (_at(9, 30, 0), _at(9, 30, 30), _at(9, 45, 0), _at(9, 59, 0)):
        scheduler._tick_once(when)
    assert _sent(push) == []  # the 09:30 window was served: nothing again in it
    scheduler._tick_once(_at(9, 59, 30))
    assert _sent(push) == ["a"]


def test_nothing_is_projected_for_a_window_that_was_sent_ahead(wiring) -> None:
    scheduler, push, store, panel = wiring
    store.upsert(_deck())
    panel.predicted_next_wake_at = _at(9, 29, 50).timestamp()
    scheduler._tick_once(_at(9, 29, 30))
    assert _sent(push) == ["b"]

    # What the display is told when it checks in, a moment before the
    # boundary and a moment after it: the next change is the one at 10:00,
    # so it is not called back for the dashboard it has just collected.
    for when in (_at(9, 29, 58), _at(9, 30, 3)):
        events = scheduler.upcoming_for_device("panel", now=when, hours=1)
        assert events, when
        assert events[0].scheduled_at == _at(10, 0), when
        assert events[0].dashboard_id == "a", when


def test_a_wake_in_the_middle_of_a_window_still_gets_that_windows_step(wiring) -> None:
    scheduler, push, store, panel = wiring
    store.upsert(_deck())
    panel.predicted_next_wake_at = _at(9, 15, 0).timestamp()
    scheduler._tick_once(_at(9, 14, 30))
    assert _sent(push) == ["a"]


def test_a_wake_further_ahead_of_the_boundary_than_the_ceiling_is_not_sent_ahead(wiring) -> None:
    scheduler, push, store, panel = wiring
    store.upsert(_deck())
    wake = _at(9, 30, 0) - timedelta(seconds=SMART_SYNC_AHEAD_MAX_S + 30)
    panel.predicted_next_wake_at = wake.timestamp()
    scheduler._tick_once(wake - timedelta(seconds=30))
    assert _sent(push) == ["a"]


def test_a_send_ahead_that_fails_leaves_the_window_due(wiring) -> None:
    scheduler, push, store, panel = wiring
    store.upsert(_deck())
    panel.predicted_next_wake_at = _at(9, 29, 50).timestamp()
    push.push.return_value = MagicMock(status="failed", error="boom", duration_s=0.01, event_id="e")
    scheduler._tick_once(_at(9, 29, 30))
    assert _sent(push) == ["b"]
    push.push.return_value = MagicMock(status="sent", error=None, duration_s=0.01, event_id="e")
    # The display woke and took the old frame; it is predicted for 09:59:50.
    panel.predicted_next_wake_at = _at(9, 59, 50).timestamp()
    events = scheduler.upcoming_for_device("panel", now=_at(9, 30, 3), hours=1)
    assert events and events[0].scheduled_at <= _at(9, 30, 3)  # still owed


def test_a_single_dashboard_lineup_refreshes_once_for_the_window(wiring) -> None:
    scheduler, push, store, panel = wiring
    store.upsert(_deck(pages=[DeckPage(page_id="a")]))
    panel.predicted_next_wake_at = _at(9, 29, 50).timestamp()
    scheduler._tick_once(_at(9, 29, 30))
    assert _sent(push) == ["a"]
    panel.predicted_next_wake_at = _at(9, 59, 50).timestamp()
    for when in (_at(9, 30, 0), _at(9, 30, 30), _at(9, 40, 0)):
        scheduler._tick_once(when)
    assert _sent(push) == []


def test_playing_a_step_by_hand_forgets_the_window_sent_ahead(wiring) -> None:
    scheduler, _push, store, panel = wiring
    store.upsert(_deck())
    panel.predicted_next_wake_at = _at(9, 29, 50).timestamp()
    scheduler._tick_once(_at(9, 29, 30))
    assert "d1" in scheduler._rotation_served_ahead
    rotation = next(r for r in scheduler._cycle_records() if r.id == "d1")
    scheduler.force_step(rotation, 0, _at(9, 29, 40))
    assert "d1" not in scheduler._rotation_served_ahead
