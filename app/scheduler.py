"""Background scheduler: the unified timed-content engine (#167 Phase 1).

Runs as a daemon thread (default tick 30 s). Each tick collects everything
due to fire, rotations (anchor-cycle step transitions), timer decks (the
same engine through an in-memory Rotation adapter), and schedules, into
ONE list sorted by (priority, kind, id) and fires it from the top. Each
display takes one frame per tick, so the highest-priority record wins the
panel; on a tie a schedule goes before a cycle, then the higher id.

While a lineup's window is open and it has something to show, lineups of a
lower priority leave its displays alone (``_screen_owners``). Lineups of the
same priority take turns, each kept up for its minimum hold.

Schedule gating, by type:
   * **interval**, respects the day-of-week mask AND the time-of-day window
     AND the per-schedule cooldown (last_fired + interval_minutes)
   * **daily**  , respects the day-of-week mask, fires once per local day
     once the wall-clock time passes ``fires_at``. The first_seen guard
     suppresses backfill: enabling a 07:00 daily schedule at 11:00 doesn't
     fire today's missed 07:00, the next fire is tomorrow at 07:00.

last_fired + first_seen live in memory only. A restart resets both, which
means a freshly-restarted Tesserae may fire an interval schedule "early"
once and may skip a daily schedule whose target already passed today.
Persisting them is the obvious upgrade if either becomes a problem.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta, tzinfo
from functools import partial
from time import monotonic
from time import time as _wall_clock_s
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import ValidationError

from app import background_loops
from app.plugin_loader import PluginRegistry
from app.push import DELIVERED_STATUSES, PushManager, PushResult
from app.scheduled_refresh import ScheduledPlacement, scheduled_placements
from app.scheduler_conditions import ConditionEvaluator
from app.state.deck_migration import deck_to_schedule
from app.state.deck_model import Deck
from app.state.deck_nav_store import navigation_locked
from app.state.deck_store import DeckStore
from app.state.device_rotation_state_model import DeviceRotationState, SentHold
from app.state.event_log import EventLog
from app.state.rotation_model import Rotation, RotationStep
from app.state.schedule_model import Schedule
from app.warm_ahead import WarmAhead, page_warm_ahead_s

if TYPE_CHECKING:  # pragma: no cover - import cycle: the projection reads us
    from app.device_upcoming import UpcomingEvent
    from app.quiet_hours import QuietHoursWindow

logger = logging.getLogger(__name__)

UPDATE_REFRESH_FAILURE_BACKOFF_SECONDS = 5 * 60
# How many ticks a bound lineup tries a window's send before letting the
# window go (see ``Scheduler._fire_cycle``).
_CYCLE_SEND_ATTEMPTS = 3

# Smart sync may send a lineup's next step before its window opens, when the
# display it is aiming at wakes this close ahead of the boundary. A display
# that wakes on the clock checks in on the boundary itself, a few seconds
# after it fetched, so a step that could only go once the window had opened
# was always one wake late: the display collected the old dashboard and was
# called back about a minute later for the new one. The ceiling matches the
# longest lead wake alignment subtracts (``wake_alignment.LEAD_MAX_S``).
SMART_SYNC_AHEAD_MAX_S = 120.0


class ScheduleSource(Protocol):
    """What the scheduler needs from a schedule store: the file-backed
    ScheduleStore and the #167 ScheduleProjection both satisfy this."""

    def all(self) -> list[Schedule]: ...

    def get(self, schedule_id: str) -> Schedule | None: ...


class RotationSource(Protocol):
    """What the scheduler needs from a rotation store: the file-backed
    RotationStore and the #167 RotationProjection both satisfy this."""

    def all(self) -> list[Rotation]: ...


# Returns the active tz or None for host-local. Resolved on every tick so
# a settings change applies without restarting the scheduler thread.
TimezoneProvider = Callable[[], tzinfo | None]


def _pause_active(until: object, now: datetime) -> bool:
    """Whether a stored pause timestamp is still in the future. A naive
    value (hand-edited state) is read as UTC; anything else isn't a pause."""
    if not isinstance(until, datetime):
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return now < until


# How long a hold set by a send waits for a sleeping display to collect the
# frame before it stops waiting and runs out. The same seven days that cap
# the hold itself, so a display that never comes back is not held for good.
_SENT_HOLD_MAX_WAIT = timedelta(days=7)


def _sent_hold(state: Any) -> SentHold | None:
    """The hold a send set on this display, while it is the hold in force
    (see :meth:`DeviceRotationState.live_sent_hold`). Tolerates the plain
    stand-ins tests use for a state record."""
    read = getattr(state, "live_sent_hold", None)
    return read() if callable(read) else None


def _store_patch(store: Any, device_id: str, fields: dict[str, Any]) -> None:
    """Write ``fields`` of one display's record, leaving every other field
    as stored. Falls back to a whole-record write for stores without
    ``patch`` (test fakes)."""
    patch = getattr(store, "patch", None)
    if callable(patch):
        patch(device_id, fields)
        return
    state = store.get(device_id) or DeviceRotationState(device_id=device_id)
    store.upsert(state.model_copy(update=fields))


def _local(now: datetime, tz: tzinfo | None) -> datetime:
    """Convert a UTC-aware datetime to the configured tz, falling back to
    the host's local clock when no tz is set."""
    if tz is None:
        return now.astimezone()
    return now.astimezone(tz)


def _matches_dow(schedule: Schedule, now: datetime, tz: tzinfo | None) -> bool:
    return _local(now, tz).weekday() in schedule.days_of_week


def _window_contains(start_raw: str | None, end_raw: str | None, current: time) -> bool:
    """Whether ``current`` falls inside the optional HH:MM window, with
    wrap-around semantics (22:00 -> 06:00 spans midnight). Shared by
    schedules' time-of-day window and interval-trigger decks."""
    if start_raw is None and end_raw is None:
        return True
    start = _parse_hhmm(start_raw) if start_raw else time(0, 0)
    end = _parse_hhmm(end_raw) if end_raw else time(23, 59, 59)
    if start <= end:
        return start <= current <= end
    # Wrap-around window (e.g. 22:00 -> 06:00).
    return current >= start or current <= end


def _matches_window(schedule: Schedule, now: datetime, tz: tzinfo | None) -> bool:
    return _window_contains(
        schedule.time_of_day_start, schedule.time_of_day_end, _local(now, tz).time()
    )


def _parse_hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def _daily_is_due(
    now: datetime,
    tz: tzinfo | None,
    fires_at: time,
    *,
    first_seen: float | None,
    last_fired: float | None,
) -> bool:
    """Shared once-per-local-day gate for Schedules and widget placements."""
    local_now = _local(now, tz)
    target_local = local_now.replace(
        hour=fires_at.hour,
        minute=fires_at.minute,
        second=0,
        microsecond=0,
    )
    target = target_local.astimezone(UTC)
    if now < target:
        return False
    # Suppress backfill when a schedule was first observed only after today's
    # target. This state is intentionally session-local, matching Schedules.
    if first_seen is None or first_seen > target.timestamp():
        return False
    if last_fired is None:
        return True
    last_dt = datetime.fromtimestamp(last_fired, tz=UTC)
    return _local(last_dt, tz).date() != local_now.date()


def compute_current_step(
    rotation: Rotation, now: datetime, tz: tzinfo | None
) -> tuple[int, RotationStep] | None:
    """Return the ``(step_index, step)`` whose dwell window contains
    ``now``. Thin wrapper kept for backwards compatibility; new code
    should use ``Scheduler.compute_current_step`` so that in-memory
    "play step N now" overrides are honoured. The override map lives
    on the Scheduler instance, so this free function only sees the
    deterministic anchor-based schedule."""
    state = _compute_step_state(rotation, now, tz, forced=None)
    if state is None:
        return None
    return state.step_index, rotation.steps[state.step_index]


def _deck_to_rotation(deck: Deck) -> Rotation | None:
    """Adapt a timer deck to an in-memory ``Rotation`` so it can ride the exact
    rotation step engine (day-of-week + anchor + end_at windows, per-page
    conditions, scheduled/priority mode, min-hold, smart-sync, priority). Returns
    None when the deck can't form a valid cycle (e.g. total dwell exceeds a week).
    Not persisted; rebuilt each tick."""
    steps = [
        RotationStep(
            page_id=p.page_id,
            dwell_minutes=p.effective_dwell_minutes(deck.advance_interval_minutes),
            conditions=list(p.conditions),
        )
        for p in deck.pages
    ]
    try:
        return Rotation(
            id=deck.id,
            name=deck.name,
            enabled=deck.enabled,
            device_ids=list(deck.device_ids),
            steps=steps,
            anchor=deck.advance_anchor,
            end_at=deck.advance_end_at,
            days_of_week=list(deck.advance_days_of_week),
            priority=deck.advance_priority,
            smart_sync=deck.advance_smart_sync,
            smart_sync_lead_s=deck.advance_smart_sync_lead_s,
            mode=deck.advance_mode,
            min_hold_minutes=deck.advance_min_hold_minutes,
        )
    except ValidationError:
        return None


# A display's catch-up after a per-display pause (or quiet hours) waits this long after an
# attempt that didn't reach the panel (a failed render) before trying again.
# Quiet hours don't count as an attempt: the catch-up just waits them out.
PAUSE_CATCHUP_RETRY_S = 300.0

# Why a lineup leaves a display alone, for the log and the lineup's status.
_MANUAL_HOLD = "manual hold"
_OUTRANKED = "a higher-priority lineup is running"
_MIN_HOLD = "another lineup's minimum hold"
_SERVED = "another lineup updated it at the same time"


def _all_held_reason(reasons: Iterable[str]) -> str:
    """One line for a lineup none of whose displays took its step."""
    found = set(reasons)
    if len(found) == 1 and found <= {_OUTRANKED, _MIN_HOLD, _SERVED}:
        return found.pop()
    return "all devices manually held"


@dataclass
class _PendingFire:
    """A daily / interval fire a display sat out while paused."""

    page_id: str
    deck_id: str | None  # the trigger lineup, to record the nav position
    fired_at: float
    priority: int
    expires_at: float  # end of the fire's local day: no "dinner" at breakfast


@dataclass
class _PauseCatchup:
    """What a display missed while paused, delivered once it's free.

    ``cycles``: its pause ended, so whatever cycle lineup / rotation reaches
    it now is due on it. ``fires``: schedule fires it missed, by record id.
    Kept until something actually reaches the panel (quiet hours and failed
    renders keep it), then dropped. In memory, like the scheduler's other
    bookkeeping: a restart keeps the cycle catch-up (the lapsed pause is on
    disk) but forgets missed schedule fires."""

    cycles: bool = False
    since: float = 0.0
    fires: dict[str, _PendingFire] = field(default_factory=dict)
    retry_after: float = 0.0
    # Its cycles were skipped by quiet hours rather than a pause: the display
    # gets a fresh frame when they end even if it is on the same page, the way
    # a keep-fresh lineup re-fires every dwell window.
    after_quiet: bool = False
    # Lineups that came due inside another lineup's minimum hold. The
    # catch-up waits for the hold and then prefers one of these.
    waited: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _Shown:
    """The cycle lineup step on a display, for its minimum hold against other
    lineups."""

    record_id: str
    priority: int
    until: float


@dataclass(frozen=True)
class StepState:
    """Resolved current-step state used by the scheduler tick and the
    rotations UI. ``forced_at`` is the wall-clock moment the user
    manually played a step; ``None`` means the regular daily anchor
    is in force."""

    step_index: int
    step_started_at: datetime
    next_transition_at: datetime
    cycle_position_minutes: float
    forced_at: datetime | None


def _compute_step_state(
    rotation: Rotation,
    now: datetime,
    tz: tzinfo | None,
    *,
    forced: tuple[datetime, int] | None,
) -> StepState | None:
    """Locate the active step + dwell-window edges, with optional
    manual override.

    Without override, this matches the original behaviour:
      * Wall-clock must satisfy day-of-week + anchor + end_at gates.
      * Position = (now - window_anchor) % cycle.

    With override (``forced = (clicked_at, step_index)``), we still
    apply the day-of-week + end_at gates, but the cycle anchor used
    for position math becomes ``clicked_at - prefix(step_index)`` so
    that the requested step starts at the moment of the click. The
    override stays in effect as long as the click landed inside
    the run's anchor window; the next day's anchor moment silently GCs
    it back to deterministic.
    """
    local_now = _local(now, tz)
    anchor_t = _parse_hhmm(rotation.anchor)
    window_anchor = local_now.replace(
        hour=anchor_t.hour, minute=anchor_t.minute, second=0, microsecond=0
    )
    end_t = _parse_hhmm(rotation.end_at) if rotation.end_at is not None else None
    # An end equal to the anchor is no end at all: such a rotation has always
    # run from its anchor to midnight, and saved ones must keep doing so.
    if end_t is not None and end_t != anchor_t:
        window_end = local_now.replace(
            hour=end_t.hour, minute=end_t.minute, second=0, microsecond=0
        )
        if end_t < anchor_t:
            if local_now < window_end:
                window_anchor -= timedelta(days=1)
            else:
                window_end += timedelta(days=1)
        if local_now >= window_end:
            return None
    if local_now < window_anchor or window_anchor.weekday() not in rotation.days_of_week:
        return None
    # The grid is laid out from each step's paced length: its dwell, or the
    # minimum hold where that is longer (``rotation_model.paced_minutes``).
    lengths = [rotation.step_minutes(i) for i in range(len(rotation.steps))]
    cycle = sum(lengths)
    if cycle <= 0:
        return None

    forced_at_local: datetime | None = None
    if forced is not None:
        forced_at, forced_idx = forced
        if 0 <= forced_idx < len(rotation.steps):
            forced_local = forced_at.astimezone(tz) if tz else forced_at.astimezone()
            # Override is valid while the click landed in this run's window
            # (>= the run's anchor) and isn't in the future.
            if window_anchor <= forced_local <= local_now:
                prefix = sum(lengths[:forced_idx])
                effective_anchor = forced_local - timedelta(minutes=prefix)
                forced_at_local = forced_local
            else:
                effective_anchor = window_anchor
        else:
            effective_anchor = window_anchor
    else:
        effective_anchor = window_anchor

    minutes_since_anchor = (local_now - effective_anchor).total_seconds() / 60.0
    position = minutes_since_anchor % cycle
    cumulative = 0.0
    for idx, length in enumerate(lengths):
        prev_cumulative = cumulative
        cumulative += length
        if position < cumulative:
            cycles_done = int(minutes_since_anchor // cycle)
            step_started_minutes = cycles_done * cycle + prev_cumulative
            step_started_at = effective_anchor + timedelta(minutes=step_started_minutes)
            next_transition_at = step_started_at + timedelta(minutes=length)
            return StepState(
                step_index=idx,
                step_started_at=step_started_at,
                next_transition_at=next_transition_at,
                cycle_position_minutes=position,
                forced_at=forced_at_local,
            )
    # Edge case: float math left position exactly at cycle. Roll
    # forward to the last step of the previous cycle.
    last_idx = len(rotation.steps) - 1
    cycles_done = int(minutes_since_anchor // cycle)
    step_started_minutes = cycles_done * cycle + (cycle - lengths[last_idx])
    step_started_at = effective_anchor + timedelta(minutes=step_started_minutes)
    return StepState(
        step_index=last_idx,
        step_started_at=step_started_at,
        next_transition_at=step_started_at + timedelta(minutes=lengths[last_idx]),
        cycle_position_minutes=position,
        forced_at=forced_at_local,
    )


def compute_step_window(
    rotation: Rotation,
    now: datetime,
    tz: tzinfo | None,
    *,
    forced: tuple[datetime, int] | None = None,
) -> StepState | None:
    """Public form of the dwell-window math, window edges included.

    ``compute_current_step`` answers "which step" and drops the window it
    came from, which is all the rotations UI needed. The device timeline
    (#232) walks the grid forward, so it needs the edges too, and replaying
    that arithmetic in a second module is how the two would drift apart.
    ``forced`` is a caller-held manual override, in the shape the
    scheduler's own state map stores.
    """
    return _compute_step_state(rotation, now, tz, forced=forced)


def _refresh_slot(at: datetime, refresh_minutes: int, tz: tzinfo | None = None) -> int:
    """Which ``refresh_minutes``-long slot of the wall clock in ``tz`` (the
    server's own zone when None) ``at`` falls in. A page refresh is due once per slot, so a 1-minute page
    renders once in every minute just after it starts, and a 15-minute page
    at :00, :15, :30 and :45, instead of ``refresh_minutes`` after its
    previous render finished, which crept by the render time each round."""
    period = refresh_minutes * 60
    offset = at.astimezone(tz).utcoffset()
    seconds = at.timestamp() + (offset.total_seconds() if offset else 0.0)
    return int(seconds // period)


class Scheduler:
    def __init__(
        self,
        *,
        store: ScheduleSource,
        push_manager: Callable[[], PushManager],
        event_log: EventLog | None = None,
        timezone_provider: TimezoneProvider | None = None,
        page_exists: Callable[[str], bool] | None = None,
        # Smart sync (issue #10) dependencies. Optional so existing
        # tests + bare construction keep working; production wires both.
        device_ids_for_page: Callable[[str], list[str]] | None = None,
        device_telemetry: Any = None,
        # Rotations (issue: dashboard rotation). Optional; None means
        # no rotation evaluation runs each tick. Production wires it.
        rotation_store: RotationSource | None = None,
        rotation_state_store: Any = None,
        deck_store: DeckStore | None = None,
        deck_nav_store: Any = None,
        page_store: Any = None,
        plugin_registry: Callable[[], PluginRegistry] | None = None,
        # Conditional schedules + rotation steps (v0.48). Optional; None
        # means every condition resolves to True (legacy behaviour) so
        # existing tests don't need updating. Production wires a real
        # evaluator backed by ha_core's state list + the app's tz +
        # settings.app lat/lon.
        condition_evaluator: ConditionEvaluator | None = None,
        ha_state_listener: Callable[[threading.Event], None] | None = None,
        tick_seconds: int = 30,
        paused_provider: Callable[[], bool] | None = None,
    ) -> None:
        """``push_manager`` is a zero-arg factory that resolves the
        currently-installed PushManager. We can't hold the instance because
        broker setting changes rebuild it, see app.main._rebuild_transport.
        Tests pass ``lambda: my_pm`` for a fixed instance.

        ``event_log`` is optional so unit tests can construct a Scheduler
        without a SQLite file. In production it's always wired.

        ``timezone_provider`` is a zero-arg callable resolving the active
        timezone (or None for host-local). Called on every tick so a
        settings change applies without restarting the scheduler thread.

        ``page_exists`` is a zero-arg-but-takes-page_id callable used to
        skip schedules whose target dashboard was deleted, so the History
        view doesn't fill up with 0.00s "page not found" rows once a
        minute. When ``None`` the scheduler is permissive (every schedule
        is dispatched and PushManager logs the miss itself), that matches
        existing tests, which don't care about staleness."""
        self._store = store
        self._rotation_store = rotation_store
        self._rotation_state_store = rotation_state_store
        self._deck_store = deck_store
        self._deck_nav_store = deck_nav_store
        self._page_store = page_store
        self._plugin_registry = plugin_registry
        # Global automation pause (Settings → App → Automation, or the HA
        # "Automation" switch). Read on every tick so a toggle applies
        # without restarting the thread; ``None`` means never paused.
        self._paused_provider = paused_provider
        # Page content-refresh bookkeeping: page_id -> POSIX timestamp of
        # the last refresh attempt that reached devices (discussion #140).
        self._page_last_refresh: dict[str, float] = {}
        # Placement schedule key -> first observed / last satisfied timestamps.
        # Keys include the configured time, so editing a schedule starts a new
        # observation window and cannot inherit today's prior completion.
        self._widget_schedule_first_seen: dict[str, float] = {}
        self._widget_schedule_last_fired: dict[str, float] = {}
        # (source, page_id) -> next retry timestamp after an actual delivery
        # failure. Quiet pages are preflighted without creating Events rows and
        # stay eligible every tick, so they fire immediately when quiet ends.
        self._page_update_retry_after: dict[tuple[str, str], float] = {}
        # deck_id -> last warm POSIX timestamp, so a deck's pages are re-warmed
        # (in the background, silently) at its refresh cadence. The lock keeps
        # warm passes from stacking when one runs longer than a tick.
        self._deck_last_warm: dict[str, float] = {}
        self._deck_warm_lock = threading.Lock()
        # Warm-ahead (``app.warm_ahead``): pages whose widgets ask to be run
        # ahead of a send are warmed before each projected fire and learn
        # how long they take.
        self._warm_ahead = WarmAhead(
            warm=lambda page_id: self._push_factory().warm_page(page_id),
            name=self._page_name,
            eligible=self._page_can_warm,
        )
        self._warm_ahead_lock = threading.Lock()
        # "<deck_id>:<device_id>" -> the page last pushed by timer advance, so we
        # push only at step transitions (a manual nav in "both" mode holds until
        # the next boundary, matching rotation behaviour).
        self._deck_last_advance: dict[str, str] = {}
        # Same key -> POSIX timestamp of that last advance, for the min-hold gate.
        self._deck_last_advance_at: dict[str, float] = {}
        # The dwell window a fire belonged to, which is what the min-hold
        # gate measures from for scheduled advances. See the gate for why
        # the fire's own timestamp is the wrong base there (#167).
        self._deck_last_advance_window: dict[str, float] = {}
        # (#167 decommission: interval / daily trigger decks ride the
        # schedule engine's _last_fired / _first_seen maps via
        # _timed_records, so they share the cooldown and backfill state
        # schedules always had.)
        self._push_factory = push_manager
        self._event_log = event_log
        self._tz_provider = timezone_provider or (lambda: None)
        self._page_exists = page_exists
        self._device_ids_for_page = device_ids_for_page
        self._device_telemetry = device_telemetry
        self._condition_evaluator = condition_evaluator
        self._tick = tick_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._watchdog_thread: threading.Thread | None = None
        # Liveness: monotonic start of the tick in progress (None between
        # ticks) and when the watchdog last warned about it. A blocked
        # tick thread otherwise looks exactly like an idle one, and the
        # log of an install whose panels stopped repainting is silent.
        self._tick_started_at: float | None = None
        self._stuck_warned_at: float | None = None
        # schedule_id -> last fired POSIX timestamp
        self._last_fired: dict[str, float] = {}
        # Per-display catch-ups after a per-display pause (device_id -> what
        # it missed); see ``_run_pause_catchups``.
        self._pause_catchups: dict[str, _PauseCatchup] = {}
        # device_id -> the priority that kept lower lineups off it last tick.
        self._screen_owner_last: dict[str, int] = {}
        # device_id -> the cycle step last put on it, for its minimum hold.
        self._shown_by: dict[str, _Shown] = {}
        # Displays the running fire pass has already sent to, or None.
        self._pass_served: set[str] | None = None
        # schedule_id -> first observed POSIX timestamp. Cleared when a
        # schedule gets disabled or removed, so re-enable starts a fresh
        # window. Used to suppress daily backfill (see find_due).
        self._first_seen: dict[str, float] = {}
        # schedule_id we've already warned about for a missing target page,
        # so a stale schedule doesn't spam the log on every tick. Cleared
        # implicitly: re-enabling or re-binding the schedule re-warns
        # because the new page check will pass (so we never re-add).
        self._warned_missing_page: set[str] = set()
        # rotation_id -> last fired step index. We push only when the
        # current step's index differs from this one (avoids re-pushing
        # the same page every tick). Cleared on disable so re-enable
        # fires the current step fresh.
        self._rotation_last_step: dict[str, int] = {}
        # rotation_id -> POSIX timestamp of the last push fired for it,
        # used by the v0.48 minimum-hold-time gate so a flapping HA
        # sensor near a numeric threshold doesn't thrash a priority
        # rotation. Updated on every successful (sent / quiet / held)
        # fire.
        self._rotation_last_pushed_at: dict[str, float] = {}
        # rotation_id -> start of the dwell window in which the step now
        # showing went up: what the min-hold gate measures a scheduled
        # advance from. A same-step re-fire (a refresh) leaves it alone.
        self._rotation_last_window_start: dict[str, float] = {}
        # rotation_id -> the boundary the find pass is sending ahead of on
        # this tick (see ``SMART_SYNC_AHEAD_MAX_S``). Set when the find
        # pass returns the record, read by the fire for its window, and
        # dropped once the fire is done.
        self._cycle_ahead_at: dict[str, datetime] = {}
        # rotation_id -> start of a dwell window whose step went out before
        # the window opened. Until that window is over the find pass and the
        # projection count the step as sent in it.
        self._rotation_served_ahead: dict[str, float] = {}
        # v0.48 running-state pills. Tracks the most recent PushStatus
        # the scheduler observed for each schedule / rotation, plus a
        # human-readable reason string (e.g. "conditions not met") so
        # the Schedules + Rotations index pages can show what the
        # scheduler is currently doing without tailing the event log.
        self._last_status: dict[str, str] = {}
        self._last_reason: dict[str, str | None] = {}
        self._rotation_last_status: dict[str, str] = {}
        self._rotation_last_reason: dict[str, str | None] = {}
        # Bound lineup -> (window start, failed attempts in that window), so a
        # send that keeps failing is retried a few times and then let go.
        self._cycle_retry: dict[str, tuple[float, int]] = {}
        # rotation_id we've warned about for a missing step page; same
        # one-shot semantics as ``_warned_missing_page``.
        self._warned_missing_rotation_page: set[str] = set()
        # Debounce key for condition-decision events so we don't write
        # a row on every 30s tick; only when the per-step pass/fail
        # outcome or picked step changes. Maps rotation_id/schedule_id
        # -> stable hash of the previous decision.
        self._rotation_last_condition_key: dict[str, Any] = {}
        self._schedule_last_condition_key: dict[str, Any] = {}
        # Manual "play step N now and continue from there" overrides.
        # Map rotation_id -> (clicked_at_utc, step_index). The cycle
        # math treats clicked_at as the start of step_index's dwell
        # window, replacing the deterministic anchor-based position
        # until the next daily anchor crosses (or the user pokes
        # again). In-memory only, by design: a restart wipes overrides
        # and the rotation goes back to its anchor-deterministic
        # schedule.
        self._rotation_force_state: dict[str, tuple[datetime, int]] = {}
        self._lock = threading.Lock()
        self._ha_state_listener = ha_state_listener
        # (monotonic time read, entity ids): see ``_priority_ha_entities``.
        self._ha_watched: tuple[float, frozenset[str]] | None = None
        self._ha_thread: threading.Thread | None = None
        self._priority_lock = threading.RLock()
        self._priority_thread: threading.Thread | None = None
        self._priority_signal = threading.Event()
        self._condition_due_at: float | None = None
        self._pending_wakes: set[str] = set()

    # A tick still running after this long is reported as stuck, then again
    # every ``_STUCK_TICK_REPEAT_S`` while it stays that way.
    _STUCK_TICK_WARN_S = 300.0
    _STUCK_TICK_REPEAT_S = 900.0
    _WATCHDOG_PERIOD_S = 60.0

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        thread = threading.Thread(target=self._run, name="tesserae-scheduler", daemon=True)
        thread.start()
        self._thread = thread
        watchdog = threading.Thread(
            target=self._watchdog, name="tesserae-scheduler-watchdog", daemon=True
        )
        watchdog.start()
        self._watchdog_thread = watchdog
        if self._ha_state_listener is not None:
            self._ha_thread = threading.Thread(
                target=self._ha_state_listener,
                args=(self._stop,),
                name="tesserae-ha-states",
                daemon=True,
            )
            self._ha_thread.start()
        self._priority_thread = threading.Thread(
            target=self._run_priority, name="tesserae-priority", daemon=True
        )
        self._priority_thread.start()
        background_loops.track(self)

    def stop(self) -> None:
        self._stop.set()
        self._priority_signal.set()
        for thread in (self._ha_thread, self._priority_thread):
            if thread is not None:
                thread.join(timeout=5)
        self._ha_thread = self._priority_thread = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if self._watchdog_thread is not None:
            self._watchdog_thread.join(timeout=5)
            self._watchdog_thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            started = monotonic()
            with self._lock:
                self._tick_started_at = started
            try:
                self._tick_once(datetime.now(UTC))
            except Exception:
                logger.exception("scheduler tick crashed")
            finally:
                with self._lock:
                    self._tick_started_at = None
                    self._stuck_warned_at = None
            self._note_tick_duration(monotonic() - started)
            # Wait to the next multiple of the tick on the wall clock rather
            # than a full tick after this one finished: a tick that rendered
            # took a few seconds, and waiting the whole interval after it
            # slid every later tick (and every page refresh) by that much,
            # so a 1-minute clock page drifted through the minute and skipped
            # one every few minutes (#39 on the firmware repo).
            self._stop.wait(self._tick - (_wall_clock_s() % self._tick))

    def has_ha_lineup_conditions(self) -> bool:
        return any(
            condition.is_ha_entity()
            for rotation in self._cycle_records()
            if rotation.enabled
            for step in rotation.steps
            for condition in step.conditions
        ) or any(
            condition.is_ha_entity()
            for schedule in self._timed_records()
            if schedule.enabled
            for condition in schedule.conditions
        )

    def on_ha_state_changed(
        self, entity_id: str, state: dict[str, Any] | None, *, now: datetime | None = None
    ) -> None:
        """One Home Assistant ``state_changed`` event. Called for every
        entity that changes, tens of times a second on a busy instance, so an
        entity no priority lineup watches costs a cache write and a set
        lookup, nothing read from disk."""
        if self._condition_evaluator is None:
            return
        self._condition_evaluator.receive_ha_state(entity_id, state)
        if entity_id in self._priority_ha_entities():
            self.conditions_changed(now=now)

    # How long the set of entities priority lineups watch is reused before the
    # lineups are read again. An edited lineup is picked up within this.
    _HA_WATCH_TTL_S = 1.0

    def _priority_ha_entities(self) -> frozenset[str]:
        """Entity ids in the conditions of enabled priority lineups."""
        checked = monotonic()
        with self._lock:
            cached = self._ha_watched
            if cached is not None and checked - cached[0] < self._HA_WATCH_TTL_S:
                return cached[1]
        watched = frozenset(
            c.source_id
            for rotation in self._cycle_records()
            if rotation.enabled and rotation.mode == "priority"
            for step in rotation.steps
            for c in step.conditions
            if c.is_ha_entity()
        )
        with self._lock:
            self._ha_watched = (checked, watched)
        return watched

    def conditions_changed(self, *, now: datetime | None = None) -> None:
        # A fixed one-second coalescing window cannot be postponed forever
        # by a busy sensor. The event callback never renders or calls HA.
        self._priority_recheck_at((now or datetime.now(UTC)).timestamp() + 1.0)

    def _run_priority(self) -> None:
        while not self._stop.is_set():
            self._priority_signal.clear()
            try:
                wait = self._priority_pass(datetime.now(UTC))
            except Exception:
                logger.exception("priority lineup evaluation failed")
                wait = float(self._tick)
            self._priority_signal.wait(wait)

    def _priority_pass(self, now: datetime) -> float:
        with self._lock:
            wakes = self._pending_wakes
            self._pending_wakes = set()
            due = self._condition_due_at
            if not wakes and due is not None and now.timestamp() < due:
                return min(float(self._tick), due - now.timestamp())
            self._condition_due_at = None
        if (wakes or due is not None) and self._condition_evaluator is not None:
            self._condition_evaluator.refresh_ha_states()
        for device_id in wakes:
            self._reevaluate_priority_lineups(now, device_id=device_id, at_wake=True)
        if not wakes:
            self._reevaluate_priority_lineups(now)
        with self._lock:
            due = self._condition_due_at
        return min(float(self._tick), max(0.0, due - now.timestamp())) if due else float(self._tick)

    def _priority_recheck_at(self, timestamp: float) -> None:
        with self._lock:
            if self._condition_due_at is None or timestamp < self._condition_due_at:
                self._condition_due_at = timestamp
        self._priority_signal.set()

    def _reevaluate_priority_lineups(
        self, now: datetime, *, device_id: str | None = None, at_wake: bool = False
    ) -> None:
        if self.is_paused():
            return
        with self._priority_lock:
            for rotation in sorted(self._cycle_records(), key=lambda r: (r.priority, r.id)):
                if not rotation.enabled or rotation.mode != "priority":
                    continue
                if device_id is not None and not self._cycle_reaches(rotation, device_id):
                    continue
                # Bound lineups have per-display transition bookkeeping. A
                # wake on one display must not mark every sibling as sent.
                deck = self._deck_store.get(rotation.id) if self._deck_store is not None else None
                if deck is None or not deck.device_ids or self._deck_nav_store is None:
                    continue
                state = self.compute_step_state(rotation, now)
                if state is None:
                    continue
                index = self._pick_eligible_step(rotation, state.step_index, now)
                self._record_rotation_condition_decision(rotation, state.step_index, index, now)
                if index is None:
                    continue
                if self._page_exists is not None and not self._page_exists(
                    rotation.steps[index].page_id
                ):
                    continue
                self._fire_cycle(rotation, index, now, only_device=device_id, at_wake=at_wake)

    def prepare_device_wake(self, device_id: str, *, now: datetime | None = None) -> None:
        """Queue selection work; /frame can serve the retained slot immediately."""
        if self.is_paused() or not any(
            r.enabled and r.mode == "priority" and self._cycle_reaches(r, device_id)
            for r in self._cycle_records()
        ):
            return
        with self._lock:
            self._pending_wakes.add(device_id)
        self._priority_signal.set()

    def _note_tick_duration(self, elapsed_s: float) -> None:
        """Warn when a tick overran its own interval. Every automated push
        runs on this one thread, so a slow tick delays every lineup and
        refresh behind it; the usual cause is a render or a widget fetch
        that hung for its full timeout."""
        if elapsed_s > self._tick:
            logger.warning(
                "scheduler tick took %.1fs (interval %ds); automated pushes ran late",
                elapsed_s,
                self._tick,
            )

    def _watchdog(self) -> None:
        while not self._stop.wait(self._WATCHDOG_PERIOD_S):
            self._check_stuck_tick(monotonic())

    def _check_stuck_tick(self, now_mono: float) -> bool:
        """Log (and return True) when the tick in progress has run past the
        stuck threshold, repeating on a slower cadence while it stays
        stuck. Pure apart from the log line so it can be tested without
        the threads."""
        with self._lock:
            started = self._tick_started_at
            warned = self._stuck_warned_at
        if started is None:
            return False
        running_s = now_mono - started
        if running_s < self._STUCK_TICK_WARN_S:
            return False
        if warned is not None and now_mono - warned < self._STUCK_TICK_REPEAT_S:
            return False
        with self._lock:
            self._stuck_warned_at = now_mono
        logger.warning(
            "scheduler tick has been running for %.0fs; no lineup, schedule or page "
            "refresh can fire until it returns (a render or widget fetch is probably hung)",
            running_s,
        )
        return True

    def _timed_records(self) -> list[Schedule]:
        """Every timed (interval / daily) record the engine runs: schedule
        store entries (the projection in production, raw stores in tests)
        plus any interval / daily trigger deck not already represented,
        adapted through the migration mapping. Post-decommission these are
        the same records seen two ways; the dedup keeps double-wiring
        harmless (#167)."""
        records: list[Schedule] = []
        seen: set[str] = set()
        for s in self._store.all():
            records.append(s)
            seen.add(s.id)
        if self._deck_store is not None:
            for d in self._deck_store.all():
                if (
                    d.id not in seen
                    and d.advance == "timer"
                    and d.advance_trigger != "cycle"
                    and d.pages
                ):
                    records.append(deck_to_schedule(d))
        return records

    def _cycle_records(self) -> list[Rotation]:
        """Every cycle record the engine runs: rotation store entries plus
        any cycle timer deck not already represented, adapted through the
        engine mapping. Same dedup rationale as ``_timed_records``. Includes
        disabled records; ``find_due_rotations`` owns the disable handling."""
        records: list[Rotation] = []
        seen: set[str] = set()
        if self._rotation_store is not None:
            for r in self._rotation_store.all():
                records.append(r)
                seen.add(r.id)
        if self._deck_store is not None:
            for d in self._deck_store.all():
                if (
                    d.id not in seen
                    and d.advance != "manual"
                    and d.advance_trigger == "cycle"
                    and d.legacy_kind != "schedule"
                    and d.pages
                ):
                    adapted = _deck_to_rotation(d)
                    if adapted is not None:
                        records.append(adapted)
        return records

    def find_due(self, now: datetime | None = None) -> list[Schedule]:
        """Return schedules that should fire at ``now``, sorted by priority
        descending then id. Records each enabled schedule's first-observed
        timestamp so daily backfills are suppressed (see ``_observe``)."""
        now = now or datetime.now(UTC)
        tz = self._tz_provider()
        self._observe(now)
        candidates: list[Schedule] = []
        for s in self._timed_records():
            if not s.enabled:
                continue
            # Skip schedules pointing at deleted pages. The PushManager
            # would still log a "page not found" event if we let it run,
            # which clogs the History view (and surprises the user days
            # later). Warn once per session per schedule so the operator
            # sees something actionable in the log.
            if self._page_exists is not None and not self._page_exists(s.page_id):
                with self._lock:
                    if s.id not in self._warned_missing_page:
                        self._warned_missing_page.add(s.id)
                        logger.warning(
                            "schedule %r (%s) targets missing page %r, skipping "
                            "until it's rebound or deleted",
                            s.name,
                            s.id,
                            s.page_id,
                        )
                continue
            if s.type == "interval":
                if not _matches_dow(s, now, tz):
                    continue
                if not _matches_window(s, now, tz):
                    continue
                if s.interval_minutes is None:
                    continue
                with self._lock:
                    last = self._last_fired.get(s.id)
                # Interval acts as a floor regardless of smart-sync; it's
                # the user-set "don't push the panel more often than this"
                # ceiling on the render rate.
                interval_passed = (
                    last is None or (now.timestamp() - last) >= s.interval_minutes * 60
                )
                if not interval_passed:
                    continue
                # Default path: fire on the interval cadence.
                # Smart-sync (issue #10): if the schedule opts in AND at
                # least one bound device is trusted, only fire when that
                # device is within ``smart_sync_lead_s`` of its predicted
                # wake. When no bound device is trusted (warm-up window)
                # or the schedule has no device bindings, fall back to
                # interval firing so the page still pushes on time.
                if s.smart_sync and self._smart_sync_should_wait(
                    s.page_id,
                    s.smart_sync_lead_s,
                    now,
                    device_ids=self._lineup_target_devices(s.id, cycle=False),
                ):
                    continue
                candidates.append(s)
            elif s.type == "daily":
                if s.fires_at is None:
                    continue
                if not _matches_dow(s, now, tz):
                    continue
                with self._lock:
                    first_seen = self._first_seen.get(s.id)
                    last = self._last_fired.get(s.id)
                if _daily_is_due(
                    now,
                    tz,
                    s.fires_at.time(),
                    first_seen=first_seen,
                    last_fired=last,
                ):
                    candidates.append(s)
        candidates.sort(key=lambda s: (-s.priority, s.id))
        return candidates

    def is_paused(self) -> bool:
        """Whether automated pushes are globally paused right now."""
        if self._paused_provider is None:
            return False
        try:
            return bool(self._paused_provider())
        except Exception:
            logger.exception("scheduler: paused provider failed; treating as running")
            return False

    def _tick_once(self, now: datetime) -> None:
        self._observe(now)
        # Global pause: every automated transition (rotation steps, timer
        # decks, schedules, page refreshes, deck warms, home returns) holds
        # until the operator resumes. Manual pushes still go through, so
        # this behaves like a quiet-hours window with no end time.
        if self.is_paused():
            return
        # v0.48: refresh the HA state cache once per tick so each
        # condition evaluation across schedules + rotation steps reads
        # consistent state. Best-effort; HA unreachable returns False
        # and the evaluator falls open (every condition passes), so
        # dashboards keep refreshing on their existing cadence even
        # when HA is offline.
        if self._condition_evaluator is not None:
            self._condition_evaluator.refresh_ha_states()
        # Per-display pauses (Home Assistant's Pause number): read the state
        # store once for the whole tick and hand the paused set down. Pauses
        # that ran out are cleared first and their displays queued for a
        # catch-up on what they missed, display-targeted, before the fire
        # pass so anything newer due this tick lands last.
        # Holds set by a send (#663) are settled before anything reads who
        # is held: one whose display has just collected its frame is counted
        # again from that moment, and one still waiting is kept alive.
        self._settle_sent_holds(now)
        pause_states = self._pause_states()
        self._release_lapsed_pauses(now, pause_states)
        paused = self._pause_ids(now, pause_states)
        self._release_outranked(now)
        self._run_pause_catchups(now, paused)
        # Rejoin pass: devices manually paged away (physical button /
        # touch) whose hold has lapsed get the rotation's current page
        # pushed back, device-targeted. Without this, a rotation with a
        # long-dwell step never transitions, so a paged-away panel
        # stayed on the manual page forever (discussion #140). Runs
        # before the fire pass so a same-tick fire still lands last on
        # the panel.
        self._maybe_rejoin_rotations(now, paused)
        # Page content refresh (discussion #140): pages carry their own
        # update cadence; re-render on it and deliver only to devices
        # currently showing the page. Runs before the fire pass so a due
        # record's frame still lands last on the panel.
        self._maybe_refresh_pages(now, paused)
        # Placement-level daily refreshes are independent of page cadence and
        # data-change events. Resolve all due widgets first so placements on the
        # same page coalesce into one render/delivery pass.
        self._maybe_refresh_scheduled_widgets(now, paused)
        # Unified timed-content pass (#167 Phase 1): rotations, timer
        # decks, and schedules are collected together and fired in ONE
        # sort, highest priority first. A display takes one frame per pass:
        # once a record has reached it, the records after it skip it, so a
        # tie doesn't render and send frames nobody sees. Equal priorities
        # go to a schedule over a cycle, then to the higher id. A record
        # that fails to deliver leaves the display to the next one.
        fires: list[tuple[int, int, str, Callable[[], object]]] = []
        for rotation, step_index in self.find_due_rotations(now):
            fires.append(
                (
                    rotation.priority,
                    0,
                    rotation.id,
                    partial(self._fire_cycle, rotation, step_index, now, paused),
                )
            )
        for schedule in self.find_due(now):
            fires.append(
                (
                    schedule.priority,
                    2,
                    schedule.id,
                    partial(self._fire_timed, schedule, now, paused),
                )
            )
        fires.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
        if self._device_ids_for_page is not None:
            fires.reverse()
            self._pass_served = set()
        # else: nothing says which displays a page reaches, so none can be
        # skipped. Lowest first then, since the last frame sent stays up.
        try:
            for _priority, _rank, _record_id, fire in fires:
                fire()
        finally:
            self._pass_served = None
        # Deck pre-render refresh (silent, off the tick thread).
        self._maybe_warm_decks(now)
        # Warm-ahead of the next fires (silent, off the tick thread).
        self._maybe_warm_ahead(now)
        # Deck home card: return idle panels to the deck's home page
        # once the configured timeout lapses. Server-side enforcement
        # for server-navigated devices; SD-cache firmware gets the same
        # rule in its sync manifest and handles it offline.
        self._maybe_return_decks_home(now, paused)

    # -- per-display automation pauses -----------------------------------

    def _pause_states(self) -> dict[str, Any]:
        """Every display's stored state, read once. The tick reads it here
        once and hands what it needs down, so the pause lookup costs one
        read of the store per tick however many lineups, displays and
        schedules there are."""
        store = self._rotation_state_store
        if store is None:
            return {}
        try:
            return dict(store.all())
        except Exception:
            logger.exception("device pauses: state store read failed")
            return {}

    def _paused_or_read(self, now: datetime, paused: set[str] | None) -> set[str]:
        """The paused set a tick already read, or (a caller outside the
        tick) read now."""
        if paused is not None:
            return paused
        return self._pause_ids(now, self._pause_states())

    @staticmethod
    def _pause_ids(now: datetime, states: dict[str, Any]) -> set[str]:
        """Displays whose automation is paused right now (Home Assistant's
        Pause number, ``DeviceRotationState.automation_pause_until`` in the
        future). The per-display counterpart of the global pause: every
        automated delivery leaves them out (lineup advances, daily /
        interval fires, rotations, schedules, page refreshes, home returns,
        rejoins), while manual sends, Play / Fire now and Next / Previous
        don't come through these paths and still go."""
        return {
            str(s.device_id)
            for s in states.values()
            if _pause_active(getattr(s, "automation_pause_until", None), now)
        }

    def pause_hold_for_device(self, device_id: str, now: datetime) -> tuple[bool, datetime | None]:
        """Whether automation is paused for ``device_id`` right now, and until
        when: ``(True, None)`` for the global pause (no end time),
        ``(True, until)`` for the display's own pause, ``(False, None)``
        otherwise. Read-only; the next-update estimate uses it to say a push
        is being held."""
        if self.is_paused():
            return True, None
        for state in self._pause_states().values():
            if str(getattr(state, "device_id", "")) != device_id:
                continue
            until = getattr(state, "automation_pause_until", None)
            if isinstance(until, datetime) and _pause_active(until, now):
                return True, until if until.tzinfo is not None else until.replace(tzinfo=UTC)
        return False, None

    def automation_page_eligible(
        self,
        page_id: str | None,
        device_id: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Whether speculative work (a pre-render or warm) for ``page_id``
        on ``device_id`` could be seen: the display is not paused or in
        quiet hours, and some enabled automation would show the page there
        with its conditions passing now. Real pushes never ask this.

        A page no enabled automation names for the display is eligible
        (nothing says otherwise). ``None`` is an album image, which has no
        step conditions.
        """
        now = now or datetime.now(UTC)
        if self.pause_hold_for_device(device_id, now)[0]:
            return False
        if device_id in self._quiet_device_ids({device_id}):
            return False
        if page_id is None:
            return True
        return self._page_conditions_allow(page_id, device_id, now)

    def _page_conditions_allow(self, page_id: str, device_id: str, now: datetime) -> bool:
        """Whether the enabled automations that name ``page_id`` for
        ``device_id`` allow it now: a lineup step whose conditions pass, or a
        schedule that currently resolves to it. A page nothing names for the
        display is allowed (nothing says otherwise). Pauses and quiet hours
        are not looked at here; :meth:`automation_page_eligible` adds them.
        """
        named = False
        for rotation in self._cycle_records():
            if not rotation.enabled or not self._cycle_reaches(rotation, device_id):
                continue
            for index, step in enumerate(rotation.steps):
                if step.page_id != page_id:
                    continue
                named = True
                if self.step_conditions_pass(rotation, index, now):
                    return True
        # Manual and daily/interval decks are not cycle records, but their
        # individual page conditions still apply to speculative rendering.
        if self._deck_store is not None:
            for deck in self._deck_store.all():
                if not deck.enabled or device_id not in deck.device_ids:
                    continue
                adapted = _deck_to_rotation(deck)
                for index, page in enumerate(deck.pages):
                    if page.page_id != page_id:
                        continue
                    named = True
                    if adapted is not None and self.step_conditions_pass(adapted, index, now):
                        return True
        for schedule in self._timed_records():
            if not schedule.enabled:
                continue
            if page_id not in (schedule.page_id, schedule.fallback_page_id):
                continue
            targets = set(
                getattr(schedule, "device_ids", None) or self._page_devices(schedule.page_id)
            )
            if targets and device_id not in targets:
                continue
            named = True
            passed = self._condition_evaluator is None or self._condition_evaluator.all_pass(
                schedule.conditions, when=now
            )
            if (schedule.page_id if passed else schedule.fallback_page_id) == page_id:
                return True
        return not named

    # What the delivery gate answers for. A lineup step and a refresh of what a
    # display shows are the scheduler's own work, and go stale when a priority
    # lineup picks another dashboard. A schedule, a webhook, a Home Assistant
    # command or a follow-up finishing a frame already sent names its page on
    # purpose: those are never vetoed here.
    _GATED_LINEUP_SOURCES: frozenset[str] = frozenset({"deck", "rotation"})
    _GATED_REFRESH_SOURCES: frozenset[str] = frozenset(
        {"page_refresh", "data_change", "widget_schedule"}
    )

    def automatic_delivery_eligible_devices(
        self,
        page_id: str,
        device_ids: Iterable[str],
        source: str,
        *,
        now: datetime | None = None,
        paused: set[str] | None = None,
    ) -> set[str]:
        """The displays among ``device_ids`` that should still get an
        automated push of ``page_id``. Asked again after settle and render so
        stale lineup or refresh work cannot paint over a newer priority pick.

        Only lineup and refresh sources are judged (see the source sets
        above); any other source gets every display back. Quiet hours are not
        looked at: the push path owns them.

        The lineup's preflight may reuse the tick's pause snapshot. The push
        worker omits it so its post-render check reads the current pauses.
        One call reads the lineups and the showing map once, however many
        displays are asked about.
        """
        devices = set(device_ids)
        refresh = source in self._GATED_REFRESH_SOURCES
        if not devices or not (refresh or source in self._GATED_LINEUP_SOURCES):
            return devices
        now = now or datetime.now(UTC)
        if self.is_paused():
            return set()
        devices -= self._paused_or_read(now, paused)
        for rotation in self._cycle_records():
            if not devices:
                break
            if (
                not rotation.enabled
                or rotation.mode != "priority"
                or not any(step.page_id == page_id for step in rotation.steps)
            ):
                continue
            reached = {did for did in devices if self._cycle_reaches(rotation, did)}
            if not reached:
                continue
            picked = self.live_step_index(rotation, now)
            if picked is not None and rotation.steps[picked].page_id == page_id:
                continue
            # Not this lineup's pick: only a display on a manual hold keeps it.
            devices -= reached - self._held_device_ids(rotation.id, now)
        if refresh and devices:
            devices &= self._devices_showing_pages(now).get(page_id, set())
        return devices

    def automatic_delivery_eligible(
        self,
        page_id: str,
        device_id: str,
        source: str,
        *,
        now: datetime | None = None,
        paused: set[str] | None = None,
    ) -> bool:
        """:meth:`automatic_delivery_eligible_devices` for one display."""
        return bool(
            self.automatic_delivery_eligible_devices(
                page_id, {device_id}, source, now=now, paused=paused
            )
        )

    def _page_can_warm(self, page_id: str) -> bool:
        """Whether a warm-ahead of ``page_id`` could be seen on any display
        that gets it: its own bindings plus the displays of enabled lineups
        that contain it. A page with no known display is left to warm."""
        if self._page_store is None:
            return False
        page = self._page_store.get(page_id)
        if page is None:
            return False
        devices = set(page.device_ids or ())
        if self._deck_store is not None:
            for deck in self._deck_store.all():
                if deck.enabled and any(p.page_id == page_id for p in deck.pages):
                    devices.update(deck.device_ids or ())
        if not devices:
            return True
        return any(self.automation_page_eligible(page_id, device_id) for device_id in devices)

    def _release_lapsed_pauses(self, now: datetime, states: dict[str, Any]) -> None:
        """Clear pauses that ran out (or were set to zero) and queue each
        display's catch-up (``_run_pause_catchups``): the current step of
        whatever lineup reaches it, or a schedule fire it missed if that's
        newer. Only that display is repainted."""
        store = self._rotation_state_store
        if store is None:
            return
        for state in states.values():
            until = getattr(state, "automation_pause_until", None)
            if not isinstance(until, datetime) or _pause_active(until, now):
                continue
            try:
                # Compare-and-set: clear only the lapsed value we read; a
                # newer Pause that landed meanwhile stays, and nothing else
                # in the record is touched.
                cleared = store.patch(
                    state.device_id,
                    {"automation_pause_until": None},
                    expect={"automation_pause_until": until},
                )
            except Exception:
                logger.exception("device pauses: clearing %s failed", state.device_id)
                continue
            if cleared is None:
                continue  # a new Pause landed meanwhile; leave it
            with self._lock:
                entry = self._pause_catchups.setdefault(str(state.device_id), _PauseCatchup())
                entry.cycles = True
                entry.since = now.timestamp()
                entry.retry_after = 0.0
            logger.info("display pause over: device=%s back to its schedule", state.device_id)

    def _note_missed_fire(
        self,
        devices: set[str],
        schedule: Schedule,
        page_id: str,
        deck: Deck | None,
        now: datetime,
    ) -> None:
        """Remember a schedule fire that left these paused displays out, for
        their catch-up. A newer fire of the same record replaces it."""
        if not devices:
            return
        local = _local(now, self._tz_provider())
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        pending = _PendingFire(
            page_id=page_id,
            deck_id=deck.id if deck is not None else None,
            fired_at=now.timestamp(),
            priority=schedule.priority,
            expires_at=midnight.timestamp(),
        )
        with self._lock:
            for device_id in devices:
                entry = self._pause_catchups.setdefault(device_id, _PauseCatchup())
                entry.fires[schedule.id] = pending

    def _quiet_device_ids(self, device_ids: set[str]) -> set[str]:
        quiet = getattr(self._push_factory(), "device_in_quiet_hours", None)
        if not callable(quiet):
            return set()
        return {device_id for device_id in device_ids if quiet(device_id) is True}

    def _note_quiet_skip(self, device_ids: set[str], now: datetime) -> None:
        """A cycle step passed these displays by because of quiet hours. The
        window is used up either way, so without this they would wait for the
        next one after quiet hours end; a frame waking then would find nothing
        new. Delivered by ``_run_pause_catchups`` once they end."""
        for device_id in self._quiet_device_ids(device_ids):
            with self._lock:
                entry = self._pause_catchups.setdefault(device_id, _PauseCatchup())
                entry.cycles = True
                entry.after_quiet = True
                entry.since = entry.since or now.timestamp()

    def _catchup_satisfied(self, device_ids: set[str]) -> None:
        """A regular delivery reached these displays after their pause: it's
        newer than anything they missed, so their catch-up is done."""
        if not device_ids:
            return
        if self._pass_served is not None:
            self._pass_served |= device_ids
        with self._lock:
            for device_id in device_ids:
                self._pause_catchups.pop(device_id, None)
                self._shown_by.pop(device_id, None)

    def _run_pause_catchups(self, now: datetime, paused: set[str]) -> None:
        """Deliver each freed display what it missed while paused: the most
        recent of the current step of the lineups / rotations reaching it
        and the schedule fires it sat out (the same page it would show had
        it never been paused), to that display only. Quiet hours are waited
        out; a failed delivery is retried after ``PAUSE_CATCHUP_RETRY_S``;
        only a delivery that reached the panel ends the catch-up."""
        with self._lock:
            pending = list(self._pause_catchups.items())
        if not pending:
            return
        now_ts = now.timestamp()
        pusher = self._push_factory()
        quiet = getattr(pusher, "device_in_quiet_hours", None)
        for device_id, entry in pending:
            if device_id in paused:
                continue  # paused again before it caught up: wait for that pause
            with self._lock:
                entry.fires = {k: f for k, f in entry.fires.items() if f.expires_at > now_ts}
                if not entry.cycles and not entry.fires:
                    self._pause_catchups.pop(device_id, None)
                    continue
            if now_ts < entry.retry_after:
                continue
            if callable(quiet) and quiet(device_id) is True:
                continue  # respects quiet hours; lands when they end
            if entry.waited and self._min_hold_until(device_id, now) is not None:
                continue  # still inside another lineup's minimum hold
            outcome = self._deliver_catchup(device_id, entry, now)
            with self._lock:
                if outcome is None or outcome:
                    # Delivered, already satisfied, or nothing to deliver.
                    if self._pause_catchups.get(device_id) is entry:
                        self._pause_catchups.pop(device_id, None)
                else:
                    entry.retry_after = now_ts + PAUSE_CATCHUP_RETRY_S

    def _deliver_catchup(self, device_id: str, entry: _PauseCatchup, now: datetime) -> bool | None:
        """Deliver one display's catch-up winner. True when it reached the
        panel (or is already showing it), False to retry, None when there
        is nothing to catch up."""
        candidates: list[tuple[float, int, int, Callable[[], bool | None]]] = []
        selected = self._lineup_overrides().get(device_id)
        owner = self._screen_owners(now).get(device_id)
        waited: list[tuple[float, int, int, Callable[[], bool | None]]] = []
        if entry.cycles:
            for rotation in self._cycle_records():
                if selected and rotation.id != selected:
                    continue
                if owner is not None and rotation.priority < owner:
                    continue
                if not rotation.enabled or not self._cycle_reaches(rotation, device_id):
                    continue
                state = self.compute_step_state(rotation, now)
                if state is None:
                    continue
                picked = self._pick_eligible_step(rotation, state.step_index, now)
                if picked is None:
                    continue
                page_id = rotation.steps[picked].page_id
                if self._page_exists is not None and not self._page_exists(page_id):
                    continue
                candidate = (
                    state.step_started_at.timestamp(),
                    rotation.priority,
                    0,
                    partial(self._catchup_cycle, device_id, rotation, picked, state, now, entry),
                )
                candidates.append(candidate)
                if rotation.id in entry.waited:
                    waited.append(candidate)
        for schedule_id, fire in list(entry.fires.items()):
            if selected and schedule_id != selected:
                continue
            if owner is not None and fire.priority < owner:
                with self._lock:
                    entry.fires.pop(schedule_id, None)
                continue
            replay = self._missed_fire_to_replay(device_id, schedule_id, fire, now)
            if replay is None:
                # Deleted, disabled, no longer aimed at this display, or
                # its conditions are false now with no fallback page since
                # it missed it: nothing to replay.
                with self._lock:
                    entry.fires.pop(schedule_id, None)
                continue
            candidates.append(
                (
                    fire.fired_at,
                    fire.priority,
                    1,
                    partial(self._catchup_fire, device_id, replay[0], source=replay[1]),
                )
            )
        if not candidates:
            return None
        # What the panel would show had it never been paused: the newest
        # event; on a tie the higher priority, then a schedule over a cycle
        # (the order the fire pass lands them in).
        # A lineup that waited out another's minimum hold goes first.
        _when, _priority, _rank, deliver = max(
            waited or candidates, key=lambda c: (c[0], c[1], c[2])
        )
        return deliver()

    def _missed_fire_to_replay(
        self, device_id: str, schedule_id: str, fire: _PendingFire, now: datetime
    ) -> tuple[_PendingFire, str] | None:
        """What to replay for a missed fire, or None to drop it: its record
        exists, is enabled and still targets ``device_id``, and its page
        exists. The schedule's conditions are evaluated again now, the way
        a fire does (``_fire``): while they hold, the fire's page goes; once
        they've turned false, the fallback page goes (source
        ``scheduler_fallback``), or nothing when there is none. A fire
        recorded while they were true must not replay after they stop."""
        record = next((r for r in self._timed_records() if r.id == schedule_id), None)
        if record is None or not record.enabled:
            return None
        page_id = fire.page_id
        source = "scheduler"
        if record.conditions and self._condition_evaluator is not None:
            passed = self._condition_evaluator.all_pass(record.conditions, when=now)
            self._record_schedule_condition_decision(record, passed, now)
            if not passed:
                if not record.fallback_page_id:
                    return None
                page_id = record.fallback_page_id
                source = "scheduler_fallback"
            elif page_id == record.fallback_page_id and record.page_id != page_id:
                # Recorded as the fallback (conditions were false at the
                # fire) and they hold now: the schedule's own page.
                page_id = record.page_id
        if self._page_exists is not None and not self._page_exists(page_id):
            return None
        if fire.deck_id is not None:
            deck = self._deck_store.get(fire.deck_id) if self._deck_store is not None else None
            valid = deck is not None and deck.enabled and device_id in deck.device_ids
        else:
            record_devices = getattr(record, "device_ids", None)
            if record_devices:
                valid = device_id in record_devices
            else:
                bound = self._page_devices(record.page_id)
                valid = not bound or device_id in bound
        if not valid:
            return None
        return replace(fire, page_id=page_id), source

    def _catchup_cycle(
        self,
        device_id: str,
        rotation: Rotation,
        step_index: int,
        state: StepState,
        now: datetime,
        entry: _PauseCatchup,
    ) -> bool:
        target = rotation.steps[step_index].page_id
        deck = self._deck_store.get(rotation.id) if self._deck_store is not None else None
        if (
            deck is not None
            and deck.advance != "manual"
            and deck.advance_trigger == "cycle"
            and device_id in deck.device_ids
            and self._deck_nav_store is not None
        ):
            key = f"{deck.id}:{device_id}"
            with self._lock:
                last = self._deck_last_advance.get(key)
                last_at = self._deck_last_advance_at.get(key)
            if last == target and last_at is not None and last_at >= entry.since:
                return True  # the regular advance already brought it back
            try:
                rec = self._deck_nav_store.get(device_id)
            except Exception:
                rec = None
            if (
                not entry.after_quiet
                and rec is not None
                and rec.get("deck_id") == deck.id
                and rec.get("page_id") == target
            ):
                # The panel is already on the lineup's current page: nothing
                # was missed, so don't repaint it.
                return True
            # The same advance the fire pass makes, for this display only:
            # it skips a display inside a button hold (the rejoin pass
            # brings that one back) and keeps the lineup's own gates.
            held = self._hold_reasons(rotation.id, now)
            return self._fire_deck_advance(
                deck,
                rotation,
                target,
                state,
                now,
                held=held,
                only_device=device_id,
                fresh=True,
            )
        with self._lock:
            fired_step = self._rotation_last_step.get(rotation.id)
            fired_at = self._rotation_last_pushed_at.get(rotation.id)
        # (A fire inside quiet hours stamps these too, without reaching it.)
        if (
            not entry.after_quiet
            and fired_step == step_index
            and fired_at is not None
            and fired_at >= entry.since
        ):
            return True  # the rotation fired to it since its pause ended
        if not entry.after_quiet and self._device_is_showing(device_id, target):
            # The panel is already on the rotation's current page: nothing
            # was missed, so don't repaint it (the bound-lineup branch's
            # same check, from the last frame published to the display).
            return True
        result = self._push_factory().push(
            target, device_ids={device_id}, respect_quiet_hours=True, source="rotation"
        )
        logger.info(
            "display pause catch-up: device=%s rotation=%s -> %s (%s)",
            device_id,
            rotation.id,
            target,
            result.status,
        )
        return result.status in DELIVERED_STATUSES

    def _device_is_showing(self, device_id: str, page_id: str) -> bool:
        """Whether the last frame published to ``device_id`` is ``page_id``'s.
        False when that isn't known."""
        latest_for = getattr(self._push_factory(), "latest_render_for", None)
        if not callable(latest_for):
            return False
        try:
            rec = latest_for(device_id)
        except Exception:
            return False
        return isinstance(rec, dict) and rec.get("page_id") == page_id

    def _catchup_fire(
        self, device_id: str, fire: _PendingFire, *, source: str = "scheduler"
    ) -> bool:
        result = self._push_factory().push(
            fire.page_id, device_ids={device_id}, respect_quiet_hours=True, source=source
        )
        logger.info(
            "display pause catch-up: device=%s missed fire -> %s (%s)",
            device_id,
            fire.page_id,
            result.status,
        )
        if result.status not in DELIVERED_STATUSES:
            return False
        deck = (
            self._deck_store.get(fire.deck_id)
            if fire.deck_id is not None and self._deck_store is not None
            else None
        )
        if deck is not None and self._deck_nav_store is not None and fire.page_id in deck.page_ids:
            try:
                self._deck_nav_store.set(device_id, deck.id, fire.page_id)
            except Exception:
                logger.exception("display pause catch-up: nav record for %s failed", device_id)
        return True

    def _patch_state(self, state: Any, fields: dict[str, Any]) -> None:
        """Write ``fields`` of a display's state read earlier this tick, only
        while its ``override_until`` is still the value read (a press may
        have taken a new hold since) and without touching any other field (a
        Pause set from Home Assistant meanwhile survives). Falls back to a
        whole-record write for stores without ``patch`` (test fakes)."""
        store = self._rotation_state_store
        if store is None:
            return
        patch = getattr(store, "patch", None)
        if callable(patch):
            patch(state.device_id, fields, expect={"override_until": state.override_until})
        else:
            store.upsert(state.model_copy(update=fields))

    def _cycle_reaches(self, rotation: Rotation, device_id: str) -> bool:
        """Whether a cycle record delivers to ``device_id``: a bound
        lineup's displays, else the rotation's own device list, else its
        pages' bindings (how an unbound rotation reaches panels)."""
        deck = self._deck_store.get(rotation.id) if self._deck_store is not None else None
        if deck is not None and deck.device_ids:
            return device_id in deck.device_ids
        if rotation.device_ids:
            return device_id in rotation.device_ids
        if self._device_ids_for_page is None:
            return False
        try:
            return any(
                device_id in (self._device_ids_for_page(step.page_id) or [])
                for step in rotation.steps
            )
        except Exception:
            return False

    def _maybe_rejoin_rotations(self, now: datetime, paused: set[str] | None = None) -> None:
        """Bring manually-paged-away devices back into their rotation.

        A physical button / touch rotate records a per-device manual
        position with an ``override_until`` hold (ButtonService). The
        transition-driven fire path never re-pushes a step it already
        fired, so once the hold lapses NOTHING put the rotation's
        current page back on a paged-away panel until the next step
        transition, which on a long-dwell rotation can be hours or
        never (discussion #140). This pass runs every tick: for each
        device whose hold exists and has lapsed, push the rotation's
        current page to JUST that device and clear the hold. Devices
        still inside their hold are untouched, and devices already on
        the current step have the hold cleared silently. Displays whose
        automation is paused (``paused``) rejoin once the pause is over."""
        if self._rotation_state_store is None:
            return
        paused = self._paused_or_read(now, paused)
        try:
            states = self._rotation_state_store.all()
        except Exception:
            logger.exception("rotation rejoin: state store read failed")
            return
        lapsed = [
            s
            for s in states.values()
            if s.override_until is not None
            and now >= s.override_until
            and (s.rotation_id is not None or _sent_hold(s) is not None)
        ]
        if not lapsed:
            return
        rotations = {r.id: r for r in self._cycle_records()}
        selected = self._lineup_overrides(states)
        owners = self._screen_owners(now)
        for state in lapsed:
            if state.device_id in paused:
                continue  # rejoins once the display's own pause is over
            sent = _sent_hold(state)
            chosen = selected.get(state.device_id)
            rotation = rotations.get(state.rotation_id or "")
            if chosen and state.rotation_id != chosen:
                rotation = None
            if sent is not None:
                # A hold set by a send (#663) kept the display out of every
                # lineup it is in, so it rejoins whichever one is running
                # now. With none running there is nothing to put back: the
                # hold is dropped and the next step that fires paints it.
                rotation = next(
                    (
                        r
                        for r in self._lineups_reaching(state.device_id)
                        if (not chosen or chosen == r.id)
                        and r.priority >= owners.get(state.device_id, r.priority)
                        and self.compute_step_state(r, now) is not None
                    ),
                    None,
                )
                if rotation is None:
                    self._patch_state(state, {"override_until": None, "sent_hold": None})
                    continue
            if rotation is None or not rotation.enabled or not rotation.steps:
                # Rotation gone or off: just drop the stale hold.
                self._patch_state(state, {"override_until": None})
                continue
            if rotation.priority < owners.get(state.device_id, rotation.priority):
                # A higher-priority lineup runs here now: that one comes back.
                self._patch_state(state, {"override_until": None, "sent_hold": None})
                self._queue_cycle_catchup(state.device_id, now)
                continue
            step_state = self.compute_step_state(rotation, now)
            if step_state is None:
                continue  # outside the rotation's window; retry next tick
            picked = self._pick_eligible_step(rotation, step_state.step_index, now)
            if picked is None:
                continue
            page_id = rotation.steps[picked].page_id
            if self._page_exists is not None and not self._page_exists(page_id):
                continue
            if sent is None and state.step_index == picked:
                # Already showing the current step; nothing to push. (After
                # a send the display shows what was sent, whatever step is
                # recorded, so that one is always pushed back.)
                self._patch_state(state, {"override_until": None})
                continue
            result = self._push_factory().push(
                page_id,
                device_ids={state.device_id},
                respect_quiet_hours=True,
                source="rotation",
            )
            logger.info(
                "rotation rejoin: device=%s rotation=%s -> step=%d page=%s (%s)",
                state.device_id,
                rotation.id,
                picked,
                page_id,
                result.status,
            )
            if result.status in ("sent", "quiet", "no_change"):
                self._patch_state(
                    state,
                    {
                        "override_until": None,
                        "sent_hold": None,
                        "rotation_id": rotation.id,
                        "step_index": picked,
                    },
                )
            if result.status in DELIVERED_STATUSES:
                self._catchup_satisfied({state.device_id})
            if self._event_log is not None:
                self._event_log.record(
                    type="rotation",
                    source="rotation",
                    target=rotation.id,
                    status=result.status,
                    error=result.error,
                    duration_s=result.duration_s,
                    extra={
                        "rotation_name": rotation.name,
                        "step_index": picked,
                        "page_id": page_id,
                        "rejoin_device": state.device_id,
                    },
                )

    def _devices_showing_pages(self, now: datetime) -> dict[str, set[str]]:
        """Best-effort map of ``page_id -> devices currently displaying
        it``, resolved from (in priority order per device): the deck nav
        record, the rotation position (manual hold else computed step),
        and finally "the device is bound to exactly one page" for plain
        single-dashboard panels. Devices whose current page can't be
        determined are simply absent, the refresh pass never guesses."""
        showing: dict[str, set[str]] = {}
        claimed: set[str] = set()
        held_devices = self._all_held_device_ids(now)
        # A display holding something sent by hand (#663) shows that, not
        # the lineup page recorded for it: only the dashboard that was sent
        # may refresh there, and a loose image has no page to refresh.
        for device_id, sent in self._sent_held(now).items():
            claimed.add(device_id)
            if sent.page_id:
                showing.setdefault(sent.page_id, set()).add(device_id)

        def ruled_out(page_id: str, device_id: str) -> bool:
            """A page the display's own automations rule out right now (a
            lineup step whose conditions fail, with no schedule resolving to
            it) is not refreshed there, wherever the record of it being on
            the glass came from. A display on a manual hold keeps its page:
            someone put it there on purpose. Same rules as a warm-ahead, see
            :meth:`_page_conditions_allow`."""
            if device_id in held_devices:
                return False
            return not self._page_conditions_allow(page_id, device_id, now)

        if self._deck_store is not None and self._deck_nav_store is not None:
            for deck in self._deck_store.all():
                if not deck.enabled:
                    continue
                for device_id in deck.device_ids:
                    if device_id in claimed:
                        continue
                    try:
                        rec = self._deck_nav_store.get(device_id)
                    except Exception:
                        continue
                    if rec is None or rec.get("deck_id") != deck.id:
                        continue
                    page_id = rec.get("page_id")
                    if isinstance(page_id, str) and page_id:
                        claimed.add(device_id)
                        # A priority change can be waiting for smart sync;
                        # its previous nav page must not refresh over it.
                        rotation = _deck_to_rotation(deck)
                        if rotation is not None and rotation.mode == "priority":
                            picked = self.live_step_index(rotation, now)
                            if (
                                picked is None or rotation.steps[picked].page_id != page_id
                            ) and device_id not in self._held_device_ids(rotation.id, now):
                                continue
                        if ruled_out(page_id, device_id):
                            continue
                        showing.setdefault(page_id, set()).add(device_id)

        if self._device_ids_for_page is not None:
            for rotation in self._cycle_records():
                if not rotation.enabled or not rotation.steps:
                    continue
                state = self.compute_step_state(rotation, now)
                if state is None:
                    continue
                picked = self._pick_eligible_step(rotation, state.step_index, now)
                if picked is None:
                    continue
                current_page = rotation.steps[picked].page_id
                rotation_devices: set[str] = set()
                for step in rotation.steps:
                    rotation_devices.update(self._device_ids_for_page(step.page_id) or [])
                held: dict[str, str] = {}
                if self._rotation_state_store is not None:
                    try:
                        states = self._rotation_state_store.all()
                    except Exception:
                        states = {}
                    for dev_state in states.values():
                        if (
                            dev_state.rotation_id == rotation.id
                            and dev_state.override_until is not None
                            and now < dev_state.override_until
                            and 0 <= dev_state.step_index < len(rotation.steps)
                        ):
                            held[dev_state.device_id] = rotation.steps[dev_state.step_index].page_id
                for device_id in rotation_devices:
                    if device_id in claimed:
                        continue
                    page_id = held.get(device_id, current_page)
                    showing.setdefault(page_id, set()).add(device_id)
                    claimed.add(device_id)

        if self._page_store is not None:
            try:
                pages = self._page_store.list()
            except Exception:
                pages = []
            device_ids: set[str] = set()
            for page in pages:
                device_ids.update(page.device_ids or [])
            # Authoritative source: the page whose frame was actually last pushed
            # to the device (persisted across restart in latest_renders.json).
            # Covers a device bound to SEVERAL dashboards, where a binding count
            # can't say which one is on the glass, so its page auto-updates fire.
            latest_for = getattr(self._push_factory(), "latest_render_for", None)
            if callable(latest_for):
                for device_id in device_ids:
                    if device_id in claimed:
                        continue
                    rec = latest_for(device_id)
                    pid = rec.get("page_id") if isinstance(rec, dict) else None
                    if isinstance(pid, str) and pid:
                        claimed.add(device_id)
                        # A manual push can leave a page on the glass after
                        # its lineup conditions fail. That does not authorize
                        # automatic refreshes of it.
                        if not ruled_out(pid, device_id):
                            showing.setdefault(pid, set()).add(device_id)
            # Fallback: a device never rendered yet but bound to exactly one page.
            bound_count: dict[str, int] = {}
            for page in pages:
                for device_id in page.device_ids or []:
                    bound_count[device_id] = bound_count.get(device_id, 0) + 1
            for page in pages:
                for device_id in page.device_ids or []:
                    if (
                        device_id in claimed
                        or bound_count.get(device_id, 0) != 1
                        or ruled_out(page.id, device_id)
                    ):
                        continue
                    showing.setdefault(page.id, set()).add(device_id)
                    claimed.add(device_id)
        return showing

    def _maybe_refresh_pages(self, now: datetime, paused: set[str] | None = None) -> None:
        """Re-render pages on their own ``refresh_minutes`` cadence,
        delivering only to devices currently showing them (discussion
        #140: freshness belongs to the page, not to rotation dwell).
        Nobody showing a page = no render at all. Quiet hours are
        respected via the push's own gating. Displays in ``paused`` are left
        out; a page only they show stays due and refreshes after the pause."""
        if self._page_store is None:
            return
        try:
            pages = self._page_store.list()
        except Exception:
            return
        tz = self._tz_provider()
        due = [
            p
            for p in pages
            if getattr(p, "refresh_minutes", 0) > 0
            and not getattr(p, "archived", False)
            and _refresh_slot(now, p.refresh_minutes, tz)
            > _refresh_slot(
                datetime.fromtimestamp(self._page_last_refresh.get(p.id, 0.0), UTC),
                p.refresh_minutes,
                tz,
            )
        ]
        if not due:
            return
        showing = self._devices_showing_pages(now)
        paused = self._paused_or_read(now, paused)
        for page in due:
            devices = (showing.get(page.id) or set()) - paused
            if not devices:
                continue
            result = self._push_factory().push(
                page.id,
                device_ids=devices,
                respect_quiet_hours=True,
                source="page_refresh",
            )
            with self._lock:
                self._page_last_refresh[page.id] = now.timestamp()
            logger.info(
                "page refresh: page=%s devices=%s (%s)",
                page.id,
                ",".join(sorted(devices)),
                result.status,
            )

    def refresh_pages_for_update(
        self,
        page_ids: set[str],
        *,
        source: str,
        now: datetime | None = None,
        failure_backoff_seconds: int = 0,
        defer_during_quiet: bool = False,
        paused: set[str] | None = None,
    ) -> set[str]:
        """Refresh invalidated pages without choosing or advancing content.

        Active pages reuse the normal page-refresh delivery path: resolve the
        devices already showing each page, respect quiet hours, and let
        PushManager's latest-wins/no-change handling apply. Affected inactive
        Deck pages are only re-warmed for their bound devices, never promoted.

        The returned page ids completed every applicable live push and deck
        warm. A page blocked by quiet hours is deliberately absent so a daily
        placement schedule remains due and retries after quiet hours end.
        Scheduled callers can request a failure backoff and quiet preflight;
        one-shot data-change callers keep their established delivery behavior.
        Displays whose automation is paused are left out: the tick passes the
        set it already read, a one-shot caller leaves ``paused`` unset and it
        is read here.
        """
        if self._page_store is None or not page_ids:
            return set()
        now = now or datetime.now(UTC)
        try:
            known_page_ids = {page.id for page in self._page_store.list()}
        except Exception:
            return set()
        affected = page_ids & known_page_ids
        if not affected:
            return set()

        showing = self._devices_showing_pages(now)
        paused = self._paused_or_read(now, paused)
        pusher = self._push_factory()
        completed = set(affected)
        deferred: set[str] = set()
        for page_id in sorted(affected):
            showing_now = showing.get(page_id) or set()
            devices = showing_now - paused
            if not devices:
                if showing_now:
                    # Only paused displays show it: not done, retry after.
                    completed.discard(page_id)
                    deferred.add(page_id)
                continue
            retry_key = (source, page_id)
            if failure_backoff_seconds > 0:
                with self._lock:
                    retry_after = self._page_update_retry_after.get(retry_key, 0.0)
                if now.timestamp() < retry_after:
                    completed.discard(page_id)
                    deferred.add(page_id)
                    continue

            # Avoid calling PushManager while every live target is quiet. Its
            # normal quiet path writes an Events row, so a 30-second scheduler
            # tick would otherwise flood History all night. This cheap preflight
            # remains eligible every tick and therefore fires immediately when
            # the quiet window ends.
            quiet_check = getattr(pusher, "device_in_quiet_hours", None)
            if (
                defer_during_quiet
                and callable(quiet_check)
                and all(quiet_check(device_id) for device_id in devices)
            ):
                completed.discard(page_id)
                deferred.add(page_id)
                continue
            try:
                result = pusher.push(
                    page_id,
                    device_ids=devices,
                    respect_quiet_hours=True,
                    source=source,
                )
            except Exception:
                completed.discard(page_id)
                deferred.add(page_id)
                if failure_backoff_seconds > 0:
                    with self._lock:
                        self._page_update_retry_after[retry_key] = (
                            now.timestamp() + failure_backoff_seconds
                        )
                logger.exception("%s page refresh failed page=%s", source, page_id)
                continue
            # Preserve the established data-change/page-cadence interaction:
            # any push attempt that returned a result resets the cadence clock.
            with self._lock:
                self._page_last_refresh[page_id] = now.timestamp()
            if result.status in ("sent", "no_change"):
                with self._lock:
                    self._page_update_retry_after.pop(retry_key, None)
            else:
                completed.discard(page_id)
                deferred.add(page_id)
                if result.status != "quiet" and failure_backoff_seconds > 0:
                    with self._lock:
                        self._page_update_retry_after[retry_key] = (
                            now.timestamp() + failure_backoff_seconds
                        )
            logger.info(
                "%s refresh: page=%s devices=%s (%s)",
                source,
                page_id,
                ",".join(sorted(devices)),
                result.status,
            )

        if self._deck_store is None:
            return completed
        warm = getattr(pusher, "warm_deck_page", None)
        if not callable(warm):
            return completed
        warm_targets: dict[tuple[str, str], set[str]] = {}
        for deck in self._deck_store.all():
            if not deck.enabled or not deck.device_ids:
                continue
            for deck_page in deck.pages:
                page_id = deck_page.page_id
                if page_id not in affected:
                    continue
                if deck.renders_on_request(page_id):
                    # "When requested" (#642): never drawn ahead; the press
                    # that asks for the page renders it with the new data.
                    continue
                active_devices = showing.get(page_id) or set()
                for device_id in deck.device_ids:
                    if device_id in active_devices:
                        continue
                    if device_id in paused or not self.automation_page_eligible(
                        page_id, device_id, now=now
                    ):
                        # Nobody would see this warm. The update still counts
                        # as handled: leaving it open would re-send the page
                        # to the displays showing it on every tick.
                        continue
                    warm_targets.setdefault((page_id, device_id), set()).add(deck.id)
        with self._deck_warm_lock:
            for (page_id, device_id), deck_ids in sorted(warm_targets.items()):
                if page_id in deferred:
                    continue
                retry_key = (source, page_id)
                try:
                    warmed = warm(page_id, device_id)
                except Exception:
                    completed.discard(page_id)
                    if failure_backoff_seconds > 0:
                        with self._lock:
                            self._page_update_retry_after[retry_key] = (
                                now.timestamp() + failure_backoff_seconds
                            )
                    logger.exception(
                        "%s deck warm failed decks=%s page=%s device=%s",
                        source,
                        ",".join(sorted(deck_ids)),
                        page_id,
                        device_id,
                    )
                    continue
                if warmed is False:
                    completed.discard(page_id)
                    if failure_backoff_seconds > 0:
                        with self._lock:
                            self._page_update_retry_after[retry_key] = (
                                now.timestamp() + failure_backoff_seconds
                            )
                    continue
                for deck_id in deck_ids:
                    key = f"{deck_id}\x00{device_id}\x00{page_id}"
                    self._deck_last_warm[key] = now.timestamp()
        with self._lock:
            for page_id in completed:
                self._page_update_retry_after.pop((source, page_id), None)
        return completed

    def _widget_schedule_records(self) -> list[ScheduledPlacement]:
        """Load currently supported placement schedules defensively."""
        if self._page_store is None or self._plugin_registry is None:
            return []
        try:
            return scheduled_placements(self._page_store.list(), self._plugin_registry())
        except Exception:
            logger.exception("widget schedule resolution failed")
            return []

    def _maybe_refresh_scheduled_widgets(
        self, now: datetime, paused: set[str] | None = None
    ) -> None:
        """Run due daily placement refreshes with Schedule-style gating."""
        records = self._widget_schedule_records()
        active_keys = {record.key for record in records}
        now_ts = now.timestamp()
        with self._lock:
            for key in list(self._widget_schedule_first_seen):
                if key not in active_keys:
                    self._widget_schedule_first_seen.pop(key, None)
                    self._widget_schedule_last_fired.pop(key, None)
            for key in active_keys:
                self._widget_schedule_first_seen.setdefault(key, now_ts)

        tz = self._tz_provider()
        due_by_page: dict[str, list[ScheduledPlacement]] = {}
        for record in records:
            at = record.schedule.at
            fires_at = _parse_hhmm(at) if at is not None else time(0, 0)
            with self._lock:
                first_seen = self._widget_schedule_first_seen.get(record.key)
                last = self._widget_schedule_last_fired.get(record.key)
            if _daily_is_due(
                now,
                tz,
                fires_at,
                first_seen=first_seen,
                last_fired=last,
            ):
                due_by_page.setdefault(record.page_id, []).append(record)

        if not due_by_page:
            return
        completed = self.refresh_pages_for_update(
            set(due_by_page),
            source="widget_schedule",
            now=now,
            failure_backoff_seconds=UPDATE_REFRESH_FAILURE_BACKOFF_SECONDS,
            defer_during_quiet=True,
            paused=paused,
        )
        with self._lock:
            for page_id in completed:
                for record in due_by_page[page_id]:
                    self._widget_schedule_last_fired[record.key] = now_ts

    def _maybe_return_decks_home(self, now: datetime, paused: set[str] | None = None) -> None:
        """Return idle deck panels to the home card (deck editor's
        "returns to home after N min" behaviour).

        For each enabled deck with a home timeout: any bound device
        whose nav record shows a non-home page and no interaction for
        the timeout gets the home page promoted (pre-rendered frame,
        zero render cost) or pushed, and its nav record moved to home.
        The nav record's ``updated_at`` refreshes on every navigation
        and every device report, so the timer counts from the last
        button press or tap, matching the editor copy. Devices with no
        nav record never had a manual position and are left alone."""
        if self._deck_store is None or self._deck_nav_store is None:
            return
        paused = self._paused_or_read(now, paused)
        states = self._hold_states()
        sent_held = self._sent_held(now, states)
        selected = self._lineup_overrides(states)
        for deck in self._deck_store.all():
            if not deck.enabled or deck.home_timeout_minutes <= 0 or not deck.device_ids:
                continue
            for device_id in deck.device_ids:
                if selected.get(device_id, deck.id) != deck.id:
                    continue
                if device_id in paused:
                    continue  # returns home once the display's pause is over
                if device_id in sent_held:
                    # Someone sent this display a picture and asked for it
                    # to stay (#663); it returns home once that hold is over.
                    continue
                # Read the position, deliver and record under the display's
                # navigation lock, so a button press or Home Assistant's
                # Next / Previous can't interleave with the return.
                with navigation_locked(self._deck_nav_store, [device_id]):
                    self._return_device_home(deck, device_id, now)

    def _return_device_home(self, deck: Deck, device_id: str, now: datetime) -> None:
        """One display's home return (see :meth:`_maybe_return_decks_home`);
        the caller holds its navigation lock."""
        if self._deck_nav_store is None:
            return
        home = deck.resolved_home_page_id
        try:
            rec = self._deck_nav_store.get(device_id)
        except Exception:
            return
        if rec is None or rec.get("deck_id") != deck.id or rec.get("page_id") == home:
            return
        updated_at = rec.get("updated_at")
        if not isinstance(updated_at, (int, float)):
            return
        if now.timestamp() - float(updated_at) < deck.home_timeout_minutes * 60:
            return
        pusher = self._push_factory()
        # Timer-driven, not user-initiated: respect quiet hours on BOTH
        # paths. The push fallback gates itself, but the promote fast path
        # would silently repaint a sleeping panel, so check before touching
        # the live slot; the return simply lands after the window ends.
        quiet_check = getattr(pusher, "device_in_quiet_hours", None)
        if callable(quiet_check) and quiet_check(device_id):
            return
        promoter = getattr(pusher, "promote_deck_page", None)
        promoted = callable(promoter) and promoter(device_id, home, extra={"deck_id": deck.id})
        if not promoted:
            result = pusher.push(
                home,
                device_ids={device_id},
                respect_quiet_hours=True,
                source="deck",
            )
            if result.status not in DELIVERED_STATUSES:
                return  # the panel didn't move: retry next tick, nav untouched
        self._deck_nav_store.set(device_id, deck.id, home)
        self._catchup_satisfied({device_id})
        logger.info(
            "deck home return: device=%s deck=%s -> %s (%s)",
            device_id,
            deck.id,
            home,
            "promoted" if promoted else "pushed",
        )
        if self._event_log is not None:
            self._event_log.record(
                type="deck",
                source="deck",
                target=deck.id,
                status="sent",
                extra={"home_return_device": device_id, "page_id": home},
            )

    def _fire_cycle(
        self,
        rotation: Rotation,
        step_index: int,
        now: datetime,
        paused: set[str] | None = None,
        *,
        only_device: str | None = None,
        at_wake: bool = False,
    ) -> None:
        if rotation.mode != "priority":
            try:
                self._fire_cycle_locked(rotation, step_index, now, paused)
            finally:
                self._settle_ahead(rotation.id, now)
            return
        with self._priority_lock:
            state = self.compute_step_state(rotation, now)
            picked = self._pick_eligible_step(rotation, state.step_index, now) if state else None
            if picked is None:
                return
            step_index = picked
            self._fire_cycle_locked(
                rotation, step_index, now, paused, only_device=only_device, at_wake=at_wake
            )

    def _settle_ahead(self, rotation_id: str, now: datetime) -> None:
        """After a fire the find pass aimed ahead of a boundary: when the
        fire was recorded, the window that boundary opens counts as served."""
        with self._lock:
            ahead = self._cycle_ahead_at.pop(rotation_id, None)
            if ahead is None:
                return
            if self._rotation_last_pushed_at.get(rotation_id) == now.timestamp():
                self._rotation_served_ahead[rotation_id] = ahead.timestamp()

    def _fire_step_state(self, rotation: Rotation, now: datetime) -> StepState | None:
        """The dwell window a fire belongs to: the one ``now`` is in, or the
        one about to open when the find pass sent the step ahead of it."""
        with self._lock:
            ahead = self._cycle_ahead_at.get(rotation.id)
        return self.compute_step_state(rotation, ahead if ahead is not None else now)

    def _fire_cycle_locked(
        self,
        rotation: Rotation,
        step_index: int,
        now: datetime,
        paused: set[str] | None,
        *,
        only_device: str | None = None,
        at_wake: bool = False,
    ) -> None:
        """Fire one due cycle record (#167 decommission). A cycle backed by a
        deck with explicit bindings advances each panel deck-style: promoted
        pre-warmed frames when available, nav record updates, per-device
        transition state, and manually-held panels skipped until their hold
        lapses (the rejoin pass brings them back). Everything else, unbound
        cycles included (page-binding fall-through), fires rotation-style."""
        deck = self._deck_store.get(rotation.id) if self._deck_store is not None else None
        if (
            deck is None
            or deck.advance == "manual"
            or deck.advance_trigger != "cycle"
            or not deck.device_ids
            or self._deck_nav_store is None
        ):
            with self._lock:
                prev_step = self._rotation_last_step.get(rotation.id)
            self._fire_rotation(rotation, step_index, now, respect_quiet_hours=True, paused=paused)
            # Record which window that fire belonged to, so the min-hold
            # gate measures from the window and a tick landing seconds late
            # can't swallow the next one (#167). ``_fire_rotation`` records
            # it for a sent step; this also covers the fires it only stamps
            # the moment for (every display held or paused).
            scheduled_state = self._fire_step_state(rotation, now)
            if scheduled_state is not None:
                with self._lock:
                    if self._rotation_last_pushed_at.get(rotation.id) == now.timestamp():
                        self._note_cycle_window_locked(
                            rotation.id,
                            prev_step,
                            step_index,
                            scheduled_state.step_started_at.timestamp(),
                        )
            return
        state = self._fire_step_state(rotation, now)
        if state is None:
            return  # window closed between find and fire; next tick recovers
        with self._lock:
            retry_window, attempts = self._cycle_retry.get(rotation.id, (0.0, 0))
        if retry_window == state.step_started_at.timestamp() and attempts >= _CYCLE_SEND_ATTEMPTS:
            return
        reasons = self._hold_reasons(rotation.id, now)
        on_pause = self._paused_or_read(now, paused) & set(deck.device_ids)
        reasons |= self._wait_for_min_hold(
            rotation, set(deck.device_ids) - on_pause - reasons.keys(), now
        )
        held = set(reasons)
        failed: set[str] = set()
        fired = self._fire_deck_advance(
            deck,
            rotation,
            rotation.steps[step_index].page_id,
            state,
            now,
            held=reasons,
            paused=on_pause,
            failed=failed,
            only_device=only_device,
            at_wake=at_wake,
        )
        window_start = state.step_started_at.timestamp()
        if failed:
            # A panel's push failed. Leave the window unrecorded so the next
            # tick finds it due again, as the unbound path does; panels that
            # already took the frame are skipped by their own per-display
            # record, so a retry doesn't send twice. Held, paused, quiet and
            # min-hold skips are deliberate and stay recorded below.
            #
            # Only a few times per window, though: a display that is switched
            # off or a dashboard that won't render fails the same way on every
            # 30 s tick, and each try costs a render, a warning and a History
            # row. After the last try the window is recorded as spent and the
            # next window starts afresh.
            with self._lock:
                seen_window, attempts = self._cycle_retry.get(rotation.id, (window_start, 0))
                attempts = attempts + 1 if seen_window == window_start else 1
                self._cycle_retry[rotation.id] = (window_start, attempts)
                self._rotation_last_status[rotation.id] = "failed"
                self._rotation_last_reason[rotation.id] = (
                    f"push failed for {', '.join(sorted(failed))}"
                )
            if attempts < _CYCLE_SEND_ATTEMPTS:
                return
        if rotation.mode == "priority" and not fired and not failed:
            return
        with self._lock:
            if not failed:
                self._cycle_retry.pop(rotation.id, None)
            # Arm the same transition / min-hold gates rotations use so the
            # find pass stays one code path for every cycle record.
            prev_step = self._rotation_last_step.get(rotation.id)
            self._rotation_last_step[rotation.id] = step_index
            self._rotation_last_pushed_at[rotation.id] = now.timestamp()
            self._note_cycle_window_locked(rotation.id, prev_step, step_index, window_start)
            if failed:
                pass  # gave up on this window; the card keeps saying "failed"
            elif fired:
                self._rotation_last_status[rotation.id] = "sent"
                self._rotation_last_reason[rotation.id] = None
            elif (held or on_pause) and all(
                device_id in held or device_id in on_pause for device_id in deck.device_ids
            ):
                # Every panel is mid-hold, so the lineup card should say
                # "held" rather than keep showing the last successful send.
                self._rotation_last_status[rotation.id] = "held"
                self._rotation_last_reason[rotation.id] = _all_held_reason(
                    reasons[d] for d in deck.device_ids if d in reasons
                )

    def _note_cycle_window_locked(
        self, rotation_id: str, prev_step: int | None, step_index: int, window_start: float
    ) -> None:
        """Record the dwell window a clock-chosen fire belonged to, as the
        base the min-hold gate measures the next advance from. Caller holds
        the lock.

        Only when the fire changed the step (or no base is known yet). A
        step re-firing onto itself is a refresh of what is already up, and
        the hold counts from when the dashboard went up, not from its last
        refresh (#632)."""
        if prev_step == step_index and rotation_id in self._rotation_last_window_start:
            return
        self._rotation_last_window_start[rotation_id] = window_start

    def _fire_timed(
        self, schedule: Schedule, now: datetime, paused: set[str] | None = None
    ) -> None:
        """Fire one due timed record. A record backed by a bound interval /
        daily trigger deck targets that deck's panels; anything else keeps
        the classic schedule delivery (the page's own bound devices)."""
        deck = self._deck_store.get(schedule.id) if self._deck_store is not None else None
        device_filter: set[str] | None = None
        if (
            deck is not None
            and deck.advance == "timer"
            and deck.advance_trigger != "cycle"
            and deck.device_ids
        ):
            device_filter = set(deck.device_ids)
        # A hold set by a send (#663) keeps an interval or daily lineup off
        # the display too, as it does a cycling lineup's steps. Without this
        # a "keep one dashboard fresh" refresh replaced the picture at its
        # next slot, though the send had been told it was held. Nothing is
        # caught up when the hold ends: the display takes the lineup again
        # at its next slot, as a held display takes the next step.
        states = self._hold_states()
        overridden = {
            d for d, selected in self._lineup_overrides(states).items() if selected != schedule.id
        }
        outranked = self._outranked(schedule.priority, now, states)
        served = set(self._pass_served or ())
        held = set(self._sent_held(now, states)) | overridden | outranked | served
        if schedule.type == "interval":
            targets = (
                device_filter if device_filter is not None else self._page_devices(schedule.page_id)
            )
            waiting = {
                d
                for d in targets - held
                if (self._min_hold_until(d, now, against=(schedule.id, schedule.priority)))
                is not None
            }
            if waiting and targets <= held | waiting:
                return  # still due: it goes out when the minimum hold ends
            if targets & outranked and targets <= held:
                # Still due too: it goes out when the higher priority stops.
                with self._lock:
                    self._last_status[schedule.id] = "held"
                    self._last_reason[schedule.id] = _OUTRANKED
                return
            held |= waiting
        exclude: set[str] | None = None
        if held:
            targets = (
                device_filter if device_filter is not None else self._page_devices(schedule.page_id)
            )
            for device_id in sorted(targets & held):
                reason = (
                    "lineup override"
                    if device_id in overridden
                    else _OUTRANKED
                    if device_id in outranked
                    else _SERVED
                    if device_id in served
                    else "held by a send"
                )
                self._log_deck_skip(device_id, schedule.id, schedule.page_id, reason)
            if targets and targets <= held:
                # Every display is held: the slot counts, so it is not tried
                # again on every tick, and the next one comes round as usual.
                with self._lock:
                    self._last_fired[schedule.id] = now.timestamp()
                    self._last_status[schedule.id] = "held"
                    self._last_reason[schedule.id] = (
                        "all displays held or following a lineup override"
                        if targets & overridden
                        else _OUTRANKED
                        if targets & outranked
                        else _SERVED
                        if targets & served
                        else "every display is held by a send"
                    )
                return
            if device_filter is not None:
                device_filter = device_filter - held
            else:
                exclude = held
        self._fire(
            schedule,
            now,
            respect_quiet_hours=True,
            device_ids=device_filter,
            nav_deck=deck if device_filter is not None else None,
            paused=self._paused_or_read(now, paused),
            exclude_device_ids=exclude,
        )

    def _fire_deck_advance(
        self,
        deck: Deck,
        rot: Rotation,
        target: str,
        state: StepState,
        now: datetime,
        *,
        held: dict[str, str] | None = None,
        paused: set[str] | None = None,
        only_device: str | None = None,
        failed: set[str] | None = None,
        fresh: bool = False,
        at_wake: bool = False,
    ) -> bool:
        """Advance one bound timer deck's panels to the target page. Pushes
        only at a step transition (or a new dwell window, for a keep-fresh
        single page), so a manual tap in ``both`` mode holds until the next
        boundary, matching rotation behaviour. ``held`` panels (manual hold
        still active) are skipped; the rejoin pass returns them. ``paused``
        panels (a per-display pause) are skipped too, quietly, since the
        tick comes round every 30 s; the pause's end brings them back.
        ``only_device`` limits the advance to one panel (a pause catch-up).
        ``failed``, when given, collects the panels whose push failed (not
        quiet-hours or other deliberate skips).
        Returns whether any panel took the frame."""
        fired_any = False
        for device_id in deck.device_ids:
            if only_device is not None and device_id != only_device:
                continue
            if paused and device_id in paused:
                logger.debug(
                    "deck timer advance skipped: device=%s deck=%s -> %s (display paused)",
                    device_id,
                    deck.id,
                    target,
                )
                continue
            if held and device_id in held:
                # A button / touch page-away still inside its hold. Say so:
                # the tick records the window as handled either way, and a
                # panel skipped in silence reads as a frozen display.
                self._log_deck_skip(device_id, deck.id, target, held[device_id])
                continue
            key = f"{deck.id}:{device_id}"
            with self._lock:
                last = self._deck_last_advance.get(key)
                last_at = self._deck_last_advance_at.get(key)
            if last == target:
                # Same page: re-fire only when a new dwell window has begun
                # (keep-fresh), matching a single-step rotation.
                if last_at is not None and last_at >= state.step_started_at.timestamp():
                    continue
            elif rot.min_hold_minutes > 0 and last_at is not None:
                # Same split as the find pass: a boundary-crossing advance
                # is held window-to-window (so a hold longer than the dwell
                # still slows the cycle, while one equal to it swallows
                # nothing), a within-window change is a condition flap and
                # is held from the last paint (#167).
                min_hold_s = rot.min_hold_minutes * 60
                window_start = state.step_started_at.timestamp()
                if rot.mode == "priority" and now.timestamp() < last_at + min_hold_s:
                    self._priority_recheck_at(last_at + min_hold_s)
                    self._log_deck_skip(device_id, deck.id, target, "min-hold")
                    continue
                if rot.mode != "priority" and last_at < window_start:
                    base = self._deck_last_advance_window.get(key, last_at)
                    if window_start < base + min_hold_s:
                        self._log_deck_skip(device_id, deck.id, target, "min-hold")
                        continue  # min-hold anti-flap
                elif rot.mode != "priority" and now.timestamp() < last_at + min_hold_s:
                    self._log_deck_skip(device_id, deck.id, target, "min-hold")
                    continue  # min-hold anti-flap
            if (
                not at_wake
                and rot.smart_sync
                and self._smart_sync_should_wait(
                    target,
                    rot.smart_sync_lead_s,
                    now,
                    device_ids=[device_id] if rot.mode == "priority" else deck.device_ids,
                )
            ):
                self._log_deck_skip(device_id, deck.id, target, "smart-sync wait")
                continue
            with navigation_locked(self._deck_nav_store, [device_id]):
                # Delivery and the nav record happen together under the
                # display's navigation lock, so a button press or Home
                # Assistant's Next / Previous can't land in between.
                if self._advance_device(
                    deck, target, state, now, device_id, key, failed, fresh=fresh, paused=paused
                ):
                    fired_any = True
        return fired_any

    def _advance_device(
        self,
        deck: Deck,
        target: str,
        state: StepState,
        now: datetime,
        device_id: str,
        key: str,
        failed: set[str] | None = None,
        *,
        fresh: bool = False,
        paused: set[str] | None = None,
    ) -> bool:
        """Deliver one lineup advance to one display and record it (see
        :meth:`_fire_deck_advance`); the caller holds its navigation
        lock. True when the panel took the frame; a failed push adds the
        display to ``failed``."""
        pusher = self._push_factory()
        quiet_check = getattr(pusher, "device_in_quiet_hours", None)
        if callable(quiet_check) and quiet_check(device_id):
            self._log_deck_skip(device_id, deck.id, target, "quiet hours")
            self._note_quiet_skip({device_id}, now)
            return False
        if not self.automatic_delivery_eligible(target, device_id, "deck", now=now, paused=paused):
            self._log_deck_skip(device_id, deck.id, target, "selection changed")
            return False
        promoter = getattr(pusher, "promote_deck_page", None)
        promoted = (
            not fresh
            and callable(promoter)
            and not self._warm_frame_is_stale(
                pusher, deck, device_id, target, now, state.step_started_at.timestamp()
            )
            and promoter(device_id, target, extra={"deck_id": deck.id})
        )
        if not promoted:
            result = pusher.push(
                target, device_ids={device_id}, respect_quiet_hours=True, source="deck"
            )
            if result.status not in DELIVERED_STATUSES:
                # Retry next tick; don't record the transition (or the
                # nav position: the panel is still on its previous
                # page). Surface it though: a page that fails every time
                # its window comes round leaves the panel holding the
                # previous one, which reads as "the deck skips that
                # dashboard" rather than "that dashboard won't render"
                # (#167).
                reason = result.error or f"push {result.status}"
                # ``superseded`` is left out: a newer send already replaced
                # this one, so there is nothing to try again.
                if failed is not None and result.status in ("failed", "busy"):
                    failed.add(device_id)
                logger.warning(
                    "deck timer advance failed: device=%s deck=%s -> %s (%s)",
                    device_id,
                    deck.id,
                    target,
                    reason,
                )
                if self._event_log is not None:
                    self._event_log.record(
                        type="deck",
                        source="deck",
                        target=deck.id,
                        status="failed" if result.status == "failed" else str(result.status),
                        extra={
                            "timer_advance_device": device_id,
                            "page_id": target,
                            "error": reason,
                        },
                    )
                return False
        self._deck_nav_store.set(device_id, deck.id, target)
        refreshed = self._deck_last_advance.get(key) == target
        self._note_shown(
            {device_id},
            deck.id,
            deck.advance_priority,
            deck.advance_min_hold_minutes,
            now,
            refreshed=refreshed,
        )
        with self._lock:
            # The window base moves only when the dashboard does: a re-fire
            # of the one already up is a refresh and must not restart the
            # hold (#632).
            if self._deck_last_advance.get(key) != target or (
                key not in self._deck_last_advance_window
            ):
                self._deck_last_advance_window[key] = state.step_started_at.timestamp()
            self._deck_last_advance[key] = target
            self._deck_last_advance_at[key] = now.timestamp()
            if not promoted:
                # A fresh delivery already paid for this render. Don't warm
                # it again in the same tick, including after a pause catch-up.
                self._deck_last_warm[f"{deck.id}\x00{device_id}\x00{target}"] = now.timestamp()
        logger.info(
            "deck timer advance: device=%s deck=%s -> %s (%s)",
            device_id,
            deck.id,
            target,
            "promoted" if promoted else "pushed",
        )
        if self._event_log is not None:
            # A promote writes its own History row (PushManager.promote_deck_page).
            self._event_log.record(
                type="deck",
                source="deck",
                target=deck.id,
                status="sent",
                extra={"timer_advance_device": device_id, "page_id": target},
            )
        return True

    @staticmethod
    def _log_deck_skip(device_id: str, deck_id: str, target: str, reason: str) -> None:
        """One line per skipped advance. Each skip leaves the panel on its
        previous frame, and ``_fire_cycle`` still records the window as
        handled, so without this the log of a panel that never moved on
        reads as if nothing was ever due."""
        logger.info(
            "deck timer advance skipped: device=%s deck=%s -> %s (%s)",
            device_id,
            deck_id,
            target,
            reason,
        )

    @staticmethod
    def _warm_frame_is_stale(
        pusher: Any,
        deck: Deck,
        device_id: str,
        page_id: str,
        now: datetime,
        window_start: float | None = None,
    ) -> bool:
        """True when the pre-warmed frame for ``page_id`` is older than twice
        the page's warm cadence. A healthy warm is at most one cadence plus a
        tick old when the advance comes round, so anything past that means
        the background warms have been failing; promoting it would flip the
        panel to a frame that is already hours stale, which is exactly what a
        person sees as "the display is frozen".

        A page with cadence 0 is never re-warmed, so nothing keeps its saved
        frame young: one drawn once (a display asking for the lineup's
        frames, a send) would be promoted at every turn from then on, and
        the dashboard would never be drawn again. Such a frame is stale
        unless it was drawn inside the turn being sent (``window_start``,
        the start of that dwell window)."""
        render_for = getattr(pusher, "deck_render_for", None)
        if not callable(render_for):
            return False
        info = render_for(device_id, page_id)
        if not isinstance(info, dict):
            return False
        rendered = info.get("timestamp")
        if not isinstance(rendered, (int, float)) or rendered <= 0:
            return False
        page = next((p for p in deck.pages if p.page_id == page_id), None)
        cadence_min = page.effective_refresh_minutes(deck.refresh_interval_minutes) if page else 0
        if cadence_min <= 0:
            return window_start is not None and float(rendered) < window_start
        age_s = now.timestamp() - float(rendered)
        if age_s <= 2 * cadence_min * 60:
            return False
        logger.warning(
            "deck frame for page=%s device=%s is %.0f min old (warm cadence %d min); "
            "rendering live instead of promoting it",
            page_id,
            device_id,
            age_s / 60,
            cadence_min,
        )
        return True

    def warm_ahead_status(self) -> dict[str, dict[str, float]]:
        """What warm-ahead has learned: per page, the settle time seen and
        the lead it now uses."""
        return self._warm_ahead.status()

    def _page_name(self, page_id: str) -> str:
        """The page's name for a job-tray card, or ''."""
        try:
            page = self._page_store.get(page_id) if self._page_store is not None else None
        except Exception:
            return ""
        return str(getattr(page, "name", "") or "")

    def _maybe_warm_ahead(self, now: datetime) -> None:
        """Kick a background warm-ahead pass unless one is already running."""
        if self._page_store is None or self._plugin_registry is None:
            return
        if not self._warm_ahead_lock.acquire(blocking=False):
            return

        def _run() -> None:
            try:
                self._warm_ahead_pass(now)
            except Exception:
                logger.exception("warm-ahead pass failed")
            finally:
                self._warm_ahead_lock.release()

        threading.Thread(target=_run, name="tesserae-warm-ahead-pass", daemon=True).start()

    def _warm_ahead_pass(self, now: datetime) -> int:
        """Start a warm for every projected fire, on every display, of a page
        whose widgets ask for one, when the fire is within the page's lead.
        Timed records and rotation steps come from the same projection the
        device timeline shows; a page's own refresh cadence is projected
        here. Returns how many warms started."""
        if self._page_store is None or self._plugin_registry is None:
            return 0
        registry = self._plugin_registry()
        if registry is None:
            return 0
        try:
            pages = [p for p in self._page_store.list() if not getattr(p, "archived", False)]
        except Exception:
            return 0
        wants = {p.id: page_warm_ahead_s(p, registry) for p in pages}
        wants = {page_id: lead for page_id, lead in wants.items() if lead > 0}
        if not wants:
            return 0
        now_ts = now.timestamp()
        started = 0
        devices: set[str] = set()
        for p in pages:
            if p.id in wants:
                devices.update(p.device_ids or ())
        for device_id in sorted(devices):
            try:
                events = self.upcoming_for_device(device_id, now=now, hours=1, limit=12)
            except Exception:
                logger.exception("warm ahead: projection failed for %s", device_id)
                continue
            for event in events:
                page_id = event.dashboard_id
                if (
                    page_id
                    and page_id in wants
                    and event.scheduled_at > now
                    and self._warm_ahead.consider(
                        page_id, event.scheduled_at.timestamp(), wants[page_id], now_ts
                    )
                ):
                    started += 1
        tz = self._tz_provider()
        showing: dict[str, set[str]] | None = None
        for p in pages:
            minutes = getattr(p, "refresh_minutes", 0) or 0
            if p.id not in wants or minutes <= 0:
                continue
            if showing is None:
                showing = self._devices_showing_pages(now)
            if not showing.get(p.id):
                continue
            period = minutes * 60
            offset = now.astimezone(tz).utcoffset()
            offset_s = offset.total_seconds() if offset else 0.0
            next_ts = (_refresh_slot(now, minutes, tz) + 1) * period - offset_s
            if self._warm_ahead.consider(p.id, next_ts, wants[p.id], now_ts):
                started += 1
        return started

    def _maybe_warm_decks(self, now: datetime) -> None:
        """Kick a background deck-warm pass unless one is already running, so a
        slow warm never blocks the tick or stacks up."""
        if self._deck_store is None:
            return
        if not self._deck_warm_lock.acquire(blocking=False):
            return

        def _run() -> None:
            try:
                self._warm_decks(now)
            finally:
                self._deck_warm_lock.release()

        threading.Thread(target=_run, name="tesserae-deck-warm", daemon=True).start()

    def _warm_decks(self, now: datetime) -> None:
        """Re-warm each enabled deck's pages for its bound devices, each page on
        its own effective cadence (per-page override, else the deck default; 0
        means don't periodically re-warm that page, which covers both "off"
        and "When requested"). Silent: warming stamps a side cache and never
        repaints a device's live frame."""
        if self._deck_store is None:
            return
        pusher = self._push_factory()
        warm = getattr(pusher, "warm_deck_page", None)
        if not callable(warm):
            return
        now_ts = now.timestamp()
        for deck in self._deck_store.all():
            if not deck.enabled or not deck.device_ids:
                continue
            # Pages sharing an effective cadence, for the first-pass stagger
            # below: same-interval siblings are the ones that would otherwise
            # re-warm in lockstep forever.
            cadence_peers: dict[int, int] = {}
            for page in deck.pages:
                interval = page.effective_refresh_minutes(deck.refresh_interval_minutes)
                if interval > 0:
                    cadence_peers[interval] = cadence_peers.get(interval, 0) + 1
            for device_id in deck.device_ids:
                cadence_pos: dict[int, int] = {}
                for page in deck.pages:
                    interval = page.effective_refresh_minutes(deck.refresh_interval_minutes)
                    if interval <= 0:
                        continue
                    pos = cadence_pos.get(interval, 0)
                    cadence_pos[interval] = pos + 1
                    key = f"{deck.id}\x00{device_id}\x00{page.page_id}"
                    last = self._deck_last_warm.get(key)
                    if last is not None and now_ts - last < interval * 60:
                        continue
                    if not self.automation_page_eligible(page.page_id, device_id, now=now):
                        # Unseen for now; left unstamped so it warms as soon
                        # as the display or its conditions come back.
                        continue
                    try:
                        warm(page.page_id, device_id)
                    except Exception:
                        logger.exception(
                            "deck warm failed deck=%s page=%s device=%s",
                            deck.id,
                            page.page_id,
                            device_id,
                        )
                    if last is None:
                        # First sighting (fresh start): every page warms in this
                        # pass, and stamping same-cadence siblings all with
                        # ``now`` would keep them re-warming in lockstep forever
                        # (History then reads as N identical rows on a grid,
                        # discussion #266). Backdate each stamp by its position
                        # among its cadence peers so the next due times spread
                        # across the interval instead of landing together.
                        offset_s = (pos * interval * 60.0) / cadence_peers[interval]
                        self._deck_last_warm[key] = now_ts - offset_s
                    else:
                        self._deck_last_warm[key] = now_ts

    def compute_step_state(
        self, rotation: Rotation, now: datetime | None = None
    ) -> StepState | None:
        """Resolve the current step + dwell-window edges, with any
        in-memory force-step override in effect. The deterministic
        free ``compute_current_step`` is the no-override version;
        callers that want override-aware state (the scheduler tick,
        the rotations UI) should use this method."""
        now = now or datetime.now(UTC)
        tz = self._tz_provider()
        with self._lock:
            forced = self._rotation_force_state.get(rotation.id)
        state = _compute_step_state(rotation, now, tz, forced=forced)
        # If the override is no longer in effect (the deterministic
        # anchor caught up or rolled past it) we GC it so memory
        # doesn't accumulate stale overrides across days.
        if forced is not None and (state is None or state.forced_at is None):
            with self._lock:
                if self._rotation_force_state.get(rotation.id) == forced:
                    self._rotation_force_state.pop(rotation.id, None)
        return state

    def force_step(
        self,
        rotation: Rotation,
        step_index: int,
        now: datetime | None = None,
    ) -> StepState | None:
        """Record a manual "play step ``step_index`` now" override and
        return the resulting StepState (or ``None`` if the rotation
        isn't active right now). The override re-bases the cycle so
        ``step_index`` starts at ``now``; subsequent steps follow at
        their normal dwell intervals until the next daily anchor.

        Caller is responsible for actually pushing the step (the
        scheduler doesn't auto-fire from this method) and for clearing
        ``_rotation_last_step`` so the next tick treats the new step
        as a transition. ``rotation_routes.play`` wires both."""
        if not 0 <= step_index < len(rotation.steps):
            raise IndexError(f"step_index {step_index} out of range")
        now = now or datetime.now(UTC)
        with self._lock:
            self._rotation_force_state[rotation.id] = (now, step_index)
            # Clear last_step so the next tick treats this as a fresh
            # transition. Without this, the new step's index might
            # equal the previously-fired step's index (e.g. you click
            # the same step you're already on) and the scheduler would
            # skip the push.
            self._rotation_last_step.pop(rotation.id, None)
            # Manual force also bypasses the v0.48 min-hold gate -
            # user intent always reaches the panel, same convention
            # as quiet hours and conditional schedules' ``bypass``.
            self._rotation_last_pushed_at.pop(rotation.id, None)
            # Drop the window basis too, or the gate would measure the next
            # advance from a window this manual play just superseded.
            self._rotation_last_window_start.pop(rotation.id, None)
            self._rotation_served_ahead.pop(rotation.id, None)
        return self.compute_step_state(rotation, now)

    def resync_cycle(self, rotation_id: str) -> None:
        """Forget which step of ``rotation_id`` was last fired, so the next
        tick sends whatever dashboard now sits in the current step's place.
        For a lineup whose steps were reordered mid-window: the slot index is
        unchanged, so without this the display keeps the old dashboard until
        the next boundary. A display already on the right dashboard is not
        repainted (the per-display check in ``_fire_deck_advance``), and the
        min-hold gate still applies."""
        with self._lock:
            self._rotation_last_step.pop(rotation_id, None)
            self._rotation_served_ahead.pop(rotation_id, None)

    def clear_anchor_override(self, rotation_id: str) -> None:
        """Drop any manual override for ``rotation_id``. Used by tests
        and by the rotation routes when the user disables a rotation
        or deletes it."""
        with self._lock:
            self._rotation_force_state.pop(rotation_id, None)

    def find_due_rotations(self, now: datetime | None = None) -> list[tuple[Rotation, int]]:
        """Return ``(rotation, step_index)`` pairs whose current step
        DIFFERS from the last fired step (or has never fired). Each
        such pair is a step-transition that should push the new page.

        Sorted by ``priority`` descending then id, mirroring
        ``find_due``. Stale rotations (target page deleted) are skipped
        with a one-shot warning so the log doesn't fill up."""
        now = now or datetime.now(UTC)
        out: list[tuple[Rotation, int]] = []
        for rotation in self._cycle_records():
            if not rotation.enabled:
                # Clear last-step so re-enable fires the current step
                # rather than waiting for the next transition.
                with self._lock:
                    self._rotation_last_step.pop(rotation.id, None)
                    self._rotation_served_ahead.pop(rotation.id, None)
                    self._cycle_ahead_at.pop(rotation.id, None)
                continue
            state = self.compute_step_state(rotation, now)
            with self._lock:
                self._cycle_ahead_at.pop(rotation.id, None)
                served_ahead = self._rotation_served_ahead.get(rotation.id)
                if served_ahead is not None and (
                    state is None or state.step_started_at.timestamp() > served_ahead
                ):
                    # That window is over (or the record went dormant).
                    self._rotation_served_ahead.pop(rotation.id, None)
                    served_ahead = None
            if state is None:
                continue
            if served_ahead is not None and now.timestamp() < served_ahead:
                # The next window's step is already out, sent just before
                # the display woke for it. Nothing more is due until that
                # window opens, least of all the step it replaced.
                continue
            ahead_state = self._smart_sync_step_ahead(rotation, state, now)
            if ahead_state is not None:
                state = ahead_state
            # v0.48: route through the conditional / priority picker so
            # an unmet condition on the current step advances to the
            # next eligible one (scheduled mode) or so the highest-
            # priority matching step wins (priority mode). Returns
            # None when no step is eligible right now, which we treat
            # as "hold on whatever was last shown".
            time_step_index = state.step_index
            picked = self._pick_eligible_step(rotation, time_step_index, now)
            # Observability: write one ``conditions`` event row per
            # decision so the Events page shows what the scheduler
            # actually saw (HA state, pass/fail per condition, time
            # vs picked step). Debounced inside the helper.
            self._record_rotation_condition_decision(rotation, time_step_index, picked, now)
            if picked is None:
                # All steps failed their conditions. Surface that as a
                # held pill on the Rotations page so the user can see why
                # the rotation isn't advancing without tailing the log.
                with self._lock:
                    self._rotation_last_status[rotation.id] = "held"
                    self._rotation_last_reason[rotation.id] = "no step's conditions are met"
                continue
            step_index = picked
            step = rotation.steps[step_index]
            if self._page_exists is not None and not self._page_exists(step.page_id):
                with self._lock:
                    if rotation.id not in self._warned_missing_rotation_page:
                        self._warned_missing_rotation_page.add(rotation.id)
                        logger.warning(
                            "rotation %r (%s) step %d targets missing page %r, skipping",
                            rotation.name,
                            rotation.id,
                            step_index,
                            step.page_id,
                        )
                continue
            with self._lock:
                last_step = self._rotation_last_step.get(rotation.id)
                last_pushed_at = self._rotation_last_pushed_at.get(rotation.id)
            if (
                last_step == step_index
                and served_ahead is not None
                and served_ahead >= state.step_started_at.timestamp()
            ):
                # Sent ahead of this window: that was this window's fire.
                continue
            if last_step == step_index:
                # Same step as last fired. A rotation "rotates onto
                # itself" (discussion #140): when a NEW dwell window for
                # this step has begun since the last successful fire,
                # fire again so the step's widget data re-renders. A
                # single-step rotation therefore re-renders every dwell
                # period, which is the intuitive "keep this page fresh
                # every N minutes" configuration. Within the same
                # window, nothing is due. Self-fires skip the min-hold
                # gate below: the index isn't changing, so there's no
                # condition flap to guard against.
                if last_pushed_at is not None and (
                    last_pushed_at >= state.step_started_at.timestamp()
                ):
                    continue
            else:
                # Minimum hold gate (v0.48): prevent flap when a condition
                # input oscillates near a threshold. Applies in both modes;
                # ``last_pushed_at`` is updated by ``_fire_rotation`` on
                # every successful fire. Manual "play step now" already
                # writes to the override and bypasses the find/fire path.
                #
                # Two shapes of transition, gated differently.
                #
                # A dwell boundary has been crossed since the last fire:
                # the clock moved us, so the hold spans WINDOW to WINDOW,
                # not fire to fire, counted from the window in which the
                # step now showing went up (its own re-fires since are
                # refreshes and don't restart it).
                #
                # On the grid this never holds anything back. A step
                # shorter than the hold takes the hold as its length when
                # the grid is laid out (``rotation_model.paced_minutes``),
                # so every window is at least the hold long and the next
                # boundary always clears it: the hold slows the cycle by
                # making windows longer, not by skipping them. Skipping is
                # what stranded dashboards: 3-minute steps under a 5-minute
                # hold advanced every other window, which on two or four
                # steps is always the same ones (#632). A fire that was not
                # on the grid (a restart, a catch-up, a re-enable, Fire now)
                # is recorded against the window it landed in, so the
                # boundary after it clears the hold as well and no
                # dashboard's turn is passed over. The moment of the last
                # fire is only the base when no window is on record.
                #
                # Measuring from the fire itself is what broke: a fire
                # lands a few seconds INTO its window (the tick that
                # noticed the boundary), so the next boundary sat just
                # inside ``last_pushed_at + min_hold`` whenever the hold
                # equalled the dwell, and the default pairing is 5 and 5.
                # Every other window was swallowed, and on a two-page
                # cycle the swallowed window is always the same page: the
                # panel sat on one dashboard for good while still firing
                # on the grid, at twice the interval (#167). The test
                # covering this fired on exact boundaries with no offset,
                # so it never saw it.
                #
                # No boundary crossed: a condition changed the picked
                # step inside one window, which is the flap this gate was
                # written for. Measured from now, so a step that becomes
                # eligible takes over as soon as the hold lapses.
                min_hold_s = rotation.min_hold_minutes * 60
                if min_hold_s > 0 and last_pushed_at is not None:
                    crossed_boundary = last_pushed_at < state.step_started_at.timestamp()
                    if rotation.mode == "priority":
                        if now.timestamp() < last_pushed_at + min_hold_s:
                            self._priority_recheck_at(last_pushed_at + min_hold_s)
                            continue
                    elif crossed_boundary:
                        base = self._rotation_last_window_start.get(rotation.id, last_pushed_at)
                        if state.step_started_at.timestamp() < base + min_hold_s:
                            continue
                    elif now.timestamp() < last_pushed_at + min_hold_s:
                        continue
            # Smart-sync: same wake-aware gate that schedules use.
            # Hold the transition until a bound device is close to
            # waking, so the frame the panel grabs is fresh rather
            # than minutes-stale. ``compute_step_state`` already runs
            # at every tick, so when the gate later opens we'll pick
            # up whichever step is current at fire-time, which is
            # what the panel would see anyway. Skipped intermediate
            # steps are silent on purpose (the user opted in to "only
            # render around wake").
            if rotation.smart_sync and self._smart_sync_should_wait(
                step.page_id,
                rotation.smart_sync_lead_s,
                now,
                device_ids=self._lineup_target_devices(rotation.id, cycle=True),
            ):
                # Surface the hold on the card. Only reached when a fire
                # is actually due (same-window self-fires bail earlier),
                # so the reason is never left over from a past window.
                with self._lock:
                    self._rotation_last_status[rotation.id] = "held"
                    self._rotation_last_reason[rotation.id] = (
                        "smart sync is waiting for a bound display to wake"
                    )
                continue
            if ahead_state is not None:
                with self._lock:
                    self._cycle_ahead_at[rotation.id] = ahead_state.step_started_at
            out.append((rotation, step_index))
        out.sort(key=lambda pair: (-pair[0].priority, pair[0].id))
        return out

    def _record_rotation_condition_decision(
        self,
        rotation: Rotation,
        time_step_index: int,
        picked_step_index: int | None,
        now: datetime,
    ) -> None:
        """Write one ``conditions`` event row describing this rotation's
        condition evaluation. No-op when no step has conditions, no
        event log is wired, or no evaluator is configured. Debounced
        per-rotation: a quiet rotation that ticks every 30 seconds with
        identical state writes one row, not 2880 a day."""
        if self._event_log is None or self._condition_evaluator is None:
            return
        if all(not step.conditions for step in rotation.steps):
            return  # no conditions in play; nothing to surface
        step_results: list[dict[str, Any]] = []
        for idx, step in enumerate(rotation.steps):
            if not step.conditions:
                step_results.append(
                    {
                        "step_index": idx,
                        "page_id": step.page_id,
                        "passes": True,
                        "no_conditions": True,
                        "conditions": [],
                    }
                )
                continue
            results = self._condition_evaluator.evaluate(step.conditions, when=now)
            step_results.append(
                {
                    "step_index": idx,
                    "page_id": step.page_id,
                    "passes": all(r.passed for r in results),
                    "conditions": [
                        {
                            "source_kind": r.condition.source_kind,
                            "source_id": r.condition.source_id,
                            "operator": r.condition.operator,
                            "value": r.condition.value,
                            "observed": r.observed,
                            "passed": r.passed,
                            "reason": r.reason,
                        }
                        for r in results
                    ],
                }
            )
        key = (
            time_step_index,
            picked_step_index,
            tuple(
                (
                    sr["step_index"],
                    sr["passes"],
                    tuple((c["passed"], c["observed"]) for c in sr["conditions"]),
                )
                for sr in step_results
            ),
        )
        with self._lock:
            prev = self._rotation_last_condition_key.get(rotation.id)
            if prev == key:
                return
            self._rotation_last_condition_key[rotation.id] = key
        if picked_step_index is None:
            status = "held"
        elif picked_step_index == time_step_index:
            status = "passed"
        else:
            status = "shifted"
        self._event_log.record(
            type="conditions",
            source="rotation",
            target=rotation.id,
            status=status,
            extra={
                "rotation_name": rotation.name,
                "mode": rotation.mode,
                "time_step_index": time_step_index,
                "time_step_page": rotation.steps[time_step_index].page_id,
                "picked_step_index": picked_step_index,
                "picked_step_page": (
                    rotation.steps[picked_step_index].page_id
                    if picked_step_index is not None
                    else None
                ),
                "steps": step_results,
            },
        )

    def _record_schedule_condition_decision(
        self,
        schedule: Schedule,
        passed: bool,
        now: datetime,
    ) -> None:
        """One row per condition evaluation on a Schedule. Same debounce
        + no-op semantics as the rotation variant."""
        if self._event_log is None or self._condition_evaluator is None:
            return
        if not schedule.conditions:
            return
        results = self._condition_evaluator.evaluate(schedule.conditions, when=now)
        conditions = [
            {
                "source_kind": r.condition.source_kind,
                "source_id": r.condition.source_id,
                "operator": r.condition.operator,
                "value": r.condition.value,
                "observed": r.observed,
                "passed": r.passed,
                "reason": r.reason,
            }
            for r in results
        ]
        key = (passed, tuple((c["passed"], c["observed"]) for c in conditions))
        with self._lock:
            prev = self._schedule_last_condition_key.get(schedule.id)
            if prev == key:
                return
            self._schedule_last_condition_key[schedule.id] = key
        status = "passed" if passed else "fallback" if schedule.fallback_page_id else "held"
        self._event_log.record(
            type="conditions",
            source="schedule",
            target=schedule.id,
            status=status,
            extra={
                "schedule_name": schedule.name,
                "page_id": schedule.page_id,
                "fallback_page_id": schedule.fallback_page_id,
                "conditions": conditions,
            },
        )

    def live_step_index(self, rotation: Rotation, now: datetime | None = None) -> int | None:
        """The step a rotation shows now: its time step routed through the
        conditions and its mode (priority order or the cycle), as the tick
        fires it. ``None`` outside its window or when no step passes."""
        now = now or datetime.now(UTC)
        state = self.compute_step_state(rotation, now)
        if state is None:
            return None
        return self._pick_eligible_step(rotation, state.step_index, now)

    def step_conditions_pass(
        self, rotation: Rotation, index: int, now: datetime | None = None
    ) -> bool:
        """Whether one step's conditions pass now (no evaluator: always)."""
        if self._condition_evaluator is None or not 0 <= index < len(rotation.steps):
            return True
        return self._condition_evaluator.all_pass(
            rotation.steps[index].conditions, when=now or datetime.now(UTC)
        )

    def _pick_eligible_step(
        self,
        rotation: Rotation,
        time_step_index: int,
        now: datetime,
    ) -> int | None:
        """Return the index of the rotation step that should actually
        fire, honouring conditions and the rotation's mode.

        * **scheduled** (default): start at the time-based step, walk
          forward through the cycle, return the first step whose
          conditions pass. ``None`` if none pass; the caller treats
          that as "hold on whatever was last shown".
        * **priority**: walk steps in declared order and return the
          first whose conditions pass. Step durations are ignored.

        Rotations without an evaluator fall back to the time-based
        index for scheduled mode and step 0 for priority mode."""
        if not rotation.steps:
            return None
        if self._condition_evaluator is None:
            return 0 if rotation.mode == "priority" else time_step_index
        n = len(rotation.steps)
        if rotation.mode == "priority":
            order: list[int] = list(range(n))
        else:
            order = [(time_step_index + i) % n for i in range(n)]
        for idx in order:
            step = rotation.steps[idx]
            if self._condition_evaluator.all_pass(step.conditions, when=now):
                return idx
        return None

    def _lineup_overrides(self, states: dict[str, Any] | None = None) -> dict[str, str]:
        """An override only counts while its lineup can still play on the panel."""
        if self._deck_store is None:
            return {}
        if states is None:
            states = self._hold_states()
        out: dict[str, str] = {}
        for device_id, state in states.items():
            chosen = getattr(state, "lineup_override_id", None)
            if not chosen:
                continue
            deck = self._deck_store.get(chosen)
            if deck and deck.enabled and deck.pages and device_id in deck.device_ids:
                out[device_id] = chosen
        return out

    def _hold_states(self) -> dict[str, Any]:
        """Unlike the tick's pause snapshot, read holds and lineup selections
        just before delivery. A manual send can land while a tick is running."""
        if self._rotation_state_store is None:
            return {}
        try:
            return dict(self._rotation_state_store.all())
        except Exception:
            return {}

    def _held_device_ids(self, rotation_id: str, now: datetime) -> set[str]:
        """Displays this lineup must leave alone now (:meth:`_hold_reasons`)."""
        return set(self._hold_reasons(rotation_id, now))

    def _hold_reasons(self, rotation_id: str, now: datetime) -> dict[str, str]:
        """Displays this lineup must leave alone now, and why: a manual send,
        a press, another lineup's override, a higher-priority lineup running
        there, or a frame this fire pass already sent."""
        states = self._hold_states()
        # A hold set by a send keeps the display out of every lineup it is
        # in, not only the one recorded beside it: a display can sit in a
        # morning lineup and an evening one.
        out = dict.fromkeys(self._pass_served or (), _SERVED)
        rotation = next((r for r in self._cycle_records() if r.id == rotation_id), None)
        if rotation is not None:
            out |= dict.fromkeys(self._outranked(rotation.priority, now, states), _OUTRANKED)
        out |= {
            d: "lineup override"
            for d, selected in self._lineup_overrides(states).items()
            if selected != rotation_id
        }
        out |= {
            s.device_id: _MANUAL_HOLD
            for s in states.values()
            if s.override_until is not None
            and now < s.override_until
            and (s.rotation_id == rotation_id or _sent_hold(s) is not None)
        }
        return out

    # -- priority and minimum hold between lineups -----------------------

    def _screen_owners(self, now: datetime, states: dict[str, Any] | None = None) -> dict[str, int]:
        """The highest priority running on each display. A cycle lineup runs
        while its window is open and one of its dashboards can show, an
        interval lineup while its window is open and its conditions pass (or
        it has a fallback). A daily lineup is one moment, so it never keeps
        others away. Empty when every lineup has the same priority."""
        cycles = [r for r in self._cycle_records() if r.enabled and r.steps]
        timed = [s for s in self._timed_records() if s.enabled]
        priorities = {r.priority for r in cycles} | {s.priority for s in timed}
        if len(priorities) < 2:
            return {}
        overrides = self._lineup_overrides(states)
        owners: dict[str, int] = {}

        def claim(record_id: str, priority: int, devices: Iterable[str]) -> None:
            for device_id in devices:
                if overrides.get(device_id, record_id) == record_id:
                    owners[device_id] = max(priority, owners.get(device_id, priority))

        for rotation in cycles:
            index = self.live_step_index(rotation, now)
            if index is None:
                continue
            page_id = rotation.steps[index].page_id
            if self._page_exists is not None and not self._page_exists(page_id):
                continue
            claim(rotation.id, rotation.priority, self._record_devices(rotation.id, page_id))
        tz = self._tz_provider()
        for schedule in timed:
            if (
                schedule.type != "interval"
                or not _matches_dow(schedule, now, tz)
                or not _matches_window(schedule, now, tz)
                or (self._page_exists is not None and not self._page_exists(schedule.page_id))
            ):
                continue
            if (
                schedule.conditions
                and not schedule.fallback_page_id
                and self._condition_evaluator is not None
                and not self._condition_evaluator.all_pass(schedule.conditions, when=now)
            ):
                continue
            claim(
                schedule.id, schedule.priority, self._record_devices(schedule.id, schedule.page_id)
            )
        return owners

    def _record_devices(self, record_id: str, page_id: str) -> set[str]:
        """The displays a record sends ``page_id`` to: its own, or the page's."""
        deck = self._deck_store.get(record_id) if self._deck_store is not None else None
        if deck is not None and deck.device_ids:
            return set(deck.device_ids)
        return self._page_devices(page_id)

    def _outranked(
        self, priority: int, now: datetime, states: dict[str, Any] | None = None
    ) -> set[str]:
        """Displays where a lineup of a higher priority is running."""
        return {d for d, top in self._screen_owners(now, states).items() if top > priority}

    def _release_outranked(self, now: datetime) -> None:
        """When the lineup that kept others off a display stops, bring back
        the one that waited now, not at its next step."""
        owners = self._screen_owners(now)
        before, self._screen_owner_last = self._screen_owner_last, owners
        for device_id, top in before.items():
            if owners.get(device_id, top - 1) >= top:
                continue
            with self._lock:
                # The step it showed before was replaced, so its record of
                # having sent that step no longer counts here.
                for rotation in self._cycle_records():
                    if rotation.priority < top:
                        key = f"{rotation.id}:{device_id}"
                        self._deck_last_advance.pop(key, None)
                        self._deck_last_advance_at.pop(key, None)
                        self._deck_last_advance_window.pop(key, None)
            self._queue_cycle_catchup(device_id, now)

    def _queue_cycle_catchup(
        self, device_id: str, now: datetime, *, waited: str | None = None
    ) -> None:
        with self._lock:
            entry = self._pause_catchups.setdefault(device_id, _PauseCatchup())
            entry.cycles = True
            entry.since = now.timestamp()
            entry.retry_after = 0.0
            if waited is not None:
                entry.waited.add(waited)

    def _note_shown(
        self,
        device_ids: set[str],
        record_id: str,
        priority: int,
        min_hold_minutes: int,
        now: datetime,
        *,
        refreshed: bool,
    ) -> None:
        """A cycle step reached these displays: their catch-up is done, and
        the lineup's minimum hold starts. A refresh of the step already up
        doesn't restart the hold (#632). Nor does the lineup's own next step
        while another lineup waits, or that one would never get its turn."""
        shown = _Shown(record_id, priority, now.timestamp() + min_hold_minutes * 60)
        keep: dict[str, _Shown] = {}
        waiting: dict[str, _PauseCatchup] = {}
        with self._lock:
            for device_id in device_ids:
                prev = self._shown_by.get(device_id)
                if prev is None or prev.record_id != record_id:
                    continue
                entry = self._pause_catchups.get(device_id)
                if entry is not None and entry.waited - {record_id}:
                    waiting[device_id] = entry
                if refreshed or device_id in waiting:
                    keep[device_id] = prev
        self._catchup_satisfied(device_ids)
        with self._lock:
            self._pause_catchups |= waiting
            for device_id in device_ids:
                self._shown_by[device_id] = keep.get(device_id, shown)

    def _min_hold_until(
        self, device_id: str, now: datetime, *, against: tuple[str, int] | None = None
    ) -> float | None:
        """When the minimum hold of the lineup showing on ``device_id`` ends,
        or None when nothing holds it. It lasts only while that lineup is
        still running, and not against itself or a higher priority
        (``against``: record id, priority)."""
        with self._lock:
            shown = self._shown_by.get(device_id)
        if shown is None or now.timestamp() >= shown.until:
            return None
        if against is not None and (against[0] == shown.record_id or against[1] > shown.priority):
            return None
        holder = next((r for r in self._cycle_records() if r.id == shown.record_id), None)
        if holder is None or not holder.enabled or self.live_step_index(holder, now) is None:
            return None
        return shown.until

    def _wait_for_min_hold(
        self, rotation: Rotation, device_ids: set[str], now: datetime
    ) -> dict[str, str]:
        """Of ``device_ids``, those inside another lineup's minimum hold.
        This lineup takes them when the hold ends (the catch-up)."""
        waiting = {
            d
            for d in device_ids
            if self._min_hold_until(d, now, against=(rotation.id, rotation.priority)) is not None
        }
        for device_id in waiting:
            self._queue_cycle_catchup(device_id, now, waited=rotation.id)
        return dict.fromkeys(waiting, _MIN_HOLD)

    # -- holds set by a send (#663) --------------------------------------

    def _lineups_reaching(self, device_id: str) -> list[Rotation]:
        """The enabled lineups that step on ``device_id``."""
        return [
            r
            for r in self._cycle_records()
            if r.enabled and r.steps and self._cycle_reaches(r, device_id)
        ]

    def lineup_device_ids(self) -> set[str]:
        """Every display some enabled lineup steps on or refreshes. The Send
        page offers "Hold for" only for these: on any other display nothing
        would replace the picture anyway. An interval or daily lineup ("keep
        one dashboard fresh") counts: its refresh replaces a picture as a
        step does (#663)."""
        out: set[str] = set()
        for record in self._timed_records():
            if not record.enabled:
                continue
            deck = self._deck_store.get(record.id) if self._deck_store is not None else None
            if deck is not None and deck.device_ids:
                out.update(deck.device_ids)
            else:
                out.update(self._page_devices(record.page_id))
        for rotation in self._cycle_records():
            if not rotation.enabled or not rotation.steps:
                continue
            deck = self._deck_store.get(rotation.id) if self._deck_store is not None else None
            if deck is not None and deck.device_ids:
                out.update(deck.device_ids)
            elif rotation.device_ids:
                out.update(rotation.device_ids)
            elif self._device_ids_for_page is not None:
                for step in rotation.steps:
                    try:
                        out.update(self._device_ids_for_page(step.page_id) or [])
                    except Exception:
                        continue
        return out

    def hold_sent(
        self,
        device_id: str,
        minutes: int,
        *,
        now: datetime | None = None,
        page_id: str | None = None,
        awaiting_digest: str | None = None,
    ) -> datetime | None:
        """Hold what was just sent to ``device_id`` for ``minutes``: lineup
        steps, home returns and refreshes of other dashboards leave the
        display alone until then, and the rejoin pass brings it back to its
        lineup when the hold lapses.

        This is the hold a button press sets (``override_until``), marked as
        coming from a send. It replaces any hold already there. ``page_id``
        is the dashboard sent (``None`` for a loose image).
        ``awaiting_digest`` is the frame's digest when the display has not
        collected it yet; the hold is then counted again from the moment it
        does (see :meth:`_settle_sent_holds`). Returns when the hold ends, or
        ``None`` when no state store is wired."""
        store = self._rotation_state_store
        if store is None:
            return None
        now = now or datetime.now(UTC)
        until = now + timedelta(minutes=minutes)
        fields: dict[str, Any] = {
            "override_until": until,
            "sent_hold": SentHold(
                until=until,
                minutes=minutes,
                set_at=now,
                awaiting_digest=awaiting_digest or None,
                page_id=page_id or None,
            ),
        }
        # Record the lineup the display is in and the step it shows now, so
        # a button press during the hold steps on from there. A display in
        # no lineup keeps no lineup: the hold still stops a home return.
        reaching = self._lineups_reaching(device_id)
        current = next(
            ((r, i) for r in reaching if (i := self.live_step_index(r, now)) is not None),
            None,
        )
        if current is not None:
            fields["rotation_id"], fields["step_index"] = current[0].id, current[1]
        else:
            fields["rotation_id"] = reaching[0].id if reaching else None
        _store_patch(store, device_id, fields)
        logger.info(
            "sent hold: device=%s held for %d min, until %s%s",
            device_id,
            minutes,
            until.isoformat(),
            " (counted again once the display collects the frame)" if awaiting_digest else "",
        )
        return until

    def clear_sent_hold(self, device_id: str) -> bool:
        """Drop a hold an earlier send set, because a later send to the same
        display asked for none: the picture then stays until the lineup's
        next step, as a send without a hold always has. A button's hold is
        not touched. Returns whether a sent hold was dropped."""
        store = self._rotation_state_store
        if store is None:
            return False
        try:
            state = store.get(device_id)
        except Exception:
            return False
        if state is None or _sent_hold(state) is None:
            return False
        self._patch_state(state, {"override_until": None, "sent_hold": None})
        return True

    def release_hold(self, device_id: str, *, now: datetime | None = None) -> bool:
        """End ``device_id``'s hold now, whoever set it (a send, a button
        press, a touch). The display rejoins its lineup on the next tick,
        exactly as if the hold had run out: the hold is stored as lapsed
        rather than removed, which is what the rejoin pass looks for.
        Returns whether there was a hold to end."""
        store = self._rotation_state_store
        if store is None:
            return False
        now = now or datetime.now(UTC)
        try:
            state = store.get(device_id)
        except Exception:
            return False
        if state is None or state.override_until is None or now >= state.override_until:
            return False
        fields: dict[str, Any] = {"override_until": now}
        sent = _sent_hold(state)
        if sent is not None:
            fields["sent_hold"] = sent.model_copy(update={"until": now, "awaiting_digest": None})
        self._patch_state(state, fields)
        logger.info("hold released early: device=%s", device_id)
        return True

    def manual_hold_for_device(
        self, device_id: str, now: datetime | None = None
    ) -> tuple[datetime, int | None, bool] | None:
        """The hold on ``device_id`` right now, for the Next update line:
        ``(until, restart_minutes, rejoins)``. ``restart_minutes`` is set
        while a sent hold still waits for the display to collect its frame
        (the hold will be counted again, for that long, from the moment it
        does). ``rejoins`` says the display goes back to a lineup when the
        hold ends. ``None`` when nothing holds it."""
        store = self._rotation_state_store
        if store is None:
            return None
        now = now or datetime.now(UTC)
        try:
            state = store.get(device_id)
        except Exception:
            return None
        if state is None or state.override_until is None or now >= state.override_until:
            return None
        sent = _sent_hold(state)
        waiting = sent.minutes if sent is not None and sent.awaiting_digest else None
        return state.override_until, waiting, state.rotation_id is not None

    def _sent_held(
        self, now: datetime, states: dict[str, Any] | None = None
    ) -> dict[str, SentHold]:
        """Displays inside a hold that a send set, with what was asked."""
        if states is None:
            states = self._hold_states()
        return {
            s.device_id: sent
            for s in states.values()
            if s.override_until is not None
            and now < s.override_until
            and (sent := _sent_hold(s)) is not None
        }

    def _settle_sent_holds(self, now: datetime) -> None:
        """Count a sent hold from the moment its display collects the frame.

        A hold is first counted from the push. A sleeping battery display
        may not wake until after that has run out, and the lineup would then
        replace a picture nobody saw. So while the display has not collected
        the frame the hold is kept alive (extended by its own length each
        time it would lapse), and once the push manager records the frame as
        served the hold is set to end ``minutes`` after that moment.

        The wait ends early when something else replaces the frame before
        the display takes it, and after ``_SENT_HOLD_MAX_WAIT`` for a display
        that never comes back; the hold then runs out as counted."""
        store = self._rotation_state_store
        if store is None:
            return
        try:
            states = store.all()
        except Exception:
            logger.exception("sent holds: state store read failed")
            return
        waiting = [
            (s, sent)
            for s in states.values()
            if (sent := _sent_hold(s)) is not None and sent.awaiting_digest
        ]
        if not waiting:
            return
        pusher = self._push_factory()
        served_for = getattr(pusher, "last_served_render_for", None)
        parked_for = getattr(pusher, "held_render_for", None)
        latest_for = getattr(pusher, "latest_render_for", None)
        for state, sent in waiting:
            try:
                served = served_for(state.device_id) if callable(served_for) else None
                newest = (parked_for(state.device_id) if callable(parked_for) else None) or (
                    latest_for(state.device_id) if callable(latest_for) else None
                )
            except Exception:
                logger.exception("sent holds: render lookup for %s failed", state.device_id)
                continue
            served = served if isinstance(served, dict) else {}
            newest = newest if isinstance(newest, dict) else {}
            until = state.override_until
            if served.get("digest") == sent.awaiting_digest:
                at = served.get("served_at")
                collected = (
                    datetime.fromtimestamp(float(at), UTC) if isinstance(at, (int, float)) else now
                )
                until = collected + timedelta(minutes=sent.minutes)
                logger.info(
                    "sent hold: device=%s collected its frame, held until %s",
                    state.device_id,
                    until.isoformat(),
                )
                done = True
            elif newest.get("digest") != sent.awaiting_digest:
                done = True  # replaced before it was collected: stop waiting
            elif now - sent.set_at >= _SENT_HOLD_MAX_WAIT:
                done = True  # the display never came for it
            elif now >= state.override_until:
                until = now + timedelta(minutes=sent.minutes)
                done = False
            else:
                continue
            update: dict[str, Any] = {"until": until}
            if done:
                update["awaiting_digest"] = None
            self._patch_state(
                state, {"override_until": until, "sent_hold": sent.model_copy(update=update)}
            )

    def _all_held_device_ids(self, now: datetime) -> set[str]:
        """Devices inside a manual hold for any rotation."""
        if self._rotation_state_store is None:
            return set()
        try:
            states = self._rotation_state_store.all()
        except Exception:
            return set()
        return {
            s.device_id
            for s in states.values()
            if s.override_until is not None and now < s.override_until
        }

    def _clear_holds(self, rotation_id: str, held: set[str], page_id: str, step_index: int) -> None:
        """Drop manual holds after a user-initiated fire that bypassed
        them. Without this the rejoin pass would yank the panel off the
        page the user just asked for once the hold lapses. Only holds
        on devices bound to the fired page are cleared; a held device
        the push didn't touch keeps its hold. No-op when the resolver
        isn't wired (we can't tell which devices the push reached)."""
        if self._rotation_state_store is None or self._device_ids_for_page is None:
            return
        bound = set(self._device_ids_for_page(page_id) or [])
        try:
            states = self._rotation_state_store.all()
        except Exception:
            logger.exception("clear holds: state store read failed")
            return
        for state in states.values():
            if (
                (state.rotation_id == rotation_id or _sent_hold(state) is not None)
                and state.device_id in held
                and state.device_id in bound
            ):
                # A hold set by a send goes the same way, and the display is
                # recorded on the lineup that was just played.
                self._patch_state(
                    state,
                    {
                        "override_until": None,
                        "sent_hold": None,
                        "rotation_id": rotation_id,
                        "step_index": step_index,
                    },
                )

    def _fire_rotation(
        self,
        rotation: Rotation,
        step_index: int,
        now: datetime,
        *,
        respect_quiet_hours: bool = False,
        bypass_holds: bool = False,
        paused: set[str] | None = None,
    ) -> PushResult:
        step = rotation.steps[step_index]
        logger.info(
            "Firing rotation %s step %d -> page %s",
            rotation.id,
            step_index,
            step.page_id,
        )
        # Manually-held devices (physical button / touch page-away, hold
        # still active) are excluded from the fire so a rotation can't
        # yank a panel back mid-hold. Load-bearing now that rotations
        # re-fire onto themselves every dwell window: without this, a
        # 5-minute single-step rotation would stomp a page-away within
        # 5 minutes. The rejoin pass brings held devices back once
        # their hold lapses. Only possible when both the state store
        # and the page->devices resolver are wired; otherwise the
        # legacy fire-to-all behaviour stands. ``bypass_holds`` (the
        # Play / Fire-now buttons) skips the exclusion entirely: an
        # explicit user click supersedes a button/touch page-away.
        reasons = self._hold_reasons(rotation.id, now)
        # Displays whose automation is paused sit out every automated fire
        # too; Play / Fire now (``bypass_holds``) still reaches them. The
        # tick passes the set it read once; other callers get it read here.
        on_pause = set() if bypass_holds else self._paused_or_read(now, paused)
        if not bypass_holds:
            reasons |= self._wait_for_min_hold(
                rotation, self._page_devices(step.page_id) - on_pause - reasons.keys(), now
            )
        held = set(reasons)
        excluded = held | on_pause
        device_filter: set[str] | None = None
        if excluded and not bypass_holds and self._device_ids_for_page is not None:
            bound = set(self._device_ids_for_page(step.page_id) or [])
            targets = bound - excluded
            if bound and not targets:
                # Every bound panel is mid-hold: nothing to paint now.
                why = _all_held_reason(reasons[d] for d in bound if d in reasons)
                result = PushResult(status="held", page_id=step.page_id, error=why)
                with self._lock:
                    self._rotation_last_step[rotation.id] = step_index
                    self._rotation_last_pushed_at[rotation.id] = now.timestamp()
                    self._rotation_last_status[rotation.id] = "held"
                    self._rotation_last_reason[rotation.id] = why
                return result
            if bound:
                device_filter = targets
        if device_filter is not None:
            result = self._push_factory().push(
                step.page_id,
                device_ids=device_filter,
                respect_quiet_hours=respect_quiet_hours,
                source="rotation",
            )
        else:
            # Without a page->devices resolver the push manager drops the
            # paused displays itself (only passed when there are any, so
            # duck-typed test push managers keep working).
            extra: dict[str, Any] = {"exclude_device_ids": on_pause} if on_pause else {}
            result = self._push_factory().push(
                step.page_id,
                respect_quiet_hours=respect_quiet_hours,
                source="rotation",
                **extra,
            )
        if result.status == "held":
            # Every target is paused: handled for this step, like the
            # all-held branch above; the pause's end catches the display up.
            with self._lock:
                self._rotation_last_step[rotation.id] = step_index
                self._rotation_last_pushed_at[rotation.id] = now.timestamp()
                self._rotation_last_status[rotation.id] = "held"
                self._rotation_last_reason[rotation.id] = "all devices paused"
            return result
        if bypass_holds and held and result.status in ("sent", "no_change"):
            self._clear_holds(rotation.id, held, step.page_id, step_index)
        if not bypass_holds and result.status in DELIVERED_STATUSES:
            reached = (
                device_filter if device_filter is not None else self._page_devices(step.page_id)
            )
            self._note_shown(
                reached - on_pause,
                rotation.id,
                rotation.priority,
                rotation.min_hold_minutes,
                now,
                refreshed=self._rotation_last_step.get(rotation.id) == step_index,
            )
        if respect_quiet_hours and not bypass_holds:
            self._note_quiet_skip(
                (device_filter if device_filter is not None else self._page_devices(step.page_id))
                - on_pause,
                now,
            )
        # Same status semantics as _fire: a quiet result still counts
        # as "we tried" so the next tick doesn't re-attempt within the
        # quiet window. Failures don't bump so the next tick retries.
        # no_change counts too: the panel already shows this step's frame,
        # so the work is done. Leaving it out meant a step whose content is
        # stable never recorded itself, so every tick re-fired it and paid a
        # full render to rediscover the same digest, instead of once per dwell.
        if result.status in ("sent", "quiet", "no_change"):
            # The dwell window this fire landed in, for the min-hold gate.
            # Read before taking the lock (``compute_step_state`` takes it).
            fired_state = self._fire_step_state(rotation, now)
            with self._lock:
                prev_step = self._rotation_last_step.get(rotation.id)
                self._rotation_last_step[rotation.id] = step_index
                # v0.48: arm the minimum-hold gate so a flapping
                # condition input can't immediately re-trigger a
                # step transition.
                self._rotation_last_pushed_at[rotation.id] = now.timestamp()
                # And give the gate its window. Fire now reaches here
                # without the tick's bookkeeping; with no window on record
                # the gate fell back to the moment of the click, so the next
                # boundary sat inside the hold and that dashboard's turn was
                # passed over (A, then C). A window already on record for
                # the same step is kept: the click is a refresh (#632).
                if fired_state is not None:
                    self._note_cycle_window_locked(
                        rotation.id,
                        prev_step,
                        step_index,
                        fired_state.step_started_at.timestamp(),
                    )
        with self._lock:
            self._rotation_last_status[rotation.id] = result.status
            if result.status == "failed":
                self._rotation_last_reason[rotation.id] = result.error or "push failed"
            elif result.status == "quiet":
                self._rotation_last_reason[rotation.id] = "all devices in quiet hours"
            else:
                self._rotation_last_reason[rotation.id] = None
        if self._event_log is not None:
            self._event_log.record(
                type="rotation",
                source="rotation",
                target=rotation.id,
                status=result.status,
                error=result.error,
                duration_s=result.duration_s,
                extra={
                    "rotation_name": rotation.name,
                    "step_index": step_index,
                    "page_id": step.page_id,
                    "push_event_id": result.event_id,
                },
            )
        return result

    def _lineup_target_devices(self, record_id: str, *, cycle: bool) -> list[str] | None:
        """The displays a bound lineup actually sends to, or None when the
        record isn't a bound lineup (it then goes to its page's bound
        displays). Mirrors the bound/unbound split in ``_fire_cycle`` and
        ``_fire_timed``."""
        deck = self._deck_store.get(record_id) if self._deck_store is not None else None
        if deck is None or deck.advance != "timer" or not deck.device_ids:
            return None
        if cycle != (deck.advance_trigger == "cycle"):
            return None
        if cycle and self._deck_nav_store is None:
            return None
        return list(deck.device_ids)

    def _smart_sync_predictions(
        self, page_id: str, device_ids: list[str] | None
    ) -> list[tuple[float, int]]:
        """``(predicted wake, how early the last check-in was against its
        own)`` for each trusted display smart sync can aim at. Empty when
        there is nothing to aim at: no telemetry wired, no displays, none
        trusted yet, or one of them stays awake."""
        if self._device_telemetry is None:
            return []
        if device_ids is None:
            # Not a bound lineup: the displays the page is bound to.
            if self._device_ids_for_page is None:
                return []
            device_ids = self._device_ids_for_page(page_id)
        if not device_ids:
            return []
        trusted_predictions: list[tuple[float, int]] = []
        for device_id in device_ids:
            entry = self._device_telemetry.get(device_id)
            if entry is None:
                continue
            if entry.always_on:
                return []
            if not entry.is_trusted:
                continue
            if entry.predicted_next_wake_at is None:
                continue
            early_s = max(0, -(getattr(entry, "last_wake_offset_s", None) or 0))
            trusted_predictions.append((entry.predicted_next_wake_at, early_s))
        return trusted_predictions

    def _smart_sync_step_ahead(
        self, rotation: Rotation, state: StepState, now: datetime
    ) -> StepState | None:
        """The next dwell window's state, when smart sync should send that
        window's step now, or ``None`` for the ordinary find.

        That is when the display the lineup is aiming at wakes shortly
        before the boundary (within ``SMART_SYNC_AHEAD_MAX_S``) and the
        gate for that wake is open. The frame it fetches is then the
        dashboard whose turn starts as it paints, and it has no reason to
        wake again a minute later. Priority lineups are left out: they are
        re-evaluated at the wake itself."""
        if not rotation.smart_sync or rotation.mode == "priority":
            return None
        boundary = state.next_transition_at
        boundary_ts = boundary.timestamp()
        if boundary_ts <= now.timestamp():
            return None
        predictions = self._smart_sync_predictions(
            rotation.steps[state.step_index].page_id,
            self._lineup_target_devices(rotation.id, cycle=True),
        )
        if not predictions:
            return None
        wake, early_s = min(predictions, key=lambda pair: pair[0] - pair[1])
        if not 0 <= boundary_ts - wake <= SMART_SYNC_AHEAD_MAX_S:
            return None
        if now.timestamp() + self._tick < wake - early_s - rotation.smart_sync_lead_s:
            return None  # too soon: the frame would sit and go stale
        return self.compute_step_state(rotation, boundary)

    def _smart_sync_should_wait(
        self,
        page_id: str,
        lead_s: int,
        now: datetime,
        device_ids: list[str] | None = None,
    ) -> bool:
        """Return True when smart-sync wants to *hold* the fire (don't
        push yet), False when it should fire now. Shared between
        schedules and rotations: both consult the same predicted-wake
        telemetry, just with their own per-record lead windows.

        Hold conditions:
          - At least one bound device is trusted AND none of the
            trusted devices are within the lead window of their next
            predicted wake. The page has a fresh frame ready but no
            panel is about to wake; waiting saves a stale frame from
            sitting in the broker until the next actual wake.

        Fire conditions (return False, let the natural cadence win):
          - No telemetry dependencies wired (test path / bare run).
          - The page has no bound devices.
          - No bound device is trusted yet (warm-up).
          - At least one bound device stays awake: there is no wake to
            aim at because it is reachable right now, and holding would
            only delay a frame it could already have collected.
          - At least one trusted device is inside the lead window.
        """
        trusted_predictions = self._smart_sync_predictions(page_id, device_ids)
        if not trusted_predictions:
            # No trusted bindings: smart-sync hasn't warmed up. Fall
            # through to the natural cadence so the page still pushes
            # on the user's configured timing.
            return False
        # Fire when the soonest predicted wake is within the lead
        # window of right now (we want the frame waiting before the
        # panel asks for it). Devices that have already woken (offset
        # past prediction) won't satisfy this and the fire waits for
        # the next prediction.
        # The gate is consulted once per tick, so it has to open on the
        # last tick *before* the lead window, not only on a tick that
        # happens to land inside it. With the default 10 s lead and a 30 s
        # tick the window is narrower than the tick period; a device on
        # a wake grid that is a multiple of the tick (a 5-minute panel)
        # keeps the same phase every cycle, so either every tick lands
        # in the window or none does. Holding until the next look meant
        # the next look came after the wake, by which time the prediction
        # had rolled forward and the hold started over: the rotation sat
        # on one step for an hour while the card said it was playing.
        now_ts = now.timestamp()
        # A panel that last checked in early is expected early again: if it
        # arrived before the gate opened, the prediction would roll forward
        # and the hold would never end (#664).
        lead_window_starts_at = (
            min(wake - early_s for wake, early_s in trusted_predictions) - lead_s
        )
        return now_ts + self._tick < lead_window_starts_at

    def _observe(self, now: datetime) -> None:
        """Maintain ``_first_seen``. Drop entries for ids no longer enabled
        so a disable+re-enable resets the window, exactly what the user
        expects when they fix a typo and re-toggle a schedule."""
        enabled_ids = {s.id for s in self._timed_records() if s.enabled}
        with self._lock:
            for sid in list(self._first_seen):
                if sid not in enabled_ids:
                    del self._first_seen[sid]
            for sid in enabled_ids:
                self._first_seen.setdefault(sid, now.timestamp())

    def _record_trigger_nav(
        self, deck: Deck, page_id: str, result: PushResult, candidates: set[str]
    ) -> None:
        """After a daily / interval lineup fire, record the lineup and page
        as each display's nav position, but only for the displays the frame
        actually reached, and only for a page of the lineup (a conditions
        fallback page outside it leaves the record alone)."""
        if self._deck_nav_store is None or page_id not in deck.page_ids:
            return
        if result.status not in DELIVERED_STATUSES:
            return
        reached: set[str] = set()
        renderers = getattr(result, "renderers", None)
        for row in renderers if isinstance(renderers, list) else []:
            renderer_id = str(getattr(row, "renderer_id", ""))
            if getattr(row, "error", None) is None and "__" in renderer_id:
                reached.add(renderer_id.split("__", 1)[1])
        if not reached:
            # No per-display rows to go by: every candidate the quiet-hours
            # filter would have let through.
            quiet = getattr(self._push_factory(), "device_in_quiet_hours", None)
            reached = {d for d in candidates if not (callable(quiet) and quiet(d) is True)}
        for device_id in sorted(reached & candidates):
            try:
                self._deck_nav_store.set(device_id, deck.id, page_id)
            except Exception:
                logger.exception("trigger lineup nav: recording %s failed", device_id)

    def _page_devices(self, page_id: str) -> set[str]:
        """The displays a page is bound to, or empty when unknown."""
        if self._device_ids_for_page is None:
            return set()
        try:
            return set(self._device_ids_for_page(page_id) or [])
        except Exception:
            return set()

    def _fire(
        self,
        schedule: Schedule,
        now: datetime,
        *,
        respect_quiet_hours: bool = False,
        bypass_conditions: bool = False,
        device_ids: set[str] | None = None,
        nav_deck: Deck | None = None,
        paused: set[str] | None = None,
        exclude_device_ids: set[str] | None = None,
    ) -> PushResult:
        # Per-display pauses (tick-driven fires only, which pass ``paused``):
        # the fire goes to the displays that aren't paused, and each paused
        # one records it as missed, delivered to just that display once its
        # pause ends (``_run_pause_catchups``), so a shared daily fire isn't
        # lost for it.
        exclude: set[str] = set()
        paused_targets: set[str] = set()
        known_targets: set[str] | None = None
        all_paused = False
        if paused is not None:
            targets = (
                set(device_ids) if device_ids is not None else self._page_devices(schedule.page_id)
            )
            known_targets = targets or None
            if paused:
                paused_targets = targets & paused
                if targets and targets <= paused:
                    all_paused = True
                elif device_ids is not None:
                    device_ids = device_ids - paused
                else:
                    # Unknown or partly paused bindings: the push manager
                    # drops the paused displays itself.
                    exclude = paused
        if exclude_device_ids:
            # Displays the caller has already ruled out (held by a send).
            exclude = exclude | exclude_device_ids
        # Conditional-schedule gate (v0.48). Evaluated before the push
        # so a held schedule incurs zero rendering cost. ``fire_now``
        # passes ``bypass_conditions=True`` because manual intent
        # should always reach the panel (same convention quiet hours
        # uses). When all conditions pass we route to ``schedule.page_id``;
        # when any fail we route to ``schedule.fallback_page_id`` if
        # set, or skip silently.
        target_page = schedule.page_id
        held = False
        if not bypass_conditions and schedule.conditions and self._condition_evaluator is not None:
            passed = self._condition_evaluator.all_pass(schedule.conditions, when=now)
            # Observability: surface the per-condition evaluation on
            # the Events page, same shape as rotation decisions.
            self._record_schedule_condition_decision(schedule, passed, now)
            if not passed:
                held = True
        if held:
            if schedule.fallback_page_id:
                target_page = schedule.fallback_page_id
                logger.info(
                    "Schedule %s: conditions failed; routing to fallback page %s",
                    schedule.id,
                    target_page,
                )
            else:
                logger.info(
                    "Schedule %s held: conditions not met (skipping silently)",
                    schedule.id,
                )
                # Treat held like a successful fire for last_fired so
                # the interval gate doesn't re-evaluate every tick
                # through the held window.
                with self._lock:
                    self._last_fired[schedule.id] = now.timestamp()
                    self._last_status[schedule.id] = "held"
                    self._last_reason[schedule.id] = "conditions not met"
                return PushResult(status="held", page_id=schedule.page_id)
        if all_paused:
            # Nothing to paint now. The fire still counts, so it isn't
            # re-attempted every tick through the pause, and every paused
            # display catches it up when its pause ends.
            logger.info("Schedule %s: every display paused; catching up later", schedule.id)
            with self._lock:
                self._last_fired[schedule.id] = now.timestamp()
                self._last_status[schedule.id] = "held"
                self._last_reason[schedule.id] = "every display is paused"
            self._note_missed_fire(paused_targets, schedule, target_page, nav_deck, now)
            return PushResult(status="held", page_id=target_page, error="every display is paused")
        logger.info("Firing schedule %s -> page %s", schedule.id, target_page)
        # Tick-driven firings (the background loop) are automation -
        # they should respect quiet hours so a 22:30 schedule doesn't
        # wake the room. fire_now() is the manual "Fire" button on the
        # Schedules page; user intent always goes through, so it leaves
        # respect_quiet_hours off.
        push_kwargs: dict[str, Any] = {
            "respect_quiet_hours": respect_quiet_hours,
            "source": "scheduler_fallback" if held else "scheduler",
        }
        # Only bound trigger decks set a device filter; omitting the kwarg
        # otherwise keeps duck-typed push managers (tests) compatible.
        if device_ids is not None:
            push_kwargs["device_ids"] = device_ids
        if exclude:
            push_kwargs["exclude_device_ids"] = exclude
        # A bound trigger lineup's fire is a lineup advance: deliver and
        # record the nav position under the displays' navigation locks, the
        # same as a cycle lineup's step, so Next / Previous step from what
        # this fire put on the glass.
        nav_targets = sorted(device_ids) if nav_deck is not None and device_ids else []
        with navigation_locked(self._deck_nav_store, nav_targets):
            result = self._push_factory().push(target_page, **push_kwargs)
            if nav_targets and nav_deck is not None:
                self._record_trigger_nav(nav_deck, target_page, result, set(nav_targets))
        if result.status == "held":
            # The push manager found only paused displays (no resolver to
            # tell up front): same as the preflight above.
            with self._lock:
                self._last_status[schedule.id] = "held"
                self._last_reason[schedule.id] = "every display is paused"
            return result
        # Successful fires bump last_fired so the daily / interval gates
        # work; a failed push doesn't update it (the next tick can retry).
        # A ``quiet`` result also bumps it, every device was in quiet
        # hours, so the user's "no pushes overnight" intent is being
        # honoured. Treating it like a sent fire stops us from re-
        # attempting (and re-logging) on every tick through the quiet
        # window. The interval / daily gate then naturally re-arms for
        # the next slot. ``no_change`` counts too: the page rendered and
        # the panel already shows that frame, so the schedule did its
        # job; without this a stable page re-renders every tick.
        if result.status in ("sent", "quiet", "no_change"):
            with self._lock:
                self._last_fired[schedule.id] = now.timestamp()
            # The fire counted: displays it left out for a pause get it later.
            self._note_missed_fire(paused_targets, schedule, target_page, nav_deck, now)
        if paused is not None and result.status in DELIVERED_STATUSES and known_targets:
            self._catchup_satisfied(known_targets - paused_targets - (exclude_device_ids or set()))
        if respect_quiet_hours and schedule.interval_minutes is not None:
            # An interval that came due in quiet hours is delivered when they
            # end. A daily fire isn't: it is for its moment, and is skipped.
            reached = known_targets or set(device_ids or ()) or self._page_devices(target_page)
            self._note_missed_fire(
                self._quiet_device_ids(reached - paused_targets),
                schedule,
                target_page,
                nav_deck,
                now,
            )
        with self._lock:
            self._last_status[schedule.id] = result.status
            if held:
                # Conditions failed but a fallback page was configured;
                # surface that on the pill so the user knows why a
                # different page is showing.
                self._last_reason[schedule.id] = "fallback page (conditions failed)"
            elif result.status == "failed":
                self._last_reason[schedule.id] = result.error or "push failed"
            elif result.status == "quiet":
                self._last_reason[schedule.id] = "all devices in quiet hours"
            else:
                self._last_reason[schedule.id] = None
        if self._event_log is not None:
            # The scheduler row links to the push event it caused, so /events
            # can click through "this schedule fired -> this push happened".
            self._event_log.record(
                type="scheduler",
                source="scheduler",
                target=schedule.id,
                status=result.status,
                error=result.error,
                duration_s=result.duration_s,
                extra={
                    "schedule_name": schedule.name,
                    "page_id": schedule.page_id,
                    "push_event_id": result.event_id,
                },
            )
        return result

    # -- helpers for tests / manual fire ---------------------------------

    def run_due_once(self, now: datetime | None = None) -> list[tuple[Schedule, PushResult]]:
        """Synchronous one-pass fire-due, used by tests and manual triggers."""
        out: list[tuple[Schedule, PushResult]] = []
        when = now or datetime.now(UTC)
        self._observe(when)
        for s in self.find_due(when):
            out.append((s, self._fire(s, when)))
        return out

    def fire_now(self, schedule_id: str) -> PushResult | None:
        """Manual trigger: skip every gate (quiet hours, conditions),
        fire the schedule immediately."""
        s = self._store.get(schedule_id)
        if s is None:
            return None
        return self._fire(s, datetime.now(UTC), bypass_conditions=True)

    def status(self) -> dict[str, dict[str, Any]]:
        """Snapshot of the scheduler's in-memory state. Used by the
        /schedules page to show 'last fired' + the v0.48 running-state
        pill next to each row. Values:

        * ``last_fired`` — POSIX timestamp of the last successful fire.
        * ``first_seen`` — POSIX timestamp the scheduler first observed
          this enabled schedule (suppresses daily backfill).
        * ``last_status`` — most recent ``PushStatus`` string (sent /
          held / quiet / failed). ``None`` if the schedule has never
          been ticked since process start.
        * ``last_reason`` — human-readable detail (e.g. ``"conditions
          not met"``, ``"fallback page (conditions failed)"``). ``None``
          on plain success.
        """
        with self._lock:
            ids = self._last_fired.keys() | self._first_seen.keys() | self._last_status.keys()
            return {
                sid: {
                    "last_fired": self._last_fired.get(sid),
                    "first_seen": self._first_seen.get(sid),
                    "last_status": self._last_status.get(sid),
                    "last_reason": self._last_reason.get(sid),
                }
                for sid in ids
            }

    def upcoming_for_device(
        self,
        device_id: str,
        *,
        now: datetime | None = None,
        hours: int = 24,
        limit: int = 6,
        quiet_window: QuietHoursWindow | None = None,
    ) -> list[UpcomingEvent]:
        """Project the next visible updates for one display (#232).

        The engine owns this rather than an adapter re-deriving it, because
        every gate that can move or cancel an update lives here: the dwell
        grid and its manual overrides, the minimum-hold base, per-record
        cooldowns and backfill suppression, Smart Sync, Home Return timers.
        A projection built from the stored records alone would be plausible
        and wrong the moment any of them applied.

        This method's job is only to decide which records reach this
        display and to snapshot their runtime state under the lock; the
        arithmetic is :mod:`app.device_upcoming`, which is pure and can be
        tested without a scheduler. ``quiet_window`` comes from the caller
        because resolving it needs the device registry and app settings,
        neither of which the scheduler holds.
        """
        from app.device_upcoming import (
            CycleRecord,
            HomeReturnRecord,
            ProjectionInputs,
            TimedRecord,
            project_upcoming,
        )

        now = now or datetime.now(UTC)
        pages = []
        if self._page_store is not None:
            try:
                pages = self._page_store.list()
            except Exception:
                logger.exception("upcoming: page store read failed")
        page_names = {p.id: (p.name or p.id) for p in pages}
        bound_devices = {p.id: set(p.device_ids or ()) for p in pages}
        decks = {}
        if self._deck_store is not None:
            decks = {d.id: d for d in self._deck_store.all()}

        chosen = self._lineup_overrides().get(device_id)
        cycles: list[CycleRecord] = []
        for rotation in self._cycle_records():
            if chosen and chosen != rotation.id:
                continue
            deck = decks.get(rotation.id)
            explicit = list(rotation.device_ids) or (list(deck.device_ids) if deck else [])
            device_pages: frozenset[str] | None = None
            if explicit:
                if device_id not in explicit:
                    continue
            else:
                # No binding of its own: the fire lands on whatever displays
                # each step's dashboard is bound to, which can be a subset of
                # the steps for any one panel.
                device_pages = frozenset(
                    step.page_id
                    for step in rotation.steps
                    if device_id in bound_devices.get(step.page_id, set())
                )
                if not device_pages:
                    continue
            with self._lock:
                cycles.append(
                    CycleRecord(
                        rotation=rotation,
                        last_step=self._rotation_last_step.get(rotation.id),
                        last_pushed_at=self._rotation_last_pushed_at.get(rotation.id),
                        last_window_start=self._rotation_last_window_start.get(rotation.id),
                        served_ahead=self._rotation_served_ahead.get(rotation.id),
                        forced=self._rotation_force_state.get(rotation.id),
                        device_pages=device_pages,
                    )
                )

        timed: list[TimedRecord] = []
        for schedule in self._timed_records():
            if chosen and chosen != schedule.id:
                continue
            deck = decks.get(schedule.id)
            explicit = list(deck.device_ids) if deck is not None else []
            if explicit:
                if device_id not in explicit:
                    continue
            elif device_id not in bound_devices.get(schedule.page_id, set()):
                continue
            if self._page_exists is not None and not self._page_exists(schedule.page_id):
                continue
            with self._lock:
                timed.append(
                    TimedRecord(
                        schedule=schedule,
                        last_fired=self._last_fired.get(schedule.id),
                        first_seen=self._first_seen.get(schedule.id),
                    )
                )

        home_returns: list[HomeReturnRecord] = []
        if self._deck_store is not None and self._deck_nav_store is not None:
            for deck in decks.values():
                if chosen and chosen != deck.id:
                    continue
                if not deck.enabled or deck.home_timeout_minutes <= 0:
                    continue
                if device_id not in deck.device_ids:
                    continue
                try:
                    rec = self._deck_nav_store.get(device_id)
                except Exception:
                    continue
                if rec is None or rec.get("deck_id") != deck.id:
                    continue
                home = deck.resolved_home_page_id
                if rec.get("page_id") == home:
                    continue
                updated_at = rec.get("updated_at")
                if not isinstance(updated_at, (int, float)):
                    continue
                home_returns.append(
                    HomeReturnRecord(
                        deck_id=deck.id,
                        deck_name=deck.name,
                        home_page_id=home,
                        idle_since=float(updated_at),
                        timeout_minutes=deck.home_timeout_minutes,
                    )
                )

        with self._lock:
            page_last_refresh = dict(self._page_last_refresh)
        page_refresh_minutes = {
            p.id: int(p.refresh_minutes)
            for p in pages
            if getattr(p, "refresh_minutes", 0) > 0 and not getattr(p, "archived", False)
        }
        current_page_id: str | None = None
        try:
            for page_id, device_ids in self._devices_showing_pages(now).items():
                if device_id in device_ids:
                    current_page_id = page_id
                    break
        except Exception:
            logger.exception("upcoming: current-page resolution failed")

        return project_upcoming(
            ProjectionInputs(
                device_id=device_id,
                now=now,
                through=now + timedelta(hours=hours),
                tz=self._tz_provider(),
                tick_seconds=self._tick,
                cycles=cycles,
                timed=timed,
                home_returns=home_returns,
                page_names=page_names,
                current_page_id=current_page_id,
                quiet_window=quiet_window,
                pick_step=self._pick_eligible_step,
                page_refresh_minutes=page_refresh_minutes,
                page_last_refresh=page_last_refresh,
            ),
            limit=limit,
        )

    def lineup_gate(self, deck: Deck, now: datetime | None = None) -> tuple[bool, list[Any]]:
        """Whether the condition gate lets ``deck`` put a step on its displays
        now, decided the way the tick decides it: the cycle picker
        (``_pick_eligible_step``: at least one step's conditions pass) for a
        rotation, the record's own gate (its conditions, or a fallback page)
        for a timed lineup. Returns ``(ready, failing)``, ``failing`` being the
        ``ConditionResult`` rows that do not pass (the first step's for a
        rotation), for saying what it waits for. No evaluator: always ready.
        For the Lineups page; it records no event."""
        now = now or datetime.now(UTC)
        evaluator = self._condition_evaluator
        if evaluator is None or deck.advance == "manual" or not deck.pages:
            return True, []
        if deck.advance_trigger == "cycle":
            rotation = _deck_to_rotation(deck)
            if rotation is None or not rotation.steps:
                return True, []
            if self._pick_eligible_step(rotation, 0, now) is not None:
                return True, []
            for step in rotation.steps:
                failing = [r for r in evaluator.evaluate(step.conditions, when=now) if not r.passed]
                if failing:
                    return False, failing
            return False, []
        schedule = deck_to_schedule(deck)
        if not schedule.conditions:
            return True, []
        failing = [r for r in evaluator.evaluate(schedule.conditions, when=now) if not r.passed]
        return (not failing or bool(schedule.fallback_page_id)), failing

    def rotation_status(self) -> dict[str, dict[str, Any]]:
        """Snapshot of per-rotation runtime state, mirroring ``status``.
        Used by the Rotations index to surface ``held`` (no step's
        conditions met), ``quiet`` (devices asleep), and ``failed``
        states without tailing the event log."""
        with self._lock:
            ids = (
                self._rotation_last_status.keys()
                | self._rotation_last_step.keys()
                | self._rotation_last_pushed_at.keys()
            )
            return {
                rid: {
                    "last_status": self._rotation_last_status.get(rid),
                    "last_reason": self._rotation_last_reason.get(rid),
                    "last_step": self._rotation_last_step.get(rid),
                    "last_pushed_at": self._rotation_last_pushed_at.get(rid),
                }
                for rid in ids
            }
