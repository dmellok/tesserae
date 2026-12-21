"""Rotation scheduler behaviour: ``compute_current_step`` math + the
Scheduler tick wiring (fires on step transitions only, respects DOW
filter, clears state on disable)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from app.scheduler import Scheduler, compute_current_step, compute_step_window
from app.state.rotation_model import Rotation, RotationStep
from app.state.rotation_store import RotationStore
from app.state.schedule_store import ScheduleStore


def _steps(*pairs: tuple[str, int]) -> list[RotationStep]:
    return [RotationStep(page_id=p, dwell_minutes=d) for p, d in pairs]


def _rot(
    *,
    id: str = "r",
    anchor: str = "00:00",
    days: list[int] | None = None,
    steps: list[RotationStep] | None = None,
    priority: int = 0,
) -> Rotation:
    return Rotation(
        id=id,
        name=id,
        anchor=anchor,
        days_of_week=days if days is not None else [0, 1, 2, 3, 4, 5, 6],
        steps=steps or _steps(("a", 30), ("b", 30)),
        priority=priority,
    )


# -- compute_current_step ----------------------------------------------


def test_step_zero_at_anchor() -> None:
    r = _rot(anchor="00:00", steps=_steps(("a", 30), ("b", 30)))
    # 2026-06-15 is a Monday; the rotation runs all week.
    now = datetime(2026, 6, 15, 0, 0, tzinfo=UTC)
    idx, step = compute_current_step(r, now, UTC)
    assert idx == 0
    assert step.page_id == "a"


def test_step_transitions_at_dwell_boundary() -> None:
    r = _rot(anchor="00:00", steps=_steps(("a", 30), ("b", 30)))
    now = datetime(2026, 6, 15, 0, 30, tzinfo=UTC)
    idx, step = compute_current_step(r, now, UTC)
    assert idx == 1
    assert step.page_id == "b"


def test_cycle_wraps_to_step_zero_after_full_cycle() -> None:
    r = _rot(anchor="00:00", steps=_steps(("a", 30), ("b", 30)))
    now = datetime(2026, 6, 15, 1, 0, tzinfo=UTC)  # 60 min from anchor
    idx, step = compute_current_step(r, now, UTC)
    assert idx == 0
    assert step.page_id == "a"


def test_uneven_steps_pick_correct_bucket() -> None:
    """Three steps with different dwells; sample within the middle one."""
    r = _rot(steps=_steps(("a", 15), ("b", 45), ("c", 30)))
    # At anchor + 30 min, we're inside step "b" (15..60 min window).
    now = datetime(2026, 6, 15, 0, 30, tzinfo=UTC)
    idx, step = compute_current_step(r, now, UTC)
    assert idx == 1
    assert step.page_id == "b"


def test_before_anchor_returns_none() -> None:
    """A rotation anchored at 09:00 returns None when wall clock is 08:30."""
    r = _rot(anchor="09:00", steps=_steps(("a", 60), ("b", 60)))
    now = datetime(2026, 6, 15, 8, 30, tzinfo=UTC)
    assert compute_current_step(r, now, UTC) is None


def test_outside_days_of_week_returns_none() -> None:
    """Monday-only rotation, tested on Tuesday."""
    r = _rot(days=[0], steps=_steps(("a", 30), ("b", 30)))  # Monday only
    now = datetime(2026, 6, 16, 12, 0, tzinfo=UTC)  # Tuesday
    assert compute_current_step(r, now, UTC) is None


def test_anchor_reseeds_each_local_day() -> None:
    """Day 2 at the anchor should pick step 0, regardless of how long
    a cycle is. Cycle is 90 min; day 1 anchor + 90 min lands at step 0,
    but day 2 at anchor should ALSO be step 0 (not whichever step the
    continuous mod would land us on)."""
    r = _rot(anchor="00:00", steps=_steps(("a", 30), ("b", 60)))  # 90-min cycle
    day_one = datetime(2026, 6, 15, 0, 0, tzinfo=UTC)
    day_two = datetime(2026, 6, 16, 0, 0, tzinfo=UTC)
    idx_d1, _ = compute_current_step(r, day_one, UTC)
    idx_d2, _ = compute_current_step(r, day_two, UTC)
    assert idx_d1 == 0
    assert idx_d2 == 0  # re-anchors at midnight, doesn't carry remainder


def test_end_at_returns_none_past_window() -> None:
    """Rotation runs 09:00 to 17:00. At 17:30, it's no longer active."""
    r = Rotation(
        id="r",
        name="r",
        anchor="09:00",
        end_at="17:00",
        steps=_steps(("a", 30), ("b", 30)),
    )
    now = datetime(2026, 6, 15, 17, 30, tzinfo=UTC)
    assert compute_current_step(r, now, UTC) is None


def test_end_at_active_just_before_window_end() -> None:
    """One minute before end_at, the rotation is still active."""
    r = Rotation(
        id="r",
        name="r",
        anchor="09:00",
        end_at="17:00",
        steps=_steps(("a", 30), ("b", 30)),
    )
    now = datetime(2026, 6, 15, 16, 59, tzinfo=UTC)
    assert compute_current_step(r, now, UTC) is not None


def test_end_at_none_means_until_midnight() -> None:
    """Default behaviour (no end_at): cycle continues to end of day."""
    r = Rotation(id="r", name="r", anchor="09:00", steps=_steps(("a", 30), ("b", 30)))
    late = datetime(2026, 6, 15, 23, 59, tzinfo=UTC)
    assert compute_current_step(r, late, UTC) is not None


def test_end_at_wrap_around_window() -> None:
    """end_at < anchor means a window that wraps midnight, e.g.
    22:00 to 06:00. Active at 23:00 and 02:00, inactive at 12:00."""
    r = Rotation(
        id="r",
        name="r",
        anchor="22:00",
        end_at="06:00",
        steps=_steps(("a", 60), ("b", 60)),
    )
    assert compute_current_step(r, datetime(2026, 6, 15, 23, 0, tzinfo=UTC), UTC) is not None
    assert compute_current_step(r, datetime(2026, 6, 16, 2, 0, tzinfo=UTC), UTC) is not None
    assert compute_current_step(r, datetime(2026, 6, 15, 12, 0, tzinfo=UTC), UTC) is None


def test_end_at_equal_to_anchor_still_runs_until_midnight() -> None:
    """A saved rotation whose end equals its anchor has always run from the
    anchor to midnight. Overnight windows must not turn that into never."""
    r = Rotation(
        id="r",
        name="r",
        anchor="09:00",
        end_at="09:00",
        steps=_steps(("a", 60), ("b", 60)),
    )
    assert compute_current_step(r, datetime(2026, 6, 15, 8, 59, tzinfo=UTC), UTC) is None
    for hour, page in ((9, "a"), (10, "b"), (23, "a")):
        got = compute_current_step(r, datetime(2026, 6, 15, hour, 30, tzinfo=UTC), UTC)
        assert got is not None and got[1].page_id == page
    assert compute_current_step(r, datetime(2026, 6, 16, 0, 30, tzinfo=UTC), UTC) is None


@pytest.mark.parametrize("end_at", [None, "17:00"])
def test_a_window_inside_one_day_is_untouched_by_overnight_windows(end_at: str | None) -> None:
    """No end, or an end after the anchor: dormant before the anchor, running
    from it, and stopped at the end (or midnight), exactly as before."""
    r = Rotation(
        id="r", name="r", anchor="09:00", end_at=end_at, steps=_steps(("a", 60), ("b", 60))
    )
    assert compute_current_step(r, datetime(2026, 6, 15, 0, 30, tzinfo=UTC), UTC) is None
    assert compute_current_step(r, datetime(2026, 6, 15, 8, 59, tzinfo=UTC), UTC) is None
    got = compute_current_step(r, datetime(2026, 6, 15, 10, 30, tzinfo=UTC), UTC)
    assert got is not None and got[1].page_id == "b"
    late = compute_current_step(r, datetime(2026, 6, 15, 17, 0, tzinfo=UTC), UTC)
    assert (late is None) == (end_at is not None)


def test_overnight_window_keeps_running_through_a_clock_change() -> None:
    """A 22:00 to 06:00 run across the night the clocks go back (Berlin,
    25 October 2026, 03:00 becomes 02:00): it is running on both passes of
    the repeated hour and stops at 06:00."""
    tz = ZoneInfo("Europe/Berlin")
    r = Rotation(
        id="r", name="r", anchor="22:00", end_at="06:00", steps=_steps(("a", 60), ("b", 60))
    )
    first_pass = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    second_pass = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET
    assert compute_current_step(r, first_pass, tz) is not None
    assert compute_current_step(r, second_pass, tz) is not None
    assert compute_current_step(r, datetime(2026, 10, 25, 4, 59, tzinfo=UTC), tz) is not None
    assert compute_current_step(r, datetime(2026, 10, 25, 5, 0, tzinfo=UTC), tz) is None  # 06:00


def test_timezone_aware_anchor() -> None:
    """``anchor='09:00'`` is the local 9am; at 09:30 local we're 30 min
    in, so step 1 on a 30/30 split."""
    tz = ZoneInfo("Europe/London")
    r = _rot(anchor="09:00", steps=_steps(("a", 30), ("b", 30)))
    # 09:30 BST = 08:30 UTC (June, DST active).
    now_utc = datetime(2026, 6, 15, 8, 30, tzinfo=UTC)
    idx, _ = compute_current_step(r, now_utc, tz)
    assert idx == 1


# -- Scheduler tick wiring ---------------------------------------------


@pytest.fixture
def wiring(tmp_path: Path):
    """Returns (scheduler, push_manager_stub, rotation_store)."""
    schedule_store = ScheduleStore(tmp_path / "schedules.json")
    rotation_store = RotationStore(tmp_path / "rotations.json")
    push_manager = MagicMock()
    push_manager.push.return_value = MagicMock(
        status="sent", error=None, duration_s=0.01, event_id="evt"
    )
    scheduler = Scheduler(
        store=schedule_store,
        rotation_store=rotation_store,
        push_manager=lambda: push_manager,
        page_exists=lambda _pid: True,  # tests use fake page_ids
        # The times below are UTC; without a zone the scheduler reads the
        # host's, so these passed only on a host that runs in UTC.
        timezone_provider=lambda: UTC,
    )
    return scheduler, push_manager, rotation_store


def test_first_tick_fires_current_step(wiring) -> None:
    """A freshly enabled rotation fires its current step on the first
    observation, not on the next transition (otherwise users see the
    rotation 'do nothing' for up to a full step dwell)."""
    scheduler, push, store = wiring
    store.upsert(_rot(steps=_steps(("a", 30), ("b", 30))))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    push.push.assert_called_once()
    args, kwargs = push.push.call_args
    assert args[0] == "a"
    assert kwargs["source"] == "rotation"


def test_subsequent_ticks_within_same_step_do_not_re_fire(wiring) -> None:
    scheduler, push, store = wiring
    store.upsert(_rot(steps=_steps(("a", 30), ("b", 30))))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 5, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 20, tzinfo=UTC))
    assert push.push.call_count == 1


def test_step_transition_fires(wiring) -> None:
    scheduler, push, store = wiring
    store.upsert(_rot(steps=_steps(("a", 30), ("b", 30))))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 30, tzinfo=UTC))
    assert push.push.call_count == 2
    assert push.push.call_args.args[0] == "b"


def test_disable_clears_last_step_so_reenable_fires_fresh(wiring) -> None:
    """Disable + re-enable should fire the current step immediately,
    not wait for the next transition."""
    scheduler, push, store = wiring
    r = _rot(steps=_steps(("a", 30), ("b", 30)))
    store.upsert(r)
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    assert push.push.call_count == 1
    # Disable
    store.upsert(r.model_copy(update={"enabled": False}))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 5, tzinfo=UTC))
    assert push.push.call_count == 1  # disabled doesn't fire
    # Re-enable and tick again - should fire current step even though
    # it's the same one that fired pre-disable.
    store.upsert(r.model_copy(update={"enabled": True}))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 10, tzinfo=UTC))
    assert push.push.call_count == 2


def test_outside_days_of_week_skips_tick(wiring) -> None:
    scheduler, push, store = wiring
    store.upsert(_rot(days=[0], steps=_steps(("a", 30), ("b", 30))))  # Monday only
    # 2026-06-16 is Tuesday.
    scheduler._tick_once(datetime(2026, 6, 16, 12, 0, tzinfo=UTC))
    push.push.assert_not_called()


def test_quiet_result_still_bumps_last_step(wiring) -> None:
    """A quiet-hours push counts as 'we tried' so the next tick within
    the same step doesn't re-attempt."""
    scheduler, push, store = wiring
    push.push.return_value = MagicMock(status="quiet", error=None, duration_s=0.0, event_id="evt")
    store.upsert(_rot(steps=_steps(("a", 30), ("b", 30))))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 5, tzinfo=UTC))
    assert push.push.call_count == 1


def test_no_change_result_still_bumps_last_step(wiring) -> None:
    """A no_change push counts as 'we tried' too: the panel already shows
    this step's frame, so the work is done.

    Without this, the step never recorded itself as last fired, so every
    tick inside its dwell re-fired it and paid a full render only to
    rediscover the same digest. A rotation whose content is stable
    (a single-step 'keep this fresh' cycle is the common case) therefore
    re-rendered on every tick instead of once per dwell.
    """
    scheduler, push, store = wiring
    push.push.return_value = MagicMock(
        status="no_change", error=None, duration_s=0.0, event_id="evt"
    )
    store.upsert(_rot(steps=_steps(("a", 30), ("b", 30))))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 5, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 20, tzinfo=UTC))
    assert push.push.call_count == 1


# -- Manual play step / anchor override --------------------------------


def test_force_step_jumps_to_requested_step(wiring) -> None:
    """force_step(rotation, idx=2) re-anchors the cycle so step 2 is
    "now" — compute_step_state on the same instant reports idx 2 with
    a fresh dwell window."""
    scheduler, _push, store = wiring
    r = _rot(steps=_steps(("a", 30), ("b", 30), ("c", 30), ("d", 30)))
    store.upsert(r)
    # Without override at 00:00 we're on step 0.
    now = datetime(2026, 6, 15, 0, 0, tzinfo=UTC)
    state0 = scheduler.compute_step_state(r, now)
    assert state0 is not None and state0.step_index == 0
    # Force step 2 at 00:00.
    forced = scheduler.force_step(r, 2, now)
    assert forced is not None
    assert forced.step_index == 2
    assert forced.forced_at is not None
    # Step 2's window starts at now and runs 30 minutes.
    assert forced.step_started_at == now
    assert (forced.next_transition_at - forced.step_started_at).total_seconds() == 30 * 60


def test_force_step_clears_last_step_so_tick_fires(wiring) -> None:
    """After force_step, the very next scheduler tick must fire the
    requested step even if that step's index matches the previously
    fired one (e.g. user clicks the same step they're already on as
    a 're-push' shortcut)."""
    scheduler, push, store = wiring
    r = _rot(steps=_steps(("a", 30), ("b", 30)))
    store.upsert(r)
    # Initial tick fires step 0.
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    assert push.push.call_count == 1
    # Force step 0 again at the same wall-clock; tick fires again.
    scheduler.force_step(r, 0, datetime(2026, 6, 15, 0, 1, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 1, tzinfo=UTC))
    assert push.push.call_count == 2


def test_force_step_continues_cycle_from_there(wiring) -> None:
    """After force_step(idx=1), step 2 should fire after step 1's dwell
    elapses — proving the cycle 'continues from here' rather than
    snapping back to the deterministic schedule on the next tick."""
    scheduler, push, store = wiring
    r = _rot(steps=_steps(("a", 30), ("b", 30), ("c", 30)))
    store.upsert(r)
    # Force step 1 at 00:00. Step 1 fires now.
    scheduler.force_step(r, 1, datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    args, _ = push.push.call_args
    assert args[0] == "b"  # step 1's page
    # 29 minutes in: still step 1, no fresh push.
    scheduler._tick_once(datetime(2026, 6, 15, 0, 29, tzinfo=UTC))
    assert push.push.call_count == 1
    # 30 minutes in: step transitions to step 2 (page "c") — would
    # have been step 0 if we'd followed the anchor-deterministic
    # schedule.
    scheduler._tick_once(datetime(2026, 6, 15, 0, 30, tzinfo=UTC))
    assert push.push.call_count == 2
    args, _ = push.push.call_args
    assert args[0] == "c"


def test_force_step_invalid_index_raises(wiring) -> None:
    scheduler, _push, store = wiring
    r = _rot(steps=_steps(("a", 30), ("b", 30)))
    store.upsert(r)
    with pytest.raises(IndexError):
        scheduler.force_step(r, 5, datetime(2026, 6, 15, 0, 0, tzinfo=UTC))


def test_clear_anchor_override_resets_to_deterministic(wiring) -> None:
    """Disabling or deleting a rotation drops the override so a later
    re-enable resumes its anchor-deterministic schedule.

    Uses an explicit UTC tz provider on the scheduler so the assertion
    isn't sensitive to the host's local timezone (the fixture's default
    of host-local would lose this guarantee on hosts where UTC 00:00
    isn't aligned with the rotation's anchor)."""
    scheduler, _push, store = wiring
    scheduler._tz_provider = lambda: UTC
    r = _rot(steps=_steps(("a", 30), ("b", 30), ("c", 30)))
    store.upsert(r)
    scheduler.force_step(r, 2, datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    forced = scheduler.compute_step_state(r, datetime(2026, 6, 15, 0, 1, tzinfo=UTC))
    assert forced is not None and forced.step_index == 2
    scheduler.clear_anchor_override(r.id)
    cleared = scheduler.compute_step_state(r, datetime(2026, 6, 15, 0, 1, tzinfo=UTC))
    assert cleared is not None
    assert cleared.step_index == 0  # back to anchor-deterministic
    assert cleared.forced_at is None


def test_override_garbage_collected_when_next_anchor_catches_up(wiring) -> None:
    """A force_step set on Monday at 12:00 must NOT bleed into
    Tuesday — once the next daily anchor passes, the override is
    silently dropped and the deterministic schedule resumes."""
    scheduler, _push, store = wiring
    scheduler._tz_provider = lambda: UTC
    # 4 steps of 15min each = 1h cycle, anchored 09:00 daily.
    r = _rot(
        anchor="09:00",
        steps=_steps(("a", 15), ("b", 15), ("c", 15), ("d", 15)),
    )
    store.upsert(r)
    # Monday 12:00 UTC, force step 3.
    monday_noon = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    scheduler.force_step(r, 3, monday_noon)
    on_monday = scheduler.compute_step_state(r, monday_noon)
    assert on_monday is not None and on_monday.forced_at is not None
    # Tuesday 09:30 UTC: the daily anchor has rolled over. State must
    # reflect deterministic position (30 min past anchor = step 2).
    tuesday_morning = datetime(2026, 6, 16, 9, 30, tzinfo=UTC)
    on_tuesday = scheduler.compute_step_state(r, tuesday_morning)
    assert on_tuesday is not None
    assert on_tuesday.forced_at is None
    assert on_tuesday.step_index == 2
    # And the override map is empty (GC'd).
    assert r.id not in scheduler._rotation_force_state


# -- Smart sync (issue #10) on rotations -------------------------------


class _FakeTelemetry:
    """Same shape as the test_scheduler.py stand-in: per-device
    ``predicted_next_wake_at`` + ``is_trusted`` flags without spinning
    up the real persisted telemetry store."""

    def __init__(self, entries: dict[str, dict] | None = None) -> None:
        self._entries = entries or {}

    def get(self, device_id: str):
        raw = self._entries.get(device_id)
        if raw is None:
            return None

        class _E:
            predicted_next_wake_at = raw.get("predicted_next_wake_at")
            is_trusted = bool(raw.get("is_trusted", False))
            always_on = bool(raw.get("always_on", False))

        return _E()


def _smart_wiring(tmp_path: Path, *, device_ids, telemetry):
    schedule_store = ScheduleStore(tmp_path / "schedules.json")
    rotation_store = RotationStore(tmp_path / "rotations.json")
    push_manager = MagicMock()
    push_manager.push.return_value = MagicMock(
        status="sent", error=None, duration_s=0.01, event_id="evt"
    )
    scheduler = Scheduler(
        store=schedule_store,
        rotation_store=rotation_store,
        push_manager=lambda: push_manager,
        page_exists=lambda _pid: True,
        device_ids_for_page=lambda page_id: device_ids.get(page_id, []),
        device_telemetry=telemetry,
        timezone_provider=lambda: UTC,
    )
    return scheduler, push_manager, rotation_store


def test_rotation_smart_sync_off_fires_on_transition(tmp_path: Path) -> None:
    """``smart_sync=False`` (default): step transitions fire immediately
    regardless of telemetry, matching pre-issue-#10 behaviour."""
    scheduler, push, store = _smart_wiring(
        tmp_path,
        device_ids={"a": ["esp"], "b": ["esp"]},
        telemetry=_FakeTelemetry({"esp": {"is_trusted": True, "predicted_next_wake_at": 9e9}}),
    )
    store.upsert(_rot(steps=_steps(("a", 30), ("b", 30))))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 30, tzinfo=UTC))
    assert push.push.call_count == 2


def test_rotation_smart_sync_no_devices_falls_back(tmp_path: Path) -> None:
    """Smart-sync ON but page has no bound devices: rotation still
    transitions naturally (otherwise an orphan rotation would never
    fire)."""
    scheduler, push, store = _smart_wiring(
        tmp_path, device_ids={"a": [], "b": []}, telemetry=_FakeTelemetry()
    )
    r = _rot(steps=_steps(("a", 30), ("b", 30))).model_copy(update={"smart_sync": True})
    store.upsert(r)
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 30, tzinfo=UTC))
    assert push.push.call_count == 2


def test_rotation_smart_sync_warming_up_falls_back(tmp_path: Path) -> None:
    """Devices bound but none trusted yet: keep firing on natural
    transitions so the panel still updates during warm-up."""
    scheduler, push, store = _smart_wiring(
        tmp_path,
        device_ids={"a": ["esp"], "b": ["esp"]},
        telemetry=_FakeTelemetry({"esp": {"is_trusted": False, "predicted_next_wake_at": 9e9}}),
    )
    r = _rot(steps=_steps(("a", 30), ("b", 30))).model_copy(update={"smart_sync": True})
    store.upsert(r)
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 30, tzinfo=UTC))
    assert push.push.call_count == 2


def test_rotation_smart_sync_holds_outside_lead_window(tmp_path: Path) -> None:
    """Wake is 10 min away with a 10s lead: smart-sync holds the
    rotation entirely. Mirrors the schedule gate, no special-case
    'always fire first observation' carve-out, the panel keeps showing
    whatever it last got until the lead window opens."""
    now = datetime(2026, 6, 15, 0, 0, tzinfo=UTC)
    # Wake well past both tick moments below so the gate stays closed
    # on each one (if the prediction were earlier than a later tick,
    # the gate falls through to fire as a "stale prediction, ship the
    # freshest frame anyway" safety net).
    far_future = now.timestamp() + 3600
    scheduler, push, store = _smart_wiring(
        tmp_path,
        device_ids={"a": ["esp"], "b": ["esp"]},
        telemetry=_FakeTelemetry(
            {"esp": {"is_trusted": True, "predicted_next_wake_at": far_future}}
        ),
    )
    r = _rot(steps=_steps(("a", 30), ("b", 30))).model_copy(
        update={"smart_sync": True, "smart_sync_lead_s": 10}
    )
    store.upsert(r)
    scheduler._tick_once(now)
    scheduler._tick_once(datetime(2026, 6, 15, 0, 30, tzinfo=UTC))
    assert push.push.call_count == 0


def test_rotation_smart_sync_fires_inside_lead_window(tmp_path: Path) -> None:
    """Wake is 5s away, lead is 10s: fire now with whichever step is
    current at this moment so the fresh frame is sitting in the broker
    when the panel wakes."""
    now = datetime(2026, 6, 15, 0, 0, tzinfo=UTC)
    near_wake = now.timestamp() + 5
    scheduler, push, store = _smart_wiring(
        tmp_path,
        device_ids={"a": ["esp"], "b": ["esp"]},
        telemetry=_FakeTelemetry(
            {"esp": {"is_trusted": True, "predicted_next_wake_at": near_wake}}
        ),
    )
    r = _rot(steps=_steps(("a", 30), ("b", 30))).model_copy(
        update={"smart_sync": True, "smart_sync_lead_s": 10}
    )
    store.upsert(r)
    scheduler._tick_once(now)
    assert push.push.call_count == 1
    assert push.push.call_args.args[0] == "a"


def test_rotation_smart_sync_skips_intermediate_steps(tmp_path: Path) -> None:
    """Long wake interval crosses multiple step boundaries: the only
    fire that happens is the one inside the lead window, with whatever
    step is current at fire-time. Intermediate steps the panel slept
    through are silently skipped, matching what it would have rendered
    on wake anyway."""
    # 4 steps of 15 min each, 1h cycle. Device wake is at 00:50, lead
    # 10s. Tick at 00:00 (step 0), 00:15 (step 1), 00:30 (step 2),
    # 00:45 (step 3) all held; tick at 00:49:55 inside lead window
    # fires step 3 ("d"). Steps a/b/c never render.
    r = _rot(
        anchor="00:00",
        steps=_steps(("a", 15), ("b", 15), ("c", 15), ("d", 15)),
    ).model_copy(update={"smart_sync": True, "smart_sync_lead_s": 10})

    wake_at = datetime(2026, 6, 15, 0, 50, tzinfo=UTC).timestamp()
    scheduler, push, store = _smart_wiring(
        tmp_path,
        device_ids={"a": ["esp"], "b": ["esp"], "c": ["esp"], "d": ["esp"]},
        telemetry=_FakeTelemetry({"esp": {"is_trusted": True, "predicted_next_wake_at": wake_at}}),
    )
    store.upsert(r)
    scheduler._tick_once(datetime(2026, 6, 15, 0, 0, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 15, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 30, tzinfo=UTC))
    scheduler._tick_once(datetime(2026, 6, 15, 0, 45, tzinfo=UTC))
    assert push.push.call_count == 0
    scheduler._tick_once(datetime(2026, 6, 15, 0, 49, 55, tzinfo=UTC))
    assert push.push.call_count == 1
    assert push.push.call_args.args[0] == "d"


def test_rotation_smart_sync_lead_narrower_than_tick_still_fires(tmp_path: Path) -> None:
    """Regression: a trusted panel on a 5-minute wake grid, a 15-minute
    dwell, the default 10 s lead and the 30 s tick. The lead window is
    narrower than the tick period and 300 s is a multiple of 30 s, so the
    ticks keep the same phase relative to every wake; with this phase none
    of them lands inside the window. The gate must open on the last tick
    before the window instead of waiting for a tick inside it, otherwise
    the rotation never advances while the card says it is playing."""
    base = datetime(2026, 6, 15, 0, 0, tzinfo=UTC).timestamp()
    entries = {"esp": {"is_trusted": True, "predicted_next_wake_at": base + 300}}
    scheduler, push, store = _smart_wiring(
        tmp_path,
        device_ids={"a": ["esp"], "b": ["esp"]},
        telemetry=_FakeTelemetry(entries),
    )
    r = _rot(anchor="00:00", steps=_steps(("a", 15), ("b", 15))).model_copy(
        update={"smart_sync": True, "smart_sync_lead_s": 10}
    )
    store.upsert(r)

    fires: list[tuple[str, float]] = []
    predicted = base + 300
    t = base + 7  # tick phase 7 s past the grid: outside every 10 s window
    while t < base + 20 * 60:
        # The panel checks in ~3 s after each wake and the prediction
        # rolls forward to the next grid point.
        while t >= predicted + 3:
            predicted += 300
        entries["esp"]["predicted_next_wake_at"] = predicted
        before = push.push.call_count
        scheduler._tick_once(datetime.fromtimestamp(t, UTC))
        if push.push.call_count > before:
            fires.append((push.push.call_args.args[0], t))
        t += 30

    assert [page for page, _ in fires] == ["a", "b"]
    # Step "b" is due at 00:15, the moment the panel wakes, so it goes out
    # on the last tick before that wake and the panel collects it then
    # (not the 00:20 wake, and never held past that one).
    _, fired_b = fires[1]
    assert base + 14 * 60 <= fired_b < base + 15 * 60


def test_rotation_smart_sync_hold_is_visible(tmp_path: Path) -> None:
    """A due step held by smart sync records a held status with the reason,
    so the card shows a pill instead of "playing" with nothing happening."""
    now = datetime(2026, 6, 15, 0, 0, tzinfo=UTC)
    scheduler, push, store = _smart_wiring(
        tmp_path,
        device_ids={"a": ["esp"], "b": ["esp"]},
        telemetry=_FakeTelemetry(
            {"esp": {"is_trusted": True, "predicted_next_wake_at": now.timestamp() + 3600}}
        ),
    )
    r = _rot(steps=_steps(("a", 30), ("b", 30))).model_copy(
        update={"smart_sync": True, "smart_sync_lead_s": 10}
    )
    store.upsert(r)
    scheduler._tick_once(now)
    assert push.push.call_count == 0
    assert scheduler._rotation_last_status[r.id] == "held"
    assert "smart sync" in (scheduler._rotation_last_reason[r.id] or "")


# -- rejoin pass (discussion #140: paged-away devices come back) -----------


def _rejoin_harness(tmp_path: Path):
    from app.state.device_rotation_state_model import DeviceRotationState
    from app.state.device_rotation_state_store import DeviceRotationStateStore

    schedule_store = ScheduleStore(tmp_path / "sched.json")
    rotation_store = RotationStore(tmp_path / "rot.json")
    state_store = DeviceRotationStateStore(tmp_path / "state.json")
    push_manager = MagicMock()
    push_manager.push.return_value = MagicMock(
        status="sent", error=None, duration_s=0.1, event_id=None
    )
    scheduler = Scheduler(
        store=schedule_store,
        rotation_store=rotation_store,
        rotation_state_store=state_store,
        push_manager=lambda: push_manager,
        page_exists=lambda _pid: True,
        timezone_provider=lambda: UTC,
    )
    rotation_store.upsert(_rot(id="r1", steps=_steps(("home", 60), ("away", 60))))
    return scheduler, push_manager, state_store, DeviceRotationState


def test_lapsed_override_rejoins_device_to_current_step(tmp_path: Path) -> None:
    scheduler, push_manager, state_store, State = _rejoin_harness(tmp_path)
    # Monday 00:10 -> computed step 0 ("home"). Device paged to step 1
    # by button; its hold lapsed ten minutes ago.
    now = datetime(2026, 6, 15, 0, 10, tzinfo=UTC)
    state_store.upsert(
        State(
            device_id="panel",
            rotation_id="r1",
            step_index=1,
            override_until=datetime(2026, 6, 15, 0, 0, tzinfo=UTC),
        )
    )
    scheduler._maybe_rejoin_rotations(now)
    push_manager.push.assert_called_once()
    args, kwargs = push_manager.push.call_args
    assert args[0] == "home"
    assert kwargs["device_ids"] == {"panel"}
    fresh = state_store.get("panel")
    assert fresh.override_until is None and fresh.step_index == 0


def test_unlapsed_override_is_left_alone(tmp_path: Path) -> None:
    scheduler, push_manager, state_store, State = _rejoin_harness(tmp_path)
    now = datetime(2026, 6, 15, 0, 10, tzinfo=UTC)
    state_store.upsert(
        State(
            device_id="panel",
            rotation_id="r1",
            step_index=1,
            override_until=datetime(2026, 6, 15, 23, 0, tzinfo=UTC),
        )
    )
    scheduler._maybe_rejoin_rotations(now)
    push_manager.push.assert_not_called()
    assert state_store.get("panel").override_until is not None


def test_lapsed_override_on_current_step_clears_without_push(tmp_path: Path) -> None:
    scheduler, push_manager, state_store, State = _rejoin_harness(tmp_path)
    now = datetime(2026, 6, 15, 0, 10, tzinfo=UTC)  # computed step 0
    state_store.upsert(
        State(
            device_id="panel",
            rotation_id="r1",
            step_index=0,
            override_until=datetime(2026, 6, 15, 0, 0, tzinfo=UTC),
        )
    )
    scheduler._maybe_rejoin_rotations(now)
    push_manager.push.assert_not_called()
    assert state_store.get("panel").override_until is None


def test_failed_rejoin_push_retries_next_tick(tmp_path: Path) -> None:
    scheduler, push_manager, state_store, State = _rejoin_harness(tmp_path)
    push_manager.push.return_value = MagicMock(
        status="failed", error="boom", duration_s=0.1, event_id=None
    )
    now = datetime(2026, 6, 15, 0, 10, tzinfo=UTC)
    state_store.upsert(
        State(
            device_id="panel",
            rotation_id="r1",
            step_index=1,
            override_until=datetime(2026, 6, 15, 0, 0, tzinfo=UTC),
        )
    )
    scheduler._maybe_rejoin_rotations(now)
    # Hold stays set (still lapsed), so the next tick retries.
    assert state_store.get("panel").override_until is not None
    scheduler._maybe_rejoin_rotations(now)
    assert push_manager.push.call_count == 2


# -- self-refire + hold exclusion (discussion #140) -------------------------


def _selffire_harness(tmp_path: Path, *, dwells=None, device_ids_for_page=None):
    from app.state.device_rotation_state_model import DeviceRotationState
    from app.state.device_rotation_state_store import DeviceRotationStateStore

    schedule_store = ScheduleStore(tmp_path / "sched.json")
    rotation_store = RotationStore(tmp_path / "rot.json")
    state_store = DeviceRotationStateStore(tmp_path / "state.json")
    push_manager = MagicMock()
    push_manager.push.return_value = MagicMock(
        status="sent", error=None, duration_s=0.1, event_id=None
    )
    scheduler = Scheduler(
        store=schedule_store,
        rotation_store=rotation_store,
        rotation_state_store=state_store,
        push_manager=lambda: push_manager,
        page_exists=lambda _pid: True,
        timezone_provider=lambda: UTC,
        device_ids_for_page=device_ids_for_page,
    )
    rotation_store.upsert(_rot(id="r1", steps=_steps(*(dwells or [("home", 5)]))))
    return scheduler, push_manager, state_store, DeviceRotationState


def test_single_step_rotation_refires_every_dwell_window(tmp_path: Path) -> None:
    """A rotation rotates onto itself: a one-step rotation with a
    5-minute dwell re-renders its page every 5 minutes, no extra knob.
    min_hold (default 5m) does NOT gate self-fires."""
    scheduler, push_manager, _s, _S = _selffire_harness(tmp_path, dwells=[("home", 5)])
    t0 = datetime(2026, 6, 15, 0, 1, tzinfo=UTC)  # window [00:00, 00:05)

    due = scheduler.find_due_rotations(t0)
    assert [(r.id, i) for r, i in due] == [("r1", 0)]
    scheduler._fire_rotation(*due[0], t0)
    assert push_manager.push.call_count == 1

    # Same dwell window: nothing due.
    assert scheduler.find_due_rotations(datetime(2026, 6, 15, 0, 4, tzinfo=UTC)) == []

    # Next window [00:05, 00:10): due again, same step index.
    t1 = datetime(2026, 6, 15, 0, 6, tzinfo=UTC)
    due1 = scheduler.find_due_rotations(t1)
    assert [(r.id, i) for r, i in due1] == [("r1", 0)]
    scheduler._fire_rotation(*due1[0], t1)
    assert push_manager.push.call_count == 2


def test_multi_step_transitions_still_respect_min_hold(tmp_path: Path) -> None:
    """Index changes WITHIN one dwell window keep the flap guard: that's
    a condition oscillating, which is what min-hold exists for."""
    scheduler, _push_manager, _s, _S = _selffire_harness(tmp_path, dwells=[("a", 2), ("b", 2)])
    # Fire step 1 at 00:01, inside step 0's window [00:00, 00:02).
    scheduler._fire_rotation(
        scheduler._rotation_store.all()[0], 1, datetime(2026, 6, 15, 0, 1, tzinfo=UTC)
    )
    # Still inside that window, the computed step is 0 again: an index
    # change with no boundary crossed, so min_hold (5m default) gates it.
    assert scheduler.find_due_rotations(datetime(2026, 6, 15, 0, 1, 30, tzinfo=UTC)) == []


def test_min_hold_resumes_on_a_boundary_not_mid_window(tmp_path: Path) -> None:
    """After a fire that was not on the grid the rotation carries on at the
    dwell boundaries. It used to fire the moment the hold lapsed, which
    re-anchored the gate to that off-grid moment; with the 5/5 default
    pairing of dwell and min-hold, one off-grid fire (Fire now on a lineup
    the clock had not sent yet) re-paced the rotation permanently and it
    ran out of phase with the anchor the Lineups card predicts from (#167)."""
    scheduler, _push_manager, _s, _S = _selffire_harness(tmp_path, dwells=[("a", 5), ("b", 5)])
    # Off-grid first fire, with no window on record: Fire now at 12:23.
    scheduler._fire_rotation(
        scheduler._rotation_store.all()[0], 0, datetime(2026, 6, 15, 12, 23, tzinfo=UTC)
    )
    fires = []
    now = datetime(2026, 6, 15, 12, 23, 30, tzinfo=UTC)
    end = datetime(2026, 6, 15, 12, 46, tzinfo=UTC)
    while now < end:
        for rot, idx in scheduler.find_due_rotations(now):
            fires.append(now.strftime("%H:%M"))
            scheduler._fire_rotation(rot, idx, now)
        now += timedelta(seconds=30)
    # The fire belongs to the window it landed in, [12:20, 12:25), so the
    # 12:25 boundary clears the hold and the rotation is on the anchor grid
    # from there. Measured from the click instead, 12:25 was inside the hold
    # and dropped, which passed B over: A stayed up until 12:35 (#632).
    # Before #167 this ran 12:28 / 12:33 / 12:38, permanently off the card.
    assert fires == ["12:25", "12:30", "12:35", "12:40", "12:45"]


def test_a_hold_longer_than_the_dwell_still_shows_every_step(tmp_path: Path) -> None:
    """Three-minute steps under the default five-minute hold, through the
    tick (#632). A step shorter than the hold takes the hold as its length,
    so the steps go in turn, five minutes each. Gating three-minute windows
    instead showed only the first of two steps, and the first and third of
    four."""

    def sends(names: list[str], minutes: int) -> list[tuple[str, str]]:
        scheduler, push_manager, _s, _S = _selffire_harness(
            tmp_path, dwells=[(name, 3) for name in names]
        )
        out: list[tuple[str, str]] = []
        now = datetime(2026, 6, 15, 0, 0, 7, tzinfo=UTC)
        end = now + timedelta(minutes=minutes)
        while now < end:
            push_manager.push.reset_mock()
            scheduler._tick_once(now)
            for call in push_manager.push.call_args_list:
                out.append((now.strftime("%H:%M"), call[0][0]))
            now += timedelta(seconds=30)
        return out

    assert sends(["a", "b"], 16) == [
        ("00:00", "a"),
        ("00:05", "b"),
        ("00:10", "a"),
        ("00:15", "b"),
    ]
    assert sends(["a", "b", "c", "d"], 21) == [
        ("00:00", "a"),
        ("00:05", "b"),
        ("00:10", "c"),
        ("00:15", "d"),
        ("00:20", "a"),
    ]


def test_the_grid_is_laid_out_from_the_longer_of_dwell_and_hold() -> None:
    """``compute_step_window`` is the one place the grid comes from."""
    rot = _rot(steps=_steps(("a", 3), ("b", 8), ("c", 3))).model_copy(
        update={"min_hold_minutes": 5}
    )
    assert [rot.step_minutes(i) for i in range(3)] == [5, 8, 5]
    assert rot.paced_cycle_minutes == 18 and rot.cycle_minutes == 14

    def at(minute: int) -> tuple[int, int]:
        state = compute_step_window(rot, datetime(2026, 6, 15, 0, minute, tzinfo=UTC), UTC)
        assert state is not None
        return state.step_index, state.next_transition_at.minute

    assert [at(m) for m in (0, 4, 5, 12, 13, 17, 18)] == [
        (0, 5), (0, 5), (1, 13), (1, 13), (2, 18), (2, 18), (0, 23),
    ]  # fmt: skip
    # Priority mode and a single step keep the dwell: nothing is taken in turn.
    assert rot.model_copy(update={"mode": "priority"}).step_minutes(0) == 3
    assert _rot(steps=_steps(("a", 3))).step_minutes(0) == 3
    # A manual play of step c starts it at the click; a then follows after
    # c's paced length.
    forced = (datetime(2026, 6, 15, 0, 1, tzinfo=UTC), 2)
    state = compute_step_window(rot, datetime(2026, 6, 15, 0, 2, tzinfo=UTC), UTC, forced=forced)
    assert state is not None and state.step_index == 2 and state.next_transition_at.minute == 6


def test_fire_excludes_manually_held_devices(tmp_path: Path) -> None:
    """A held panel must not be yanked back by the rotation's fires
    (acute now that self-fires happen every dwell window). Other bound
    panels still get the push."""
    scheduler, push_manager, state_store, State = _selffire_harness(
        tmp_path,
        dwells=[("home", 5)],
        device_ids_for_page=lambda _pid: ["panel_a", "panel_b"],
    )
    now = datetime(2026, 6, 15, 0, 1, tzinfo=UTC)
    state_store.upsert(
        State(
            device_id="panel_a",
            rotation_id="r1",
            step_index=0,
            override_until=datetime(2026, 6, 15, 23, 0, tzinfo=UTC),
        )
    )
    rot = scheduler._rotation_store.all()[0]
    scheduler._fire_rotation(rot, 0, now)
    push_manager.push.assert_called_once()
    assert push_manager.push.call_args.kwargs["device_ids"] == {"panel_b"}


def test_fire_skips_push_when_every_device_is_held(tmp_path: Path) -> None:
    scheduler, push_manager, state_store, State = _selffire_harness(
        tmp_path,
        dwells=[("home", 5)],
        device_ids_for_page=lambda _pid: ["panel_a"],
    )
    now = datetime(2026, 6, 15, 0, 1, tzinfo=UTC)
    state_store.upsert(
        State(
            device_id="panel_a",
            rotation_id="r1",
            step_index=0,
            override_until=datetime(2026, 6, 15, 23, 0, tzinfo=UTC),
        )
    )
    rot = scheduler._rotation_store.all()[0]
    result = scheduler._fire_rotation(rot, 0, now)
    push_manager.push.assert_not_called()
    assert result.status == "held"
    assert result.error == "all devices manually held"


def test_bypass_holds_pushes_to_held_devices_and_clears_hold(tmp_path: Path) -> None:
    """The Play / Fire-now buttons are explicit user intent: they fire
    through a button/touch hold instead of being blocked by it, and a
    successful push drops the hold so the rejoin pass doesn't later
    yank the panel off the page the user just asked for."""
    scheduler, push_manager, state_store, State = _selffire_harness(
        tmp_path,
        dwells=[("home", 5)],
        device_ids_for_page=lambda _pid: ["panel_a", "panel_b"],
    )
    now = datetime(2026, 6, 15, 0, 1, tzinfo=UTC)
    state_store.upsert(
        State(
            device_id="panel_a",
            rotation_id="r1",
            step_index=2,
            override_until=datetime(2026, 6, 15, 23, 0, tzinfo=UTC),
        )
    )
    rot = scheduler._rotation_store.all()[0]
    result = scheduler._fire_rotation(rot, 0, now, bypass_holds=True)
    assert result.status == "sent"
    # No device filter: held panels are included in the fire.
    push_manager.push.assert_called_once()
    assert "device_ids" not in push_manager.push.call_args.kwargs
    # Hold cleared, state re-pointed at the played step.
    assert state_store.get("panel_a").override_until is None
    assert state_store.get("panel_a").step_index == 0


def test_bypass_holds_keeps_hold_when_push_fails(tmp_path: Path) -> None:
    scheduler, push_manager, state_store, State = _selffire_harness(
        tmp_path,
        dwells=[("home", 5)],
        device_ids_for_page=lambda _pid: ["panel_a"],
    )
    push_manager.push.return_value = MagicMock(
        status="failed", error="boom", duration_s=0.1, event_id=None
    )
    now = datetime(2026, 6, 15, 0, 1, tzinfo=UTC)
    hold_until = datetime(2026, 6, 15, 23, 0, tzinfo=UTC)
    state_store.upsert(
        State(
            device_id="panel_a",
            rotation_id="r1",
            step_index=0,
            override_until=hold_until,
        )
    )
    rot = scheduler._rotation_store.all()[0]
    result = scheduler._fire_rotation(rot, 0, now, bypass_holds=True)
    assert result.status == "failed"
    assert state_store.get("panel_a").override_until == hold_until


def test_store_strips_withdrawn_refresh_minutes_key(tmp_path: Path) -> None:
    """Rotations saved during v0.190.0's brief refresh_minutes window
    still load (the strict model would otherwise reject the extra key
    and the rotation would silently vanish)."""
    import json as _json

    store = RotationStore(tmp_path / "rot.json")
    store.upsert(_rot(id="legacy"))
    raw = _json.loads((tmp_path / "rot.json").read_text())
    # Simulate a 0.190.0 save.
    (tmp_path / "rot.json").write_text(_json.dumps([{**raw[0], "refresh_minutes": 5}]))
    loaded = RotationStore(tmp_path / "rot.json").all()
    assert [r.id for r in loaded] == ["legacy"]


@pytest.mark.parametrize(
    "day,hour,minute,index",
    [
        (18, 23, 0, 1),
        (19, 0, 30, 1),
        (19, 3, 58, 1),
        (19, 3, 59, None),
        (19, 4, 0, None),
        (18, 0, 30, None),
        (20, 0, 30, None),
    ],
)
def test_overnight_rotation_belongs_to_its_start_weekday(
    day: int, hour: int, minute: int, index: int | None
) -> None:
    rotation = Rotation(
        id="night",
        name="Night",
        anchor="08:30",
        end_at="03:59",
        days_of_week=[3],
        steps=_steps(("a", 30), ("b", 60)),
    )
    result = compute_current_step(rotation, datetime(2026, 6, day, hour, minute, tzinfo=UTC), UTC)
    assert (result[0] if result else None) == index


def test_manual_step_override_survives_midnight_in_overnight_window(
    wiring: tuple[Scheduler, MagicMock, RotationStore],
) -> None:
    scheduler, _, _ = wiring
    rotation = Rotation(
        id="night",
        name="Night",
        anchor="08:30",
        end_at="03:59",
        days_of_week=[3, 4],
        steps=_steps(("a", 30), ("b", 60)),
    )
    clicked = datetime(2026, 6, 18, 23, 50, tzinfo=UTC)
    state = scheduler.force_step(rotation, 1, clicked)
    assert state is not None and state.step_index == 1
    state = scheduler.compute_step_state(rotation, datetime(2026, 6, 19, 0, 30, tzinfo=UTC))
    assert state is not None and state.step_index == 1 and state.forced_at == clicked
    state = scheduler.force_step(rotation, 0, datetime(2026, 6, 19, 0, 40, tzinfo=UTC))
    assert state is not None and state.step_index == 0
    assert scheduler.compute_step_state(rotation, datetime(2026, 6, 19, 4, 0, tzinfo=UTC)) is None
    state = scheduler.compute_step_state(rotation, datetime(2026, 6, 19, 8, 30, tzinfo=UTC))
    assert state is not None and state.step_index == 0 and state.forced_at is None
