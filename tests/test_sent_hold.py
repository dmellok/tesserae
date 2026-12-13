"""A hold on something sent by hand (#663): the scheduler's side.

A send can ask for the picture to stay (``hold_minutes`` on the webhook
routes, "Hold for" on the Send page). It is the hold a button press sets,
``DeviceRotationState.override_until``, marked as coming from a send: lineup
steps, home returns and other dashboards' refreshes skip the display while it
lasts, the rejoin pass brings the display back when it lapses, and Play or
``release_hold`` end it early. For a display that had not collected the frame
yet, the hold is counted again from the moment it does."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.lineup_authoring import build_lineup
from app.push import PushResult
from app.scheduler import Scheduler
from app.send_hold import HOLD_MAX_MINUTES, HoldError, parse_hold_minutes
from app.state.deck_model import Deck, DeckPage
from app.state.deck_nav_store import DeckNavStore
from app.state.deck_store import DeckStore
from app.state.device_rotation_state_model import DeviceRotationState
from app.state.device_rotation_state_store import DeviceRotationStateStore
from app.state.legacy_projections import RotationProjection
from app.state.page_store import PageStore
from app.state.schedule_store import ScheduleStore

DAY = datetime(2026, 6, 15, tzinfo=UTC)


def at(hh: int, mm: int, ss: int = 0) -> datetime:
    return DAY.replace(hour=hh, minute=mm, second=ss)


@dataclass
class RecPush:
    """Records every push, and plays the push manager's record of which
    frame each display was sent and which one it has collected."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    latest: dict[str, dict[str, Any]] = field(default_factory=dict)
    served: dict[str, dict[str, Any]] = field(default_factory=dict)

    def push(self, page_id: str, **kw: Any) -> PushResult:
        self.calls.append({"page_id": page_id, **kw})
        return PushResult(status="sent", page_id=page_id)

    def promote_deck_page(self, _device_id: str, _page_id: str, **_kw: object) -> bool:
        return False

    def device_in_quiet_hours(self, _device_id: str) -> bool:
        return False

    def latest_render_for(self, device_id: str) -> dict[str, Any] | None:
        return self.latest.get(device_id)

    def last_served_render_for(self, device_id: str) -> dict[str, Any] | None:
        return self.served.get(device_id)

    def to(self) -> list[tuple[str, frozenset[str] | None]]:
        out = []
        for c in self.calls:
            ids = c.get("device_ids")
            out.append((c["page_id"], frozenset(ids) if ids is not None else None))
        return out


@dataclass
class Rig:
    sched: Scheduler
    push: RecPush
    decks: DeckStore
    nav: DeckNavStore
    states: DeviceRotationStateStore


def _rig(tmp_path: Path) -> Rig:
    decks = DeckStore(tmp_path / "decks.json")
    nav = DeckNavStore(tmp_path / "nav.json")
    states = DeviceRotationStateStore(tmp_path / "state.json")
    push = RecPush()
    sched = Scheduler(
        store=ScheduleStore(tmp_path / "schedules.json"),
        rotation_store=RotationProjection(decks),
        rotation_state_store=states,
        deck_store=decks,
        deck_nav_store=nav,
        page_store=PageStore(tmp_path / "pages.json"),
        push_manager=lambda: push,
        page_exists=lambda _pid: True,
        timezone_provider=lambda: UTC,
        device_ids_for_page=lambda _pid: [],
    )
    return Rig(sched, push, decks, nav, states)


def _cycle(devices: list[str], **kw: Any) -> Deck:
    """A lineup that steps a, b, a, b every 30 minutes from midnight."""
    base: dict[str, Any] = dict(
        id="cycle",
        name="Cycle",
        device_ids=devices,
        advance="timer",
        advance_interval_minutes=30,
        advance_anchor="00:00",
        advance_min_hold_minutes=0,
        pages=[DeckPage(page_id="a"), DeckPage(page_id="b")],
    )
    base.update(kw)
    return Deck(**base)


# ---------- the value a caller sends ----------


@pytest.mark.parametrize(
    ("raw", "minutes"),
    [(None, None), ("", None), ("  ", None), (1, 1), ("90", 90), (" 15 ", 15), (30.0, 30)],
)
def test_hold_minutes_reads_what_callers_send(raw: object, minutes: int | None) -> None:
    assert parse_hold_minutes(raw) == minutes
    assert parse_hold_minutes(HOLD_MAX_MINUTES) == HOLD_MAX_MINUTES


@pytest.mark.parametrize(
    "raw", [0, -5, HOLD_MAX_MINUTES + 1, "0", "abc", "1.5", 1.5, "-3", True, [30], "٣٠"]
)
def test_hold_minutes_refuses_anything_else_and_says_what_is_allowed(raw: object) -> None:
    # Refused, not clamped: 20000 must not quietly become seven days.
    with pytest.raises(HoldError) as err:
        parse_hold_minutes(raw)
    assert "1 to 10080" in str(err.value)


# ---------- a held display and its lineup ----------


def test_a_sent_hold_keeps_lineup_steps_off_the_display_then_it_rejoins(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame", "hall"]))
    rig.sched._tick_once(at(0, 0))
    rig.push.calls.clear()

    # Someone sends a picture to the frame at 00:10 and asks for 45 minutes.
    until = rig.sched.hold_sent("frame", 45, now=at(0, 10))
    assert until == at(0, 55)
    state = rig.states.get("frame")
    assert state.override_until == at(0, 55)
    assert state.rotation_id == "cycle" and state.step_index == 0
    assert state.live_sent_hold() is not None

    # The 00:30 step goes to the other display only.
    rig.sched._tick_once(at(0, 30))
    assert rig.push.to() == [("b", frozenset({"hall"}))]
    rig.push.calls.clear()

    # The hold ran out at 00:55: the frame gets the lineup's current page.
    rig.sched._tick_once(at(0, 55, 30))
    assert rig.push.to() == [("b", frozenset({"frame"}))]
    state = rig.states.get("frame")
    assert state.override_until is None and state.sent_hold is None
    assert state.step_index == 1
    rig.push.calls.clear()

    # And from there it steps with the lineup again.
    rig.sched._tick_once(at(1, 0))
    assert sorted(rig.push.to()) == [("a", frozenset({"frame"})), ("a", frozenset({"hall"}))]


def test_the_lineup_page_comes_back_even_when_the_step_never_moved(tmp_path: Path) -> None:
    # A button's hold that lapses on the lineup's current step pushes
    # nothing: the display already shows it. After a send it shows the sent
    # picture instead, so the page must be pushed back.
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.sched._tick_once(at(0, 0))
    rig.push.calls.clear()
    rig.sched.hold_sent("frame", 10, now=at(0, 5))
    rig.sched._tick_once(at(0, 16))  # still step a
    assert rig.push.to() == [("a", frozenset({"frame"}))]
    assert rig.states.get("frame").override_until is None


def test_a_sent_hold_keeps_every_lineup_off_the_display(tmp_path: Path) -> None:
    # The display is in two lineups; the hold records one of them, and the
    # other must not paint over the picture either.
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.decks.upsert(_cycle(["frame"], id="other", name="Other", pages=[DeckPage(page_id="x")]))
    rig.sched.hold_sent("frame", 120, now=at(0, 0))
    for minute in (0, 30):
        rig.sched._tick_once(at(0, minute))
    assert rig.push.calls == []


def test_play_releases_a_sent_hold(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.sched._device_ids_for_page = lambda _pid: ["frame"]
    rig.sched.hold_sent("frame", 600, now=at(0, 1))
    rotation = next(r for r in rig.sched._cycle_records() if r.id == "cycle")

    result = rig.sched._fire_rotation(rotation, 1, at(0, 2), bypass_holds=True)

    assert result.status == "sent"
    state = rig.states.get("frame")
    assert state.override_until is None and state.sent_hold is None
    assert state.step_index == 1
    # Nothing is left for the rejoin pass to undo later.
    rig.push.calls.clear()
    rig.sched._maybe_rejoin_rotations(at(10, 2))
    assert rig.push.calls == []


def test_release_hold_ends_it_and_the_display_rejoins_on_the_next_tick(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.sched._tick_once(at(0, 0))
    rig.push.calls.clear()
    rig.sched.hold_sent("frame", 600, now=at(0, 1))

    assert rig.sched.release_hold("frame", now=at(0, 5)) is True
    assert rig.sched._held_device_ids("cycle", at(0, 5, 1)) == set()

    rig.sched._tick_once(at(0, 5, 30))
    assert rig.push.to() == [("a", frozenset({"frame"}))]
    assert rig.states.get("frame").override_until is None
    # Nothing left to release.
    assert rig.sched.release_hold("frame", now=at(0, 6)) is False
    assert rig.sched.release_hold("never_seen", now=at(0, 6)) is False


def test_release_hold_ends_a_button_hold_too(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.states.upsert(
        DeviceRotationState(
            device_id="frame", rotation_id="cycle", step_index=1, override_until=at(5, 0)
        )
    )
    assert rig.sched.release_hold("frame", now=at(0, 5)) is True
    rig.sched._tick_once(at(0, 5, 30))
    # Paged to b by the button, back to the lineup's a.
    assert ("a", frozenset({"frame"})) in rig.push.to()
    assert rig.states.get("frame").override_until is None


def test_a_send_without_a_hold_drops_a_sent_hold_but_not_a_buttons(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame", "hall"]))
    rig.sched.hold_sent("frame", 60, now=at(0, 1))
    rig.states.upsert(
        DeviceRotationState(
            device_id="hall", rotation_id="cycle", step_index=1, override_until=at(5, 0)
        )
    )
    assert rig.sched.clear_sent_hold("frame") is True
    assert rig.sched.clear_sent_hold("hall") is False
    assert rig.states.get("frame").override_until is None
    assert rig.states.get("hall").override_until == at(5, 0)
    # Dropped, not lapsed: the picture stays until the lineup's next step,
    # so nothing is pushed back in the meantime.
    rig.sched._maybe_rejoin_rotations(at(0, 2))
    assert rig.push.calls == []


def test_a_newer_send_takes_the_new_hold(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.sched.hold_sent("frame", 600, now=at(0, 1))
    rig.sched.hold_sent("frame", 5, now=at(0, 2))
    state = rig.states.get("frame")
    assert state.override_until == at(0, 7)
    assert state.live_sent_hold().minutes == 5


def test_a_button_press_takes_the_hold_over_from_a_send(tmp_path: Path) -> None:
    # The press writes its own ``override_until`` and knows nothing of sends.
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.sched.hold_sent("frame", 600, now=at(0, 1))
    rig.states.patch("frame", {"override_until": at(0, 20), "step_index": 0})
    state = rig.states.get("frame")
    assert state.live_sent_hold() is None
    assert rig.sched._sent_held(at(0, 2)) == {}
    # It is a plain button hold now: on the current step it lapses quietly.
    rig.sched._maybe_rejoin_rotations(at(0, 21))
    assert rig.push.calls == []


def test_a_display_in_no_lineup_is_held_and_the_hold_is_tidied_away(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    assert rig.sched.hold_sent("solo", 10, now=at(0, 0)) == at(0, 10)
    assert rig.states.get("solo").rotation_id is None
    rig.sched._tick_once(at(0, 11))
    assert rig.push.calls == []
    state = rig.states.get("solo")
    assert state.override_until is None and state.sent_hold is None


def test_lineup_device_ids_names_the_displays_a_hold_means_something_for(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame", "hall"]))
    rig.decks.upsert(_cycle(["attic"], id="off", name="Off", enabled=False))
    assert rig.sched.lineup_device_ids() == {"frame", "hall"}


def _fresh(devices: list[str]) -> Deck:
    """An interval lineup, the wizard's "Keep one dashboard fresh" every 30
    minutes, built the way the wizard builds it."""
    return build_lineup(
        intent="interval",
        lineup_id="fresh",
        name="Fresh",
        page_ids=["dash"],
        device_ids=devices,
        interval_minutes=30,
    )


def test_a_sent_hold_keeps_a_keep_fresh_lineup_off_the_display(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_fresh(["frame", "hall"]))
    rig.sched._tick_once(at(0, 0))
    rig.push.calls.clear()

    rig.sched.hold_sent("frame", 45, now=at(0, 5))
    rig.sched._tick_once(at(0, 30))
    assert rig.push.to() == [("dash", frozenset({"hall"}))]
    rig.push.calls.clear()

    # The hold ended at 00:50; the next refresh reaches the frame again.
    rig.sched._tick_once(at(1, 0))
    assert rig.push.to() == [("dash", frozenset({"frame", "hall"}))]


def test_a_keep_fresh_lineup_held_on_every_display_waits_for_its_next_slot(
    tmp_path: Path,
) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_fresh(["frame"]))
    rig.sched._tick_once(at(0, 0))
    rig.push.calls.clear()

    rig.sched.hold_sent("frame", 240, now=at(0, 5))
    for minute in (10, 30, 31, 59):
        rig.sched._tick_once(at(0, minute))
    assert rig.push.calls == []

    # The hold ended at 04:05; the slot after it refreshes the display.
    rig.sched._tick_once(at(4, 30))
    assert rig.push.to() == [("dash", frozenset({"frame"}))]


def test_lineup_device_ids_counts_a_keep_fresh_lineup(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_fresh(["kitchen"]))
    rig.decks.upsert(_cycle(["frame"]))
    assert rig.sched.lineup_device_ids() == {"kitchen", "frame"}


# ---------- home returns and refreshes ----------


def test_a_home_return_waits_for_a_sent_hold(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(
        Deck(
            id="nav",
            name="Nav",
            device_ids=["frame"],
            home_timeout_minutes=5,
            pages=[DeckPage(page_id="home"), DeckPage(page_id="detail")],
        )
    )
    rig.nav.set("frame", "nav", "detail")
    now = datetime.now(UTC)
    rig.sched.hold_sent("frame", 30, now=now)
    rig.sched._maybe_return_decks_home(now + timedelta(minutes=10))
    assert rig.push.calls == []
    assert rig.nav.current_page("frame", "nav") == "detail"
    rig.sched._maybe_return_decks_home(now + timedelta(minutes=31))
    assert rig.push.to() == [("home", frozenset({"frame"}))]


def test_only_the_sent_dashboard_refreshes_on_a_held_display(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.sched._tick_once(at(0, 0))  # the lineup's a is on the frame
    assert "frame" in rig.sched._devices_showing_pages(at(0, 1)).get("a", set())

    # A loose image: no dashboard is on the frame, so none refreshes there.
    rig.sched.hold_sent("frame", 60, now=at(0, 1))
    assert all("frame" not in d for d in rig.sched._devices_showing_pages(at(0, 2)).values())

    # A dashboard: that one keeps refreshing, the lineup's page does not.
    rig.sched.hold_sent("frame", 60, now=at(0, 3), page_id="guests")
    showing = rig.sched._devices_showing_pages(at(0, 4))
    assert showing.get("guests") == {"frame"}
    assert "frame" not in showing.get("a", set())


# ---------- counted from the moment the display collects the frame ----------


def _waiting(rig: Rig, minutes: int, now: datetime) -> None:
    """A send whose frame ``new`` the sleeping display has not collected: it
    still holds ``old``."""
    rig.push.latest["frame"] = {"digest": "new"}
    rig.push.served["frame"] = {
        "digest": "old",
        "served_at": (now - timedelta(hours=3)).timestamp(),
    }
    rig.sched.hold_sent("frame", minutes, now=now, awaiting_digest="new")


def test_a_hold_is_counted_again_from_when_the_display_collects_the_frame(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    rig.sched._tick_once(at(0, 0))
    rig.push.calls.clear()
    _waiting(rig, 60, at(0, 10))
    assert rig.states.get("frame").override_until == at(1, 10)  # from the push

    # 01:10 comes and the display is still asleep: the hold is kept alive, so
    # the lineup does not replace a picture nobody has seen.
    for moment in (at(0, 30), at(1, 0), at(1, 10, 30), at(1, 30), at(2, 0)):
        rig.sched._tick_once(moment)
    assert rig.push.calls == []
    assert rig.states.get("frame").override_until > at(2, 0)

    # It wakes and collects the frame at 02:20: sixty minutes from then.
    rig.push.served["frame"] = {"digest": "new", "served_at": at(2, 20).timestamp()}
    rig.sched._tick_once(at(2, 20, 30))
    state = rig.states.get("frame")
    assert state.override_until == at(3, 20)
    assert state.live_sent_hold().awaiting_digest is None
    rig.sched._tick_once(at(3, 0))
    assert rig.push.calls == []

    rig.sched._tick_once(at(3, 20, 30))
    assert rig.push.to() == [("a", frozenset({"frame"}))]
    assert rig.states.get("frame").override_until is None


def test_a_display_that_collects_promptly_is_held_from_that_moment(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    _waiting(rig, 60, at(0, 10))
    rig.push.served["frame"] = {"digest": "new", "served_at": at(0, 12).timestamp()}
    rig.sched._tick_once(at(0, 12, 30))
    assert rig.states.get("frame").override_until == at(1, 12)


def test_the_wait_ends_when_something_else_replaces_the_frame(tmp_path: Path) -> None:
    # A schedule or a later send put another frame in the queue before the
    # display woke. The hold stops waiting and runs out as counted.
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    _waiting(rig, 60, at(0, 10))
    rig.push.latest["frame"] = {"digest": "something_else"}
    rig.sched._tick_once(at(0, 20))
    state = rig.states.get("frame")
    assert state.override_until == at(1, 10)
    assert state.live_sent_hold().awaiting_digest is None


def test_the_wait_for_a_display_that_never_wakes_is_bounded(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    _waiting(rig, 60, at(0, 10))
    much_later = at(0, 10) + timedelta(days=7, minutes=1)
    rig.sched._tick_once(much_later)
    # No longer waiting, and with the hold run out the display has rejoined.
    state = rig.states.get("frame")
    assert state.override_until is None and state.sent_hold is None
    assert rig.push.to()[-1][1] == frozenset({"frame"})


def test_manual_hold_for_device_reports_the_hold(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    rig.decks.upsert(_cycle(["frame"]))
    assert rig.sched.manual_hold_for_device("frame", at(0, 0)) is None
    rig.sched.hold_sent("frame", 30, now=at(0, 0))
    assert rig.sched.manual_hold_for_device("frame", at(0, 1)) == (at(0, 30), None, True)
    assert rig.sched.manual_hold_for_device("frame", at(0, 31)) is None
    _waiting(rig, 45, at(1, 0))
    assert rig.sched.manual_hold_for_device("frame", at(1, 1)) == (at(1, 45), 45, True)
