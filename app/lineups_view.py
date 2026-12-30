"""View-model for the Lineups page (``/decks``), redesign round 7.

The page draws every display as a header (what is on screen, what comes
next, a day bar) over its lineups, sorted by when each one plays next. This
module builds that whole picture from plain inputs so it can be unit-tested
without Flask, the stores or a clock:

* **Inputs** (``*Input`` dataclasses): one :class:`DisplayInput` per display,
  carrying its lineups (:class:`LineupInput`), what its glass holds, how it can
  be reached (:class:`app.next_update.Reach`) and its quiet hours.
  :mod:`app.deck_routes` fills them from the deck store and the live state.
* **Builder**: :func:`build_view` turns those into a :class:`LineupsView`.
  Everything (states, the day bar, the week grid, step flags, the header's
  next update) comes from one schedule model, a list of blocks in *week
  minutes* (Monday 00:00 = 0), so no two parts of the page can disagree.
  This mirrors the approved mockup's ``build()`` / ``dayPieces()``.
* **Output** (``*View`` dataclasses): JSON-serialisable via ``to_dict()``;
  the template and ``GET /decks/view.json`` render from the same dict.

:func:`sample_view_model` returns the mockup's demo data (Wednesday 18:12, a
connected Visionect frame in sync and a sleeping kitchen display with a
queued step) run through the real builder, for the frontend and the tests.

Timeline additions keep ``schema_version: 1`` and every existing field.
Each ``DisplayView.week[day].segments`` hold includes ``carried`` (a
``ScreenView`` thumbnail with dashboard ID, name, URL, aspect and dimensions,
or null), ``from_lineup_id``, ``from_prev_day``, ``from_day_label`` (the
originating block's weekday when carried across midnight, otherwise null),
``predicted`` (the clipped stretch starts after now) and ``is_current``.
These describe the schedule's last frame; future holds are predictions.
Window/push segments include ``steps``: ordered advance occurrences with
``index`` (zero-based lineup step), ``dashboard_id``, ``name``, ``thumb_url``,
``aspect``, ``at_min`` (minute on that weekday), ``at_label`` (``clock``),
``current`` and ``next``. Repeated rotations repeat their steps. Only the
first 60 occurrences are included; ``steps_total`` counts all occurrences.
The same scheduler-parity block points drive these times and the day bar.
Timeline thumbnail metadata is resolved once per dashboard per display build and
reused across all seven days. Holds have empty steps and a zero total.
Successful empty scheduler projections never fall back to model delivery
times; model-only next runs are explicitly labelled as scheduled.

Lineup kinds map onto the deck model as follows (see ``deck_model.Deck``):

``cycle``     ``advance`` timer/both on the ``cycle`` trigger: a window from
              ``advance_anchor`` to ``advance_end_at`` (midnight when unset),
              stepping through the pages by their dwell.
``interval``  timer on the ``interval`` trigger: fires every
              ``advance_interval_minutes`` inside an optional window (which may
              wrap past midnight; unset means all day).
``daily``     timer on the ``daily`` trigger: one push at ``advance_fires_at``;
              the frame is then held until the next lineup.
``manual``    a by-hand deck: no window, nothing scheduled.
"""

from __future__ import annotations

import dataclasses
import itertools
import math
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Any, Literal

from app.lineup_reach import blockers, out_of_time
from app.next_update import (
    MODE_CONNECTED,
    MODE_SLEEPS,
    Hold,
    Reach,
    _checkin_at_or_after,
    compute_next_update,
    pause_hold_at,
)
from app.quiet_hours import QuietHoursWindow, is_in_window

DAY_MIN = 1440
WEEK_MIN = 7 * DAY_MIN

DAY_ABBR: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_LETTER: tuple[str, ...] = ("M", "T", "W", "T", "F", "S", "S")
DAY_PLURAL: tuple[str, ...] = (
    "Mondays",
    "Tuesdays",
    "Wednesdays",
    "Thursdays",
    "Fridays",
    "Saturdays",
    "Sundays",
)
ALL_DAYS: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)

LineupKind = Literal["cycle", "interval", "daily", "manual"]
#: ``live`` is the one lineup per display whose picture is on the glass now;
#: ``queued`` has its window open and is next in line (it won the display and
#: has not reached the panel yet, or a higher-priority lineup is ahead of it);
#: ``waiting`` has its window open but its conditions do not pass right now.
LineupStatus = Literal["live", "queued", "waiting", "later_today", "not_today", "off"]
SegmentKind = Literal["window", "hold", "push"]
PillKind = Literal["now", "queued", "next"]
PrimaryAction = Literal["skip", "play", "push"]


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ItemInfo:
    """One item inside a multi-item dashboard (a gallery photo, a quote).

    ``key`` is what the dashboard can be pinned to for a render and a push
    (a photo's file name, a paper's code); empty when the widget has no way to
    show a chosen item. ``version`` changes when that item's picture does, so a
    cached preview is never reused past it."""

    index: int
    label: str
    thumb_url: str = ""
    key: str = ""
    version: str = ""
    preview_url: str = ""


@dataclass(frozen=True)
class DashboardInfo:
    """A dashboard (page) as the Lineups page shows it. ``width``/``height``
    are the size it renders at (0 = unknown, fall back to the display's).
    ``item_count`` > 1 marks a dashboard that shows one of N items per
    visit; ``items`` lists them when known. ``composition_digest`` pins the
    last-sent picture used by the thumbnail and the step's Push now action."""

    id: str
    name: str
    thumb_url: str = ""
    width: int = 0
    height: int = 0
    item_count: int = 1
    items: tuple[ItemInfo, ...] = ()
    composition_digest: str | None = None
    #: the arrows draw it again (a widget that cannot name its items but differs per render)
    draw: bool = False
    #: how many items a draw widget says it draws from (0 = it does not say)
    draw_count: int = 0
    #: the widget lists its items and listed none right now
    empty_list: bool = False
    #: the widget letterboxes its pictures (a gallery set to fit), so item previews do too
    item_fit: bool = False
    missing: bool = False  # a lineup step still points at a deleted dashboard
    #: displays it is bound to, and "Name (WxH)" for each, for the off-display flag
    bound_ids: tuple[str, ...] = ()
    bound_labels: tuple[str, ...] = ()
    order_icon: str = ""
    order_title: str = ""
    refresh_minutes: int = 0  # the scheduler's Page.refresh_minutes cadence


@dataclass(frozen=True)
class StepInput:
    dashboard_id: str
    dwell_minutes: int = 0
    conditional: bool = False
    #: its conditions in plain words: the chip ("Only while Printer B Print status is
    #: running") and the full sentence for its title; whether they pass right now
    #: (``None``: not known)
    cond_label: str = ""
    cond_title: str = ""
    cond_ok: bool | None = None
    #: its conditions pass whenever the lineup runs (``app.lineup_reach``): in a
    #: priority lineup nothing after it can show
    always: bool = False
    #: its conditions, one string each, to see when two dashboards share them
    conditions: tuple[str, ...] = ()
    #: the first of its conditions that fails right now, as what is not so
    #: ("Printer status is not running"); a time window as its minutes instead
    cond_fail: str = ""
    cond_fail_window: tuple[int, int] | None = None


@dataclass(frozen=True)
class RuntimeStep:
    """The scheduler's own idea of a live cycle lineup's step (force-step
    overrides and conditions can move it off the plain schedule). Epochs."""

    step_index: int
    since: float | None = None
    next_at: float | None = None


@dataclass(frozen=True)
class LineupUrls:
    edit: str = ""
    toggle: str = ""
    delete: str = ""
    fire: str = ""
    play: str = ""
    push_step: str = ""
    step_item: str = ""
    window: str = ""
    days: str = ""
    name: str = ""
    order: str = ""
    bind: str = ""
    fit: str = ""
    export: str = ""
    duplicate: str = ""


@dataclass(frozen=True)
class LineupInput:
    """One lineup (deck). ``start``/``end`` are ``HH:MM``; see the module
    docstring for what they mean per ``kind``. ``interval_minutes`` is the
    cadence of an ``interval`` lineup (ignored otherwise)."""

    id: str
    name: str
    kind: LineupKind
    steps: tuple[StepInput, ...]
    enabled: bool = True
    days: tuple[int, ...] = ALL_DAYS
    start: str | None = None
    end: str | None = None
    interval_minutes: int = 0
    runtime: RuntimeStep | None = None
    #: the display was last driven by this lineup and nothing has been sent by hand since
    #: (a by-hand deck it is on, or a step pushed from the page, even on another day)
    playing: bool = False
    urls: LineupUrls = field(default_factory=LineupUrls)
    priority: int = 0  # the highest of those running keeps the display
    last_fired: float | None = None  # epoch of an interval lineup's last fire
    #: whether the scheduler held that last fire back (conditions not met, every
    #: display paused) instead of sending it; ``None`` when it does not remember
    last_held: bool | None = None
    #: the lineup names its display(s), so a step bound elsewhere cannot show
    explicit_display: bool = False
    #: a daily push's stored ``advance_end_at`` (the scheduler ignores it): what
    #: "Add end time" offers first
    end_hint: str | None = None
    #: the scheduler's condition picker would put a step on the panel now (no
    #: conditions, or at least one step's conditions pass). False holds it back.
    ready: bool = True
    #: when not ready: the first condition that fails, in plain words
    #: ("Printer B print status is running"), and every failing one for the tooltip
    waits_for: str = ""
    waits_title: str = ""
    #: a rotation in priority mode: the first step whose conditions pass is shown,
    #: the rest are fallbacks in order (it does not take them in turn)
    priority_mode: bool = False


@dataclass(frozen=True)
class PauseInput:
    """Quiet hours (quiet hours) in day minutes; ``days`` are the weekdays
    the window starts on, ``all_day`` weekdays quiet from midnight to
    midnight. ``start > end`` wraps past midnight."""

    start_min: int
    end_min: int
    days: tuple[int, ...] = ALL_DAYS
    all_day: tuple[int, ...] = ()


@dataclass(frozen=True)
class OnScreenInput:
    dashboard_id: str
    since: float | None = None  # epoch the frame went up / was fetched
    verb: str = "sent"
    #: the lineup that put this frame on the glass (the header's "from ..."), and
    #: whether that is known: ``origin_known`` with no ``lineup_id`` means it came
    #: from somewhere else (a push by hand), so no lineup is live.
    lineup_id: str | None = None
    origin_known: bool = False


@dataclass(frozen=True)
class FrameInput:
    """The frame on a display that no dashboard explains (sent by hand, an
    upload, a webpage): ``label`` names it (``a frame sent by hand``),
    ``thumb_url`` is its immutable thumbnail (empty when the image is gone)
    and ``at`` the epoch it was served or sent."""

    label: str
    thumb_url: str = ""
    at: float | None = None


@dataclass(frozen=True)
class PublishedInput:
    """The frame the server last published for the display (its latest
    render): what a sleeping display picks up at its next check-in."""

    dashboard_id: str
    at: float | None = None  # epoch it was published


@dataclass(frozen=True)
class UpcomingInput:
    """One update the scheduler projects for the display
    (``app.device_upcoming.UpcomingEvent``): when, from which lineup, and
    which dashboard (``None`` when conditions leave it open)."""

    at: float
    lineup_id: str | None = None
    dashboard_id: str | None = None
    cause: str | None = None


@dataclass(frozen=True)
class DisplayShot:
    """A dashboard as one display shows it. A dashboard bound to several
    displays has one thumbnail and one shape (the largest panel's), which is
    wrong on a display of another ratio; this is that display's own picture,
    at its own panel size. ``composition_digest`` is the push to this display
    that the thumbnail is, ``None`` when it is a fresh preview."""

    thumb_url: str
    width: int
    height: int
    composition_digest: str | None = None


@dataclass(frozen=True)
class DisplayInput:
    id: str
    name: str
    width: int
    height: int
    reach: Reach
    lineups: tuple[LineupInput, ...]
    icon: str = ""
    spec: str = ""
    pause: PauseInput | None = None
    on_screen: OnScreenInput | None = None
    hold: Hold | None = None  # an active pause / automation pause
    # The scheduler's own projection, soonest first. ``None`` (tests, the
    # sample) falls back to the schedule model in this module.
    upcoming: tuple[UpcomingInput, ...] | None = None
    # What was last published to it. When known, "queued" means published but
    # not on the glass yet; ``None`` falls back to the schedule model.
    published: PublishedInput | None = None
    # True when ``published`` is authoritative even as ``None`` (the server
    # knows nothing was published), so nothing is reported queued.
    published_known: bool = False
    # The display's settings page (the gear next to its name).
    settings_url: str = ""
    gamut: str = "color"
    grey_levels: int = 0
    dither: str | None = None
    # What is on the glass when no dashboard names it; see ``FrameInput``.
    frame: FrameInput | None = None
    # True when the server knows nothing was ever rendered for the display.
    nothing_sent: bool = False
    # Epoch of the display's last heartbeat, and whether that is recent for
    # its wake interval (so it is not "waiting for check-in").
    last_seen: float | None = None
    heard: bool = False
    # True when the display's kind is itself always on (Meural, Samsung The
    # Frame): a powered frame the server reaches out to, with no connection or
    # heartbeat of its own. A firmware panel set to stay awake is not one; it
    # polls, and its check-ins are worth showing.
    powered: bool = False
    # True when a render exists that a pull/REST display has not fetched yet
    # (its latest digest differs from the last one served, or none was served).
    pending: bool = False
    #: the picture waiting for it when that is no dashboard (a file, a note, a link sent
    #: by hand): the thumbnail of the latest render, "" when it cannot be named
    pending_thumb_url: str = ""
    #: the picture the display actually took, when it reports one. A dashboard's
    #: own thumbnail is its newest render, which for a dashboard that changes on
    #: every render (an album) may be the one still waiting.
    glass_thumb_url: str = ""
    #: dashboard id -> the dashboard as this display shows it, for a dashboard whose
    #: shape here is not the one it has on the other displays it is bound to
    shots: Mapping[str, DisplayShot] = field(default_factory=dict)

    @property
    def always_on(self) -> bool:
        # reach_for_device uses device_service.is_always_on for this mode.
        return self.reach.mode == MODE_CONNECTED and not self.reach.live


# ---------------------------------------------------------------------------
# Output schema
# ---------------------------------------------------------------------------


class _Dict:
    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)  # type: ignore[call-overload,no-any-return]


@dataclass
class NowView(_Dict):
    epoch: float
    iso: str
    weekday: int
    minute: int
    hhmm: str
    tz: str


@dataclass
class LinkView(_Dict):
    """How the display is reached. ``mode`` is ``connected`` / ``sleeps`` /
    ``unknown``; ``label`` is the header tag (``Online``, ``Wakes every 20
    min``)."""

    mode: str
    connected: bool
    live: bool
    label: str
    title: str
    checkin_minutes: int | None
    next_checkin: str | None


@dataclass
class PauseView(_Dict):
    start: str
    end: str
    label: str
    title: str
    start_min: int
    end_min: int
    days: list[bool]
    all_day: list[bool]


@dataclass
class ItemView(_Dict):
    index: int
    label: str
    thumb_url: str
    key: str = ""


@dataclass
class ScreenView(_Dict):
    """A dashboard as a thumbnail: on screen, queued or scheduled."""

    dashboard_id: str
    name: str
    thumb_url: str
    width: int
    height: int
    aspect: str  # CSS aspect-ratio, "1440/2560"
    orientation: Literal["p", "l"]
    since: str | None = None  # HH:MM it went up
    missing: bool = False


@dataclass
class FrameView(_Dict):
    """The header's stand-in for a frame no dashboard explains."""

    label: str
    thumb_url: str
    since: str | None
    title: str


@dataclass
class HeaderNoteView(_Dict):
    """What the header thumb says when it has no image to show: the placeholder that
    stands in for it (``state`` nothing / unavailable / delivering / none). ``title`` is
    the full sentence (tooltip and aria-label)."""

    state: str
    label: str
    sub: str
    title: str


@dataclass
class QueuedThumbView(_Dict):
    """The small second thumbnail on a corner of the header thumb: what waits for the
    frame (a lineup's step, or something sent by hand) and carries the Queued tag. The
    header thumb itself always shows what is on the glass. ``thumb_url`` is empty when
    the waiting picture cannot be shown; the box then carries the tag alone."""

    name: str
    thumb_url: str
    aspect: str
    orientation: Literal["p", "l"]
    label: str
    title: str


@dataclass
class ScheduledView(_Dict):
    lineup_id: str
    lineup_name: str
    step_index: int
    steps_total: int
    dashboard_id: str
    name: str
    since: str
    holding: bool


@dataclass
class QueuedView(_Dict):
    """The scheduled step a sleeping display has not picked up yet."""

    dashboard_id: str
    name: str
    sent_at: str
    lands: str  # "~18:18"
    lands_epoch: float | None


@dataclass
class NextUpdateView(_Dict):
    """The header's next update: what lands, when and why.

    ``at_label`` is what the display gets it (``18:30`` connected, ``~18:18``
    at a check-in); ``text`` the honest sentence; ``from_label``/``pct``/
    ``in_label`` the progress from the previous event; ``then_text`` the one
    after, for a queued step."""

    dashboard_id: str
    name: str
    lineup_id: str | None
    at_epoch: float | None
    at_label: str
    push_at_label: str
    reason: str
    text: str
    warn: bool
    held: bool
    from_label: str
    pct: int
    in_label: str
    then_text: str | None


@dataclass
class NextLinePart(_Dict):
    text: str
    dashboard_id: str | None = None


@dataclass
class NextLineView(_Dict):
    """The quiet line under "Showing X": ``before`` + bold ``at`` + ``after``."""

    before: str
    at: str
    after: str
    title: str
    before_parts: list[NextLinePart] = field(default_factory=list)


@dataclass
class TickView(_Dict):
    minute: int  # minute of the day
    pct: float  # position inside the segment, 0..100
    next: bool
    label: str = ""  # ``minute`` as the page reads it, see ``clock``
    # Only on the next tick: whole minutes and seconds until it fires, and the
    # "Update in ..." flag text (empty when it is a day or more away).
    in_min: int | None = None
    in_sec: int | None = None
    in_label: str = ""
    # Only on the next tick, when the update lands well after it (held by quiet
    # hours, or a sleeper's next check-in): "Mon 6:23 AM". The flag counts to this.
    lands: str = ""


@dataclass
class PointView(_Dict):
    """An advance on the day (lanes in the timeline view)."""

    minute: int
    step_index: int
    dashboard_id: str
    role: Literal["", "now", "waiting", "next"]


@dataclass
class SegmentStepView(_Dict):
    """One advance occurrence in a timeline block, including repeat visits."""

    index: int
    dashboard_id: str
    name: str
    thumb_url: str
    aspect: str
    at_min: int
    at_label: str
    current: bool
    next: bool


@dataclass
class SegmentView(_Dict):
    lineup_id: str
    lineup_name: str
    kind: SegmentKind
    start_min: int
    end_min: int
    left_pct: float
    width_pct: float
    live: bool
    planned: bool  # a window on a day other than today
    title: str
    label: str
    ticks: list[TickView]
    points: list[PointView]
    carried: ScreenView | None = None
    from_lineup_id: str | None = None
    from_prev_day: bool = False
    from_day_label: str | None = None
    predicted: bool = False
    is_current: bool = False
    steps: list[SegmentStepView] = field(default_factory=list)
    steps_total: int = 0
    #: the row the block sits on when windows overlap (0 = the main bar); see
    #: :func:`assign_lanes`
    lane: int = 0
    #: today's open window only: its lineup's status ("live", "queued", "waiting")
    state: str = ""


@dataclass
class PauseSegmentView(_Dict):
    start_min: int
    end_min: int
    left_pct: float
    width_pct: float
    title: str
    # Where this stretch lies under a lineup's own block (a lineup that runs
    # all day has no hold to show it): ``[{left_pct, width_pct}]``, drawn as a
    # hatched edge along the block so quiet hours are still visible.
    over: list[dict[str, float]] = field(default_factory=list)


@dataclass
class StartLabelView(_Dict):
    """A block's start time under the day bar, at the block's left edge."""

    minute: int
    pct: float
    label: str  # clock(minute): the page's clock style
    n: int  # label length: the scale font is monospace, so its width in ch
    hide: str  # "h0 h2": bar-width tiers (SCALE_TIERS) where it is dropped


@dataclass
class DayBarView(_Dict):
    weekday: int
    label: str  # "Wed"
    relative: str  # "today", "tomorrow", "yesterday", "in 3 days"
    is_today: bool
    now_min: int | None
    now_pct: float | None
    segments: list[SegmentView]
    pause: list[PauseSegmentView]
    aria_label: str
    absent: list[str]  # lineups that do not run that day: "Breakfast, runs Tue + Wed"
    now_label: str | None = None  # ``now_min`` as the page reads it, see ``clock``
    # Block start labels instead of the 00-24 axis; None (axis) for 1-2 blocks.
    starts: list[StartLabelView] | None = None
    #: rows of blocks: 1 unless windows overlap that day (``SegmentView.lane``)
    lanes: int = 1


@dataclass
class WindowView(_Dict):
    start: str
    end: str | None  # None for a single push ("at 22:00")
    label: str  # "17:00–20:00" / "at 22:00"
    start_min: int
    end_min: int
    is_point: bool
    wraps: bool
    overlaps_pause: bool
    pause_title: str | None
    editable: bool
    end_hint: str | None = None  # a push's remembered end, offered by "Add end time"


@dataclass
class ProgressView(_Dict):
    refreshes_today: int
    window_pct: int | None
    ends_in_minutes: int | None
    ends_in_label: str | None  # "1h 48m"
    starts_in_minutes: int | None
    starts_in_label: str | None  # "3h 48m"
    title: str
    #: a block that runs all day and carries on into the next day: it has no end to
    #: count down to, so there is no bar and no ends-in; only an interruption is said
    always_on: bool = False
    #: always-on only: minutes until the display's quiet hours pause it (None: none soon),
    #: or the label of when they end while it is paused now
    pauses_in_minutes: int | None = None
    pauses_in_label: str | None = None
    paused_until_label: str | None = None


@dataclass
class NextRunView(_Dict):
    epoch: float
    week_minute: int
    hhmm: str
    weekday: int
    day_label: str  # "today", "tomorrow", "Sat"
    main: str  # "today 22:00", "Thu 06:30"
    sub: str  # "in 3 h 48 min", "tomorrow", "in 3 days"
    text: str  # "next Thu 06:30"
    lands: str  # when it reaches the display: "06:30", "~06:38"
    held: bool
    note: str


@dataclass
class PillView(_Dict):
    kind: PillKind
    label: str
    title: str


@dataclass
class OffWhyView(_Dict):
    """Why a greyed row is greyed: its pictures are not in black and white."""

    label: str  # "Not today", "Done for today", "Off", "Not playing"
    title: str


@dataclass
class StepView(_Dict):
    index: int
    position: str  # "3/6" or "only"
    dashboard_id: str
    name: str
    thumb_url: str
    width: int
    height: int
    aspect: str
    orientation: Literal["p", "l"]
    dwell_minutes: int
    conditional: bool
    item_count: int
    items: list[ItemView]
    current: bool  # the step the schedule says is up now
    next: bool
    queued: bool
    on_screen: bool
    pill: PillView | None
    #: "else" between the choices of a priority lineup (the first that passes)
    separator: Literal["arrow", "loop", "else", ""]
    push_title: str
    composition_digest: str | None = None
    #: items can be chosen: each has a ``key`` the preview and Push now accept
    pick_items: bool = False
    #: "draw next": the arrows render the dashboard again; there is no list to choose from
    draw_items: bool = False
    draw_count: int = 0
    refresh_label: str = ""
    refresh_title: str = ""
    order_icon: str = ""
    order_title: str = ""
    #: lists its items, listed none, but has been sent before: still a collection
    stacked: bool = False
    item_fit: bool = False
    missing: bool = False  # its dashboard was deleted; the scheduler cannot show it
    #: its dashboard is bound only to other displays, so this one never shows it
    off_display: bool = False
    off_display_note: str = ""  # "Bound to Frame (480×800)"
    #: see ``StepInput``: the chip under a conditional step and its title
    cond_label: str = ""
    cond_title: str = ""
    cond_ok: bool | None = None
    #: an unconditional step of a priority lineup: shown when none before it is
    fallback: bool = False
    #: a priority lineup's step that can never show: an earlier one (index
    #: ``blocked_by``) always passes first. ``never_title`` says so in words.
    never: bool = False
    never_title: str = ""
    blocked_by: int = -1
    blocked_by_name: str = ""
    #: while a priority lineup runs, why this step is not the one shown:
    #: "Waiting: Photos is ahead of it" / "Skipped: outside 11 PM–3 AM"
    reason: str = ""
    reason_kind: Literal["waiting", "skipped", ""] = ""


@dataclass
class LiveNowView(_Dict):
    """The current step, shown under the progress bar of a folded live row."""

    scheduled_name: str
    on_screen_name: str | None
    in_sync: bool
    lands: str | None


@dataclass
class ActionsView(_Dict):
    primary: PrimaryAction
    primary_label: str
    edit_url: str
    toggle_url: str
    delete_url: str
    fire_url: str
    play_url: str
    push_step_url: str
    window_url: str
    days_url: str
    can_push_step: bool
    bind_url: str = ""
    fit_url: str = ""
    step_item_url: str = ""
    name_url: str = ""
    order_url: str = ""
    export_url: str = ""
    duplicate_url: str = ""


@dataclass
class LateView(_Dict):
    """Dashboards that never show because the lineup ends before their turn."""

    note: str  # "Too short to show 2 dashboards."
    #: how long each can stay up for all of them to show; 0 when that is no help
    fit_minutes: int
    fit_label: str  # "Show each for 20 min"


@dataclass
class LineupView(_Dict):
    id: str
    name: str
    display_id: str
    kind: LineupKind
    badge: str  # "Rotation", "Daily", "Interval", "By hand"
    mode_label: str  # "Rotation", "Daily push", "Interval", "By hand"
    enabled: bool
    status: LineupStatus
    status_label: str  # "Live", "Later today", "Tue–Fri", "Weekends", "Off"
    holding: bool  # its last frame is held on the panel right now
    days: list[bool]
    today_index: int
    days_label: str
    days_text: str  # "every day" / "Mon, Tue, Wed"
    window: WindowView | None
    step_count: int
    step_minutes: int | None  # None when the steps' dwells differ
    step_label: str  # "30m"
    cycle_minutes: int
    cycle_label: str  # "3h"
    refreshes_today: int
    progress: ProgressView | None
    next_run: NextRunView | None
    live_now: LiveNowView | None
    folded: bool
    steps: list[StepView]
    actions: ActionsView
    sort_minutes: int  # minutes until it plays next (live = 0)
    warnings: list[str] = field(default_factory=list)
    display_removed: bool = False
    missing_count: int = 0  # steps whose dashboard was deleted; not in step_count
    # Set on the rows drawn grey (status not_today / off): the reason, as a tag.
    off_why: OffWhyView | None = None
    #: queued / waiting: why, in a few words ("lands ~1:25 PM", "behind Night",
    #: "until Printer B print status is running"); ``status_title`` is the full sentence
    status_reason: str = ""
    status_title: str = ""
    priority: int = 0  # shared with the timeline drag and day-toggle guards
    #: see ``LineupInput.priority_mode``
    priority_mode: bool = False
    late: LateView | None = None


@dataclass
class DisplayView(_Dict):
    id: str
    name: str
    icon: str
    orientation: Literal["p", "l"]
    width: int
    height: int
    size_label: str  # "1440×2560"
    spec: str
    link: LinkView
    pause: PauseView | None
    refreshes_today: int
    on_screen: ScreenView | None
    scheduled: ScheduledView | None
    in_sync: bool
    queued: QueuedView | None
    next_update: NextUpdateView | None
    next_line: NextLineView
    show_title: str
    push_lands: str  # "lands now" / "lands ~18:18"
    selected_day: int
    day: DayBarView
    week: list[DayBarView]
    lineups: list[LineupView]
    # False when the server cannot tell what the glass holds (a sleeping
    # display that has not fetched the latest frame, nothing sent yet).
    on_screen_known: bool = True
    show_suffix: str = ""
    show_lineup_name: str = ""
    show_lineup_url: str = ""
    status_title: str = ""
    settings_url: str = ""
    refreshes_title: str = ""
    gamut: str = "color"
    grey_levels: int = 0
    dither: str | None = None
    # With no dashboard on screen: the frame that is (``frame``), or the
    # honest "Nothing sent yet" (``nothing_sent``), or ``show_note`` tells
    # whether the display is quiet (", waiting for check-in") or was heard.
    frame: FrameView | None = None
    nothing_sent: bool = False
    show_note: str = ""
    # Additive: the dashed placeholder text when the header has no image, and
    # the small queued thumbnail on its corner when a newer frame waits behind the
    # shown one (the header thumb itself never carries the Queued tag).
    placeholder: HeaderNoteView | None = None
    queued_thumb: QueuedThumbView | None = None


@dataclass
class LineupsView(_Dict):
    now: NowView
    selected_day: int
    fold_default: bool
    lineup_count: int
    displays: list[DisplayView]
    unassigned: list[LineupView]
    schema_version: int = 1  # bumped only for a breaking change to this shape
    # The clock style every label here uses (``h12`` / ``h23``, see ``clock``);
    # the page's redraw formats with it too.
    time_cycle: str = "h23"


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------


_HHMM_RE = re.compile(r"([0-9]{1,2}):([0-9]{2})", re.ASCII)


def pause_label(p: PauseInput) -> str:
    """``23:00–06:30``; ``All day`` (or ``All day Sat, Sun``) for pause
    hours that are only whole days, which would otherwise read 00:00–00:00."""
    if not p.days and p.all_day:
        days = sorted(set(p.all_day))
        return "All day" if len(days) == 7 else "All day " + ", ".join(DAY_ABBR[d] for d in days)
    return clock_range(p.start_min, p.end_min)


def parse_hhmm(value: str | None) -> int | None:
    """``"06:30"`` -> 390; ``"24:00"`` -> 1440; anything else -> None.
    ASCII digits only (``str.isdigit`` also takes other scripts' digits)."""
    if not value or not isinstance(value, str):
        return None
    match = _HHMM_RE.fullmatch(value.strip())
    if match is None:
        return None
    h, m = int(match.group(1)), int(match.group(2))
    if h == 24 and m == 0:
        return DAY_MIN
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h * 60 + m


def hhmm(minutes: int) -> str:
    m = minutes % DAY_MIN
    return f"{m // 60:02d}:{m % 60:02d}"


def end_hhmm(minutes: int) -> str:
    """A window end: ``24:00`` rather than ``00:00`` at midnight."""
    return "24:00" if minutes > 0 and minutes % DAY_MIN == 0 else hhmm(minutes)


# The page's clock style (``app.locale_resolve.time_cycle``): ``h23`` reads
# ``18:30``, ``h12`` reads ``6:30 PM``. :func:`build_view` sets it for its
# build; labels read it through :func:`clock`. ``hhmm`` stays the canonical
# 24-hour data form (inputs, edit payloads, ``*.start`` / ``*.end``).
_TIME_CYCLE: ContextVar[str] = ContextVar("lineups_time_cycle", default="h23")


@contextmanager
def using_time_cycle(cycle: str) -> Iterator[None]:
    """Labels built inside read on ``cycle`` (``h12`` / ``h23``)."""
    token = _TIME_CYCLE.set("h12" if cycle == "h12" else "h23")
    try:
        yield
    finally:
        _TIME_CYCLE.reset(token)


def clock(minutes: int, *, end: bool = False, cycle: str | None = None) -> str:
    """A time label in the page's clock style. ``h23``: ``06:30``, with
    ``end`` a midnight end reads ``24:00``. ``h12``: ``6:30 AM``, ``11 PM``
    (whole hours drop ``:00``), noon ``12 PM``, midnight ``12 AM`` at either
    end, a narrow no-break space before AM/PM. Mirrors ``clock`` in
    static/lineups_render.js; change both together."""
    if (cycle or _TIME_CYCLE.get()) != "h12":
        return end_hhmm(minutes) if end else hhmm(minutes)
    h, m = divmod(minutes % DAY_MIN, 60)
    return f"{h % 12 or 12}{f':{m:02d}' if m else ''}\u202f{'AM' if h < 12 else 'PM'}"


def update_in_label(minutes: int) -> str:
    """The flag over the next advance: "Update in 5 min". Mirrors
    updateInLabel() in static/lineups_render.js; change both together. Empty
    from a day on, where it would only be noise."""
    if minutes >= DAY_MIN:
        return ""
    if minutes < 1:
        return "Update in under a minute"
    h, m = divmod(minutes, 60)
    if not h:
        return f"Update in {m} min"
    return f"Update in {h} h" + (f" {m} min" if m else "")


def clock_range(start: int, end: int) -> str:
    """``06:30–08:00`` / ``6:30 AM–8 AM``."""
    return f"{clock(start)}–{clock(end, end=True)}"


def rel_long(minutes: int) -> str:
    """``1 h 48 min`` / ``18 min`` / ``3 h``."""
    minutes = max(0, int(minutes))
    h, m = divmod(minutes, 60)
    if h:
        return f"{h} h" + (f" {m} min" if m else "")
    return f"{m} min"


def rel_short(minutes: int) -> str:
    """``1h 48m`` / ``18m`` / ``3h``."""
    return rel_long(minutes).replace(" min", "m").replace(" h", "h")


def dur_short(minutes: int) -> str:
    """Step / cycle chips: ``30m``, ``1h``, ``1h30``."""
    if minutes >= 60 and minutes % 60 == 0:
        return f"{minutes // 60}h"
    if minutes > 60:
        return f"{minutes // 60}h{minutes % 60:02d}"
    return f"{minutes}m"


def days_label(days: Sequence[int]) -> str:
    """The tag a not-today row wears: ``Daily``, ``Weekends``, ``Weekdays``,
    ``Mondays``, a run ``Tue–Fri``, else ``Mon Wed``."""
    ds = sorted(set(days))
    if len(ds) == 7:
        return "Daily"
    if not ds:
        return "No days"
    if ds == [5, 6]:
        return "Weekends"
    if ds == [0, 1, 2, 3, 4]:
        return "Weekdays"
    if len(ds) == 1:
        return DAY_PLURAL[ds[0]]
    if all(b == a + 1 for a, b in itertools.pairwise(ds)):
        return f"{DAY_ABBR[ds[0]]}–{DAY_ABBR[ds[-1]]}"
    return " ".join(DAY_ABBR[d] for d in ds)


def day_relative(day: int, today: int) -> str:
    diff = (day - today) % 7
    if diff == 0:
        return "today"
    if diff == 1:
        return "tomorrow"
    if diff == 6:
        return "yesterday"
    return f"in {diff} days"


def _aspect(w: int, h: int) -> tuple[str, Literal["p", "l"]]:
    if w <= 0 or h <= 0:
        return "16/10", "l"
    return f"{w}/{h}", ("p" if h > w else "l")


def _pct(minutes: float) -> float:
    return round(minutes / DAY_MIN * 100, 4)


# Bar widths, in the scale font's ch, at which start labels are laid out;
# CSS container queries pick the set for the bar's real width, no JS needed.
SCALE_TIERS = (*range(36, 97, 4), 108, 120)
_LABEL_GAP = 0.5  # ch between two labels


def start_labels(segments: Sequence[SegmentView]) -> list[StartLabelView] | None:
    """Start labels for a day bar with more than two blocks (windows and
    pushes; holds are filler). At each tier width the longest block, then the
    earliest, keeps its label; one that would touch a kept label is dropped
    there. A label too close to the end slides left to stay on the bar.
    static/lineups_render.js startLabels is the twin."""
    blocks = [s for s in segments if s.kind != "hold"]
    if len(blocks) <= 2:
        return None
    longest: dict[int, int] = {}
    for b in blocks:
        longest[b.start_min] = max(longest.get(b.start_min, 0), b.end_min - b.start_min)
    order = sorted(longest, key=lambda m: (-longest[m], m))
    text = {m: clock(m) for m in longest}
    hide: dict[int, list[str]] = {m: [] for m in longest}
    for i, w in enumerate(SCALE_TIERS):
        kept: list[tuple[float, float]] = []
        for m in order:
            n = len(text[m])
            left = min(m / DAY_MIN * w, w - n)
            if all(left >= b + _LABEL_GAP or left + n + _LABEL_GAP <= a for a, b in kept):
                kept.append((left, left + n))
            else:
                hide[m].append(f"h{i}")
    return [
        StartLabelView(m, _pct(m), text[m], len(text[m]), " ".join(hide[m]))
        for m in sorted(longest)
    ]


# ---------------------------------------------------------------------------
# Schedule model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Point:
    t: int  # week minute
    i: int  # step index


@dataclass
class _Block:
    lineup: LineupInput
    s: int
    e: int
    pts: list[_Point]
    push: bool
    hold: bool = False
    last: int = 0  # holds: the step index left on the panel
    after: _Block | None = None
    next: _Block | None = None
    #: Spans of the run higher priority lineups have the display for, with those
    #: lineups; ``pts`` has nothing in them (:func:`_apply_priority`).
    away: list[tuple[int, int, list[LineupInput]]] = field(default_factory=list)
    beaten: LineupInput | None = None  # a push another lineup's send replaces


def _dwells(lineup: LineupInput) -> list[int]:
    return [max(1, s.dwell_minutes or 1) for s in lineup.steps]


def _late_steps(lineup: LineupInput) -> list[bool]:
    """Per dashboard of a rotation, whether its turn comes only after the end."""
    n = len(lineup.steps)
    win = window_minutes(lineup)
    if lineup.kind != "cycle" or n < 2 or lineup.priority_mode or win is None:
        return [False] * n
    return out_of_time(
        _dwells(lineup),
        win[1] - win[0],
        [
            () if st.always or not st.conditional else st.conditions or (f"dashboard {i}",)
            for i, st in enumerate(lineup.steps)
        ],
    )


def fit_minutes(lineup: LineupInput) -> int:
    """How long each dashboard can stay up for all of them to show before the
    lineup ends, or 0 when they already do (or the window has no room)."""
    win = window_minutes(lineup)
    if win is None or not any(_late_steps(lineup)):
        return 0
    return (win[1] - win[0]) // len(lineup.steps)


def _late_view(lineup: LineupInput, d: DisplayInput) -> LateView | None:
    count = sum(_late_steps(lineup))
    if not count:
        return None
    fit = fit_minutes(lineup)
    # A display that wakes less often than that would still miss some.
    if d.reach.mode == MODE_SLEEPS and d.reach.cadence_stable and (d.reach.gap_s or 0) > fit * 60:
        fit = 0
    return LateView(
        f"Too short to show {count} dashboard{'' if count == 1 else 's'}.",
        fit,
        f"Show each for {rel_long(fit)}" if fit else "",
    )


def _always_on(lineup: LineupInput, block: _Block) -> bool:
    """A cycle or interval block that fills its calendar day (00:00 to 24:00) and whose
    next day is on too, so it never reaches an end: it carries on at midnight. Not a
    block that merely ends at midnight (06:00 to 24:00), and not the last day of a run
    (a Friday-only block really does stop at Friday's midnight)."""
    if lineup.kind not in ("cycle", "interval") or block.push or block.hold:
        return False
    if block.s % DAY_MIN != 0 or block.e - block.s != DAY_MIN:
        return False
    return ((block.s // DAY_MIN + 1) % 7) in lineup.days


def window_minutes(lineup: LineupInput) -> tuple[int, int] | None:
    """``(start, end)`` in day minutes, for showing the window: ``end`` may
    exceed 1440 for a window that wraps past midnight and equals
    ``start`` for a single push. ``None`` for a lineup with no time window
    (by hand). What actually runs is :func:`day_spans`."""
    if lineup.kind == "manual":
        return None
    if lineup.kind == "daily":
        s = parse_hhmm(lineup.start)
        return None if s is None else (s, s)
    if lineup.kind == "cycle":
        s = parse_hhmm(lineup.start) or 0
        e = parse_hhmm(lineup.end)
        # An end equal to the start is no end: the engine runs such a cycle
        # from its anchor to midnight (``scheduler._compute_step_state``).
        if e is None or e == s:
            e = DAY_MIN
        return (s, e + DAY_MIN if e < s else e)
    s0 = parse_hhmm(lineup.start)
    e0 = parse_hhmm(lineup.end)
    if s0 is None and e0 is None:
        return (0, DAY_MIN)
    s = s0 if s0 is not None else 0
    e = DAY_MIN if e0 is None else e0
    return (s, e if e >= s else e + DAY_MIN)


def day_spans(lineup: LineupInput) -> list[tuple[int, int]]:
    """The ``[start, end)`` spans, in minutes of one calendar day, a lineup
    runs on each of its days. Mirrors the scheduler's gates: every weekday is
    judged on its own clock for intervals, so a Monday-only ``22:00``-``06:00`` interval
    window runs Monday 00:00-06:00 and Monday 22:00-24:00 and nothing on
    Tuesday (``device_upcoming._window_contains``); an interval window's end
    minute is inclusive; a cycle belongs to its start day and stops at its end (or midnight)."""
    if lineup.kind == "manual":
        return []
    if lineup.kind == "daily":
        s = parse_hhmm(lineup.start)
        return [] if s is None or s >= DAY_MIN else [(s, s)]
    if lineup.kind == "cycle":
        win = window_minutes(lineup)
        return [win] if win is not None else []
    s0 = parse_hhmm(lineup.start)
    e0 = parse_hhmm(lineup.end)
    if s0 is None and e0 is None:
        return [(0, DAY_MIN)]
    s = s0 if s0 is not None else 0
    if e0 is None:
        return [(s, DAY_MIN)]
    e = min(DAY_MIN, e0 + 1)
    if s <= e0:
        return [(s, e)]
    return [(0, e), (s, DAY_MIN)]


def _blocks_for(lineup: LineupInput, last_fired: int | None = None) -> list[_Block]:
    """The lineup's runs in week minutes (Monday 00:00 = 0). ``last_fired``
    (a week minute) re-anchors an interval lineup's fires on its cooldown:
    the scheduler fires an interval ``interval`` minutes after the last
    actual fire, not on a grid from the window start."""
    spans = day_spans(lineup)
    if not spans or not lineup.steps:
        return []
    n = len(lineup.steps)
    dwell = _dwells(lineup)
    out: list[_Block] = []
    for day in sorted(set(lineup.days)):
        for ws, we in spans:
            s = day * DAY_MIN + ws
            e = day * DAY_MIN + we
            pts: list[_Point] = []
            if lineup.kind == "daily":
                pts.append(_Point(s, 0))
            elif lineup.kind == "interval":
                step = max(1, lineup.interval_minutes or 1)
                t = s
                if last_fired is not None and s <= last_fired < e:
                    t = last_fired - ((last_fired - s) // step) * step
                while t < e and len(pts) < 2000:
                    pts.append(_Point(t, 0))
                    t += step
            else:
                t, i = s, 0
                while t < e and len(pts) < 2000:
                    pts.append(_Point(t, i % n))
                    t += dwell[i % n]
                    i += 1
            out.append(_Block(lineup, s, e, pts, push=lineup.kind == "daily"))
    return out


def _always_ready(lineup: LineupInput) -> bool:
    """Whether some dashboard of the lineup can show whenever it runs."""
    return any(st.always or not st.conditional for st in lineup.steps)


def _apply_priority(blocks: list[_Block], now_abs: int) -> None:
    """Take out the sends the scheduler skips: while a higher priority cycle
    or interval lineup runs (``Scheduler._screen_owners``), and all but one of
    those due at the same minute. A cycle comes back with its current step when
    the higher one ends, an interval with the refresh it missed.

    A lineup that shows only under conditions counts for the run in progress,
    when they pass now: nobody knows whether they will later. Mirrored by
    ``applyPriority`` in static/lineups_render.js."""
    counts = [
        b for b in blocks if b.lineup.ready and (_always_ready(b.lineup) or _within(b, now_abs))
    ]
    owners = [b for b in counts if not b.push and b.pts]
    for b in blocks:
        spans = sorted(
            (
                (max(o.s + off, b.s), min(o.e + off, max(b.e, b.s + 1)), o)
                for o in owners
                if o.lineup.priority > b.lineup.priority
                for off in (-WEEK_MIN, 0, WEEK_MIN)
                if o.s + off < max(b.e, b.s + 1) and o.e + off > b.s
            ),
            key=lambda span: span[:2],
        )
        for start, end, owner in spans:
            if b.away and start <= b.away[-1][1]:
                first, last, who = b.away[-1]
                if owner.lineup not in who:
                    who.append(owner.lineup)
                b.away[-1] = (first, max(end, last), who)
            else:
                b.away.append((start, end, [owner.lineup]))
    for b in blocks:
        if not b.away or not b.pts:
            continue
        if b.push:
            b.beaten, b.pts = max(b.away[0][2], key=_tie_key), []
            continue
        grid = b.pts
        kept: list[_Point] = []
        if b.lineup.kind == "interval":
            step, t = max(1, b.lineup.interval_minutes or 1), grid[0].t
            while t < b.e and len(kept) < 2000:
                until = next((e for s, e, _ in b.away if s <= t < e), None)
                if until is None:
                    kept.append(_Point(t, 0))
                t = t + step if until is None else until
        else:
            kept = [p for p in grid if not any(s <= p.t < e for s, e, _ in b.away)]
            due = {p.t for p in kept}
            for _, end, _ in b.away:
                if end < b.e and end not in due:
                    kept.append(_Point(end, [p.i for p in grid if p.t <= end][-1]))
            kept.sort(key=lambda p: p.t)
        b.pts = kept
    # Due at the same minute: one goes out, the scheduler's winner.
    best: dict[int, _Block] = {}
    for b in counts:
        for p in b.pts:
            other = best.get(p.t % WEEK_MIN)
            if other is None or _tie_key(b.lineup) > _tie_key(other.lineup):
                best[p.t % WEEK_MIN] = b
    for b in counts:
        winners = [best[p.t % WEEK_MIN] for p in b.pts]
        if b.push and winners and winners[0].lineup is not b.lineup:
            b.beaten = winners[0].lineup
        b.pts = [p for p, w in zip(b.pts, winners, strict=True) if w.lineup is b.lineup]


@dataclass
class _Model:
    blocks: list[_Block]
    holds: list[_Block]
    live_block: _Block | None
    live_hold: _Block | None


def _within(x: _Block, now_abs: int) -> bool:
    return (x.s <= now_abs < x.e) or (x.s <= now_abs + WEEK_MIN < x.e)


def _rank(lineup: LineupInput) -> int:
    """The scheduler's kind rank on a tie (``device_upcoming._coalesce``):
    a timed record over a cycle."""
    return 0 if lineup.kind == "cycle" else 2


def _tie_key(lineup: LineupInput) -> tuple[int, int, str]:
    """Of several due at the same moment, the highest goes out."""
    return (lineup.priority, _rank(lineup), lineup.id)


def _running(b: _Block, now_abs: int) -> bool:
    """Its window is open now, whether or not it has the display."""
    return not b.push and not b.hold and bool(b.lineup.steps) and _within(b, now_abs)


def _away_now(b: _Block, now_abs: int) -> tuple[int, LineupInput] | None:
    """``(until, by)`` while a higher priority lineup has the display, in week
    minutes relative to now."""
    for s, e, who in b.away:
        for off in (0, -WEEK_MIN):
            if s + off <= now_abs < e + off:
                return e + off, max(who, key=_tie_key)
    return None


def _last_fire_at(block: _Block, now_abs: int) -> int:
    off = 0 if block.s <= now_abs else -WEEK_MIN
    fired = [p.t + off for p in block.pts if p.t + off <= now_abs]
    return max(fired) if fired else block.s + off


def _block_key(b: _Block) -> tuple[int, int, str]:
    return (b.s, b.e, b.lineup.id)


def _holds_for(blocks: Sequence[_Block]) -> list[_Block]:
    """Where a run ends with nothing else running, the panel keeps its last
    frame until the next one starts. Mirrored by ``holdsOf`` in
    static/lineups_render.js."""
    out: dict[int, _Block] = {}
    for b in blocks:
        others = [
            (o, off)
            for o in blocks
            if o is not b or len(blocks) == 1
            for off in (-WEEK_MIN, 0, WEEK_MIN)
        ]
        if any(o.lineup.ready and o.s + off <= b.e < o.e + off for o, off in others):
            continue
        ahead = [
            (o.s + off, k, o)
            for k, (o, off) in enumerate(others)
            if o.s + off > b.e or (o.s + off == b.e and o.s + off > b.s)
        ]
        if not ahead:
            continue
        start, _, nx = min(ahead, key=lambda x: x[:2])
        at = b.e % WEEK_MIN
        kept = out.get(at)
        if start > b.e and (
            kept is None
            or kept.after is None
            or (b.pts[-1].t % WEEK_MIN, *_tie_key(b.lineup))
            > (kept.after.pts[-1].t % WEEK_MIN, *_tie_key(kept.lineup))
        ):
            out[at] = _Block(
                b.lineup, b.e, start, [], push=False, hold=True, last=b.pts[-1].i, after=b, next=nx
            )
    return list(out.values())


def _build_model(lineups: Sequence[LineupInput], clk: _Clock | None = None) -> _Model:
    now_abs = clk.now_abs if clk is not None else 0
    blocks: list[_Block] = []
    for lineup in lineups:
        if not lineup.enabled:
            continue
        last = (
            clk.week_minute(lineup.last_fired)
            if clk is not None and lineup.last_fired is not None
            else None
        )
        blocks.extend(_blocks_for(lineup, last))
    blocks.sort(key=_block_key)
    _apply_priority(blocks, now_abs)
    model = _Model(blocks, _holds_for([b for b in blocks if b.pts]), None, None)
    # With overlapping windows of the same priority the panel shows whichever
    # fired last. A lineup whose conditions fail right now does not fire, so it
    # is out, and so is one a higher priority lineup keeps off the display.
    live = [
        b
        for b in blocks
        if b.pts and b.lineup.ready and _within(b, now_abs) and _away_now(b, now_abs) is None
    ]
    fired = [b for b in live if _live_step(b, now_abs)[1] <= now_abs]
    live = fired or live
    live_block = (
        max(
            live,
            key=lambda b: (_last_fire_at(b, now_abs), *_tie_key(b.lineup)),
        )
        if live
        else None
    )
    model.live_block = live_block
    if live_block is None:
        model.live_hold = next((h for h in model.holds if _within(h, now_abs)), None)
    return model


def _rel_now(t: int, now_abs: int) -> int:
    """A week minute as an offset from now, in [now - week, now + week)."""
    return t if t >= now_abs - WEEK_MIN // 2 else t + WEEK_MIN


@dataclass(frozen=True)
class _Scheduled:
    lineup: LineupInput
    index: int
    at: int  # week minute (may be < now or relative)
    hold: bool


def _live_step(block: _Block, now_abs: int) -> tuple[int, int, int | None]:
    """``(step index, since, next advance)`` for a live window, in week
    minutes relative to ``now_abs`` (the window may have started last week)."""
    off = 0 if block.s <= now_abs < block.e else -WEEK_MIN
    cur = block.pts[0]
    nxt: int | None = None
    for p in block.pts:
        if p.t + off <= now_abs:
            cur = p
        else:
            nxt = p.t + off
            break
    return cur.i, cur.t + off, nxt


def _scheduled_now(model: _Model, now_abs: int) -> _Scheduled | None:
    lb = model.live_block
    if lb is not None and lb.pts:
        idx, since, _ = _live_step(lb, now_abs)
        return _Scheduled(lb.lineup, idx, since, hold=False)
    lh = model.live_hold
    if lh is not None:
        since = lh.s if lh.s <= now_abs else lh.s - WEEK_MIN
        return _Scheduled(lh.lineup, lh.last, since, hold=True)
    return None


def _next_start(blocks: Sequence[_Block], now_abs: int) -> int | None:
    fut = sorted(b.s if b.s > now_abs else b.s + WEEK_MIN for b in blocks)
    return fut[0] if fut else None


def _next_fire(model: _Model, after: int) -> tuple[int, _Block, _Point] | None:
    """The first fire strictly after week minute ``after``; on a tie the
    record the scheduler's tick leaves on the panel (highest priority, then
    kind, then id)."""
    found: list[tuple[int, _Block, _Point]] = []
    for b in model.blocks:
        for off in (-WEEK_MIN, 0, WEEK_MIN):
            p = next((p for p in b.pts if p.t + off > after), None)
            if p is not None:
                found.append((p.t + off, b, p))
                break
    if not found:
        return None
    first = min(t for t, _, _ in found)
    tied = [f for f in found if f[0] == first]
    return max(tied, key=lambda f: _tie_key(f[1].lineup))


def _last_push(model: _Model, now_abs: int) -> tuple[int, _Block] | None:
    """The most recent daily push at or before now that went out (``(week
    minute, block)``, the minute possibly last week); on a tie the scheduler's
    winner."""
    found: list[tuple[int, _Block]] = []
    for b in model.blocks:
        # A push already behind us went out or not as the conditions stood
        # then, which the scheduler's record of its last fire says. The gate as
        # it reads now only stands in when there is no such record.
        lu = b.lineup
        went = (not lu.last_held) if lu.last_held is not None else lu.ready
        if b.push and went:
            t = b.s if b.s <= now_abs else b.s - WEEK_MIN
            found.append((t, b))
    if not found:
        return None
    return max(
        found, key=lambda f: (f[0], f[1].lineup.priority, _rank(f[1].lineup), f[1].lineup.id)
    )


#: A Monday, so ``_REF_MONDAY + week minutes`` has the right weekday for the
#: quiet-hours predicates, which take a wall-clock datetime.
_REF_MONDAY = datetime(2024, 1, 1)


def _quiet_window(pause: PauseInput) -> QuietHoursWindow:
    a, b = pause.start_min % DAY_MIN, pause.end_min % DAY_MIN
    return QuietHoursWindow(
        time(a // 60, a % 60),
        time(b // 60, b % 60),
        frozenset(pause.days),
        frozenset(pause.all_day),
    )


def _pause_parts(pause: PauseInput | None, day: int) -> list[tuple[int, int]]:
    """Pause-hour spans on weekday ``day``, ``[start, end)`` in day minutes.
    The same rule as ``quiet_hours.is_in_window`` (a test holds the two
    together): each weekday on its own clock, end minute included."""
    if pause is None:
        return []
    if day in pause.all_day:
        return [(0, DAY_MIN)]
    if day not in pause.days:
        return []
    a, b = pause.start_min % DAY_MIN, pause.end_min % DAY_MIN
    if a <= b:
        return [(a, min(DAY_MIN, b + 1))]
    return [(0, b + 1), (a, DAY_MIN)]


def _pause_display_parts(pause: PauseInput | None, day: int) -> list[tuple[int, int]]:
    """Quiet hours as the page *draws and flags* them: :func:`_pause_parts`
    with the end treated as exclusive, so a pause "23:00–06:30" ends at 06:30
    on the bar and a lineup starting at 06:30 touches it without a one-minute
    sliver or a pause flag.

    Display only. The scheduler includes the end minute (a 06:30 push under
    that pause is held to 06:31), and everything that predicts delivery
    (``in_pause``, holds, next-run times) keeps that inclusive rule."""
    if pause is None:
        return []
    end_plus = pause.end_min % DAY_MIN + 1
    out: list[tuple[int, int]] = []
    for s, e in _pause_parts(pause, day):
        if day not in pause.all_day and e == end_plus:
            e -= 1  # drop the inclusive end minute
        if e > s:
            out.append((s, e))
    return out


def next_pause(pause: PauseInput | None, now_abs: int) -> tuple[int, int, bool] | None:
    """The display's next quiet hours as ``(start, end, inside)`` in week minutes:
    ``inside`` when ``now_abs`` is already in them (``start`` is then now or earlier,
    ``end`` where they stop). Uses :func:`_pause_display_parts`, the spans the day bar
    draws (a 23:00-06:30 pause ends at 06:30), and joins spans that touch (a 23:00-06:30 pause is one stretch
    across midnight). ``None`` when there are no quiet hours in the coming week."""
    if pause is None:
        return None
    spans: list[tuple[int, int]] = []
    first_day = now_abs // DAY_MIN - 1  # yesterday's tail can still be running
    for day in range(first_day, first_day + 9):
        for ps, pe in _pause_display_parts(pause, day % 7):
            spans.append((day * DAY_MIN + ps, day * DAY_MIN + pe))
    spans.sort()
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    for a, b in merged:
        if a <= now_abs < b:
            return a, b, True
        if a > now_abs:
            return a, b, False
    return None


def in_pause(pause: PauseInput | None, week_minute: int) -> bool:
    """Whether week minute ``week_minute`` is in quiet hours, by
    ``quiet_hours.is_in_window`` itself."""
    if pause is None:
        return False
    moment = _REF_MONDAY + timedelta(minutes=week_minute % WEEK_MIN)
    return is_in_window(_quiet_window(pause), moment, None)


def _pause_run_parts(pause: PauseInput, day: int, end: int) -> list[tuple[int, int]]:
    """Quiet spans on the calendar days touched by a run, relative to its start day."""
    return [
        (offset * DAY_MIN + s, offset * DAY_MIN + e)
        for offset in range(max(1, (end + DAY_MIN - 1) // DAY_MIN))
        for s, e in _pause_display_parts(pause, (day + offset) % 7)
    ]


def window_overlaps_pause(pause: PauseInput | None, lineup: LineupInput) -> bool:
    """Whether any of the lineup's runs (or its push) really falls in pause
    hours: an overlap of at least a full minute against the display spans
    (:func:`_pause_display_parts`), so merely starting on the minute pause
    hours end is not flagged."""
    if pause is None:
        return False
    for b in _blocks_for(lineup):
        base = (b.s // DAY_MIN) * DAY_MIN
        parts = [
            (base + ps, base + pe)
            for ps, pe in _pause_run_parts(pause, base // DAY_MIN, b.e - base)
        ]
        if b.push:
            if any(ps <= b.s < pe for ps, pe in parts):
                return True
        elif any(b.s < pe and b.e > ps for ps, pe in parts):
            return True
    return False


def _short_range(start: int, end: int) -> str:
    """``6–8 AM`` / ``11 AM–1 PM`` / ``06:00–08:00``: the clock range, with
    the first AM/PM left off when both ends share it."""
    a, b = clock(start), clock(end, end=True)
    if a[-2:] in ("AM", "PM") and a[-2:] == b[-2:]:
        a = a[:-2].rstrip("  ")
    return f"{a}–{b}"


def pause_note(pause: PauseInput | None, lineup: LineupInput, where: str) -> str | None:
    """One line saying what quiet hours do to this lineup, or ``None`` when
    they leave it alone. ``where`` names them (``Office Frame TV's quiet
    hours``). Judged per run day with the pause's weekday and all-day masks;
    a day that loses only part of the window wins over one that loses all of it."""
    if pause is None or not window_overlaps_pause(pause, lineup):
        return None
    spans = day_spans(lineup)
    if not spans:
        return None
    if lineup.kind == "interval":
        # The window's last minute counts (18:00 runs), but it reads as 18:00, not 18:01.
        spans = [(s, e - 1 if e < DAY_MIN else e) for s, e in spans]
        spans = [(s, e) for s, e in spans if e > s] or day_spans(lineup)
    if lineup.kind == "daily":
        s = spans[0][0]
        return f"Skipped: {clock(s)} is in {where}."
    first, last = spans[0][0], spans[-1][1]
    partial: str | None = None
    whole = False
    for day in sorted(set(lineup.days)):
        parts = _pause_run_parts(pause, day, last)
        hits = [
            (max(ps, ws), min(pe, we))
            for ws, we in spans
            for ps, pe in parts
            if ws < pe and ps < we
        ]
        if not hits:
            continue
        covered = sum(b - a for a, b in hits)
        if covered >= sum(we - ws for ws, we in spans):
            whole = True
            continue
        a, b = min(hits)
        if a <= first:
            partial = f"Starts at {clock(b)}: {_short_range(a, b)} is in {where}."
        elif b >= last:
            partial = f"Stops at {clock(a)}: {_short_range(a, b)} is in {where}."
        else:
            partial = f"Pauses {_short_range(a, b)} for {where}."
        break
    if partial:
        return partial
    return f"Sends nothing: all of it is in {where}." if whole else None


# ---------------------------------------------------------------------------
# Clash detection (inline edits)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Clash:
    other: LineupInput
    day: int

    def message_for_window(self) -> str:
        return f"Overlaps {self.other.name} on {DAY_ABBR[self.day]} ({window_label(self.other)})."

    def message_for_day(self) -> str:
        return f"{DAY_ABBR[self.day]} clashes with {self.other.name} ({window_label(self.other)})."


def window_label(lineup: LineupInput) -> str:
    win = window_minutes(lineup)
    if win is None:
        return "by hand"
    s, e = win
    if lineup.kind == "daily":
        return f"at {clock(s)}"
    if (s, e) == (0, DAY_MIN):
        return "All day"
    if e > DAY_MIN:
        # A cycle's hours after midnight belong to the day it started on; an
        # interval's belong to each of its own days.
        return clock_range(s, e) + (" next day" if lineup.kind == "cycle" else " overnight")
    return clock_range(s, e)


def _overlap(a: _Block, b: _Block) -> bool:
    ae = a.e if a.e > a.s else a.s + 1
    be = b.e if b.e > b.s else b.s + 1
    return any(a.s < be + off and ae > b.s + off for off in (-WEEK_MIN, 0, WEEK_MIN))


def find_clashes(candidate: LineupInput, others: Sequence[LineupInput]) -> list[Clash]:
    """Every (other lineup, day) where an equally ranked enabled lineup meets
    ``candidate``'s runs. Each weekday is judged on its own, as the
    scheduler does (see :func:`day_spans`)."""
    out: list[Clash] = []
    seen: set[tuple[str, int]] = set()
    mine = _blocks_for(candidate)
    for other in others:
        if other.id == candidate.id or not other.enabled or other.priority != candidate.priority:
            continue
        for b in _blocks_for(other):
            for a in mine:
                key = (other.id, (a.s // DAY_MIN) % 7)
                if key not in seen and _overlap(a, b):
                    seen.add(key)
                    out.append(Clash(other, key[1]))
    return out


def find_clash(candidate: LineupInput, others: Sequence[LineupInput]) -> Clash | None:
    """The first of :func:`find_clashes`, or ``None``."""
    found = find_clashes(candidate, others)
    return found[0] if found else None


def clash_keys(
    lineups: Sequence[LineupInput], shares: Callable[[str, str], bool] | None = None
) -> set[tuple[str, str, int]]:
    """Every clashing pair in a whole snapshot as ``(id, id, weekday)`` with
    the ids sorted. ``shares(a, b)`` says whether two lineups play on a
    common display (default: all do). Comparing the sets for the snapshot
    before and after a batch of edits finds exactly the clashes the batch
    introduces, however many lineups moved."""
    # Different priorities explicitly resolve a simultaneous send.
    priorities = {lu.id: lu.priority for lu in lineups}
    blocks = {lu.id: _blocks_for(lu) for lu in lineups if lu.enabled and lu.kind != "manual"}
    ids = sorted(blocks)
    out: set[tuple[str, str, int]] = set()
    for i, a_id in enumerate(ids):
        for b_id in ids[i + 1 :]:
            if priorities[a_id] != priorities[b_id]:
                continue
            if shares is not None and not shares(a_id, b_id):
                continue
            for a in blocks[a_id]:
                for b in blocks[b_id]:
                    if _overlap(a, b):
                        out.add((a_id, b_id, (a.s // DAY_MIN) % 7))
    return out


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


@dataclass
class _Clock:
    now: datetime
    tz: tzinfo
    origin: datetime  # Monday 00:00 local of the current week
    now_abs: int
    epoch: float

    def epoch_of(self, week_minute: int) -> float:
        """The instant of a week-minute wall time. A wall time the clocks
        pass twice (DST rollback) resolves to its first pass, except a
        future one whose first pass is already behind us: that takes the
        second, so a coming run is never placed in the past."""
        naive = self.origin.replace(tzinfo=None) + timedelta(minutes=week_minute)
        first = naive.replace(tzinfo=self.tz, fold=0).timestamp()
        if week_minute > self.now_abs and first < self.epoch:
            second = naive.replace(tzinfo=self.tz, fold=1).timestamp()
            if second > first:
                return second
        return first

    def week_minute(self, epoch: float) -> int:
        local = datetime.fromtimestamp(epoch, tz=self.tz).replace(tzinfo=None)
        delta = local - self.origin.replace(tzinfo=None)
        return math.floor(delta.total_seconds() / 60)

    def time_of(self, epoch: float) -> str:
        """``18:24`` (or ``6:24 PM``, see :func:`clock`)."""
        local = datetime.fromtimestamp(epoch, tz=self.tz)
        return clock(local.hour * 60 + local.minute)

    def clock(self, epoch: float) -> str:
        """``18:24`` today, ``Thu 06:30`` another day."""
        local = datetime.fromtimestamp(epoch, tz=self.tz)
        if local.date() == self.now.date():
            return self.time_of(epoch)
        return f"{DAY_ABBR[local.weekday()]} {self.time_of(epoch)}"


def _make_clock(now: datetime) -> _Clock:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    tz = now.tzinfo
    assert tz is not None
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    origin = midnight - timedelta(days=now.weekday())
    now_abs = now.weekday() * DAY_MIN + now.hour * 60 + now.minute
    return _Clock(now, tz, origin, now_abs, now.timestamp())


@dataclass
class _Lands:
    epoch: float | None
    label: str  # "18:30" connected / "~18:38" at a check-in
    held: bool
    text: str
    reason: str


def _lands(d: DisplayInput, clk: _Clock, push_abs: int) -> _Lands:
    """:func:`_lands_at` for a week-minute push time from the model."""
    return _lands_at(d, clk, clk.epoch_of(push_abs))


def _lands_at(d: DisplayInput, clk: _Clock, push_epoch: float) -> _Lands:
    """When a push at ``push_epoch`` reaches the display: held to the end of
    quiet hours (or an active pause), then delivered right away (connected)
    or at the first check-in at or after it (sleeps), via
    :func:`compute_next_update`. Works on the exact instant throughout; only
    the pause-hours test reads its wall clock."""
    hold = d.hold
    if hold is not None and hold.until is not None and hold.until <= push_epoch:
        hold = None  # an active pause that is over by then does not hold it
    if d.pause is not None:
        # The same pause-hours rule as ``DeviceTiming.view``, on the real
        # instant (DST included).
        pause_hold = pause_hold_at(_quiet_window(d.pause), max(push_epoch, clk.epoch), clk.tz)
        if pause_hold is not None and (
            hold is None
            or pause_hold.until is None
            or (hold.until is not None and hold.until < pause_hold.until)
        ):
            hold = pause_hold
    nu = compute_next_update(push_epoch, d.reach, now=clk.epoch, hold=hold)
    held = nu.held_until is not None or nu.held_indefinitely
    if nu.at is None:
        why = hold.reason if hold is not None else "the automation pause"
        return _Lands(None, "", held, f"Held by {why}.", "held")
    approx = nu.mode == MODE_SLEEPS and nu.checkin_at is not None
    label = ("~" if approx else "") + clk.clock(nu.at)
    if nu.held_until is not None and d.pause is not None and nu.held_reason == "quiet hours":
        p = d.pause
        text = f"Held until {clk.clock(nu.held_until)} by Quiet hours ({pause_label(p)})."
    elif nu.held_until is not None:
        text = f"Held until {clk.clock(nu.held_until)} by {nu.held_reason}."
    elif d.reach.mode == MODE_CONNECTED:
        text = (
            "Frame is connected, so it lands right away."
            if d.reach.live
            else "Display stays awake, so it lands on its next poll."
        )
    elif d.reach.mode == MODE_SLEEPS:
        text = "Display sleeps; it lands at the next check-in."
    else:
        text = "Lands when the display next asks for a frame."
    reason = "held" if held else nu.mode
    return _Lands(nu.at, label, held, text, reason)


def _header_notes(
    d: DisplayInput,
    clk: _Clock,
    dashboards: Mapping[str, DashboardInfo],
    on_screen: ScreenView | None,
    queued: QueuedView | None,
    connected: bool,
    in_sync: bool,
) -> tuple[HeaderNoteView | None, QueuedThumbView | None]:
    """``(placeholder, queued thumbnail)`` for the header.

    The header thumb always shows what is on the glass, or says why it cannot
    (``placeholder``). A frame waits when the display is a sleeper with a render
    it has not fetched (``d.pending``) or the schedule's step has not landed
    (``queued``); that is the small thumbnail on the header thumb's corner,
    carrying the Queued tag, whether a lineup or a manual send put it there."""
    waiting = not connected and (d.pending or queued is not None)
    if (
        connected
        and d.published is not None
        and not in_sync
        and (on_screen is None or not on_screen.thumb_url)
    ):
        # A live display handed a frame whose picture is not ready yet.
        return (
            HeaderNoteView(
                "delivering", "Delivering", "", "A frame is being delivered to the display now."
            ),
            None,
        )
    has_image = on_screen is not None or (d.frame is not None and bool(d.frame.thumb_url))
    thumb: QueuedThumbView | None = None
    if waiting:
        when = ""
        if queued is not None and queued.lands:
            when = queued.lands
        else:
            when = _lands_at(d, clk, clk.epoch).label
        sentence = (
            f"A new frame is queued. The frame picks it up at its next check-in {when}."
            if when
            else "A new frame is queued. The frame picks it up when it next checks in."
        )
        if queued is not None:
            scr = _screen(dashboards.get(queued.dashboard_id), queued.dashboard_id, d)
            # A render already waiting is the picture itself; the dashboard's
            # thumbnail only stands in for a step not rendered yet.
            waiting_url = (
                d.pending_thumb_url
                if d.pending and d.published and d.published.dashboard_id == queued.dashboard_id
                else ""
            )
            thumb = QueuedThumbView(
                queued.name,
                waiting_url or scr.thumb_url,
                scr.aspect,
                scr.orientation,
                "Queued",
                sentence,
            )
        else:
            aspect, orient = _aspect(d.width, d.height)
            thumb = QueuedThumbView(
                "A new frame", d.pending_thumb_url, aspect, orient, "Queued", sentence
            )
    if has_image:
        return None, thumb
    if d.frame is not None:
        return (
            HeaderNoteView(
                "unavailable",
                "Image unavailable",
                "",
                "The frame on this display is known, but its image file is gone.",
            ),
            thumb,
        )
    if d.nothing_sent:
        return (
            HeaderNoteView(
                "nothing", "Nothing sent yet", "", "Nothing has been sent to this display yet."
            ),
            thumb,
        )
    return (
        HeaderNoteView("none", "No image yet", "", "No image is known for this display yet."),
        thumb,
    )


def _link_view(d: DisplayInput, clk: _Clock) -> LinkView:
    r = d.reach
    gap = round(r.gap_s / 60) if r.gap_s else None
    nxt = _checkin_at_or_after(r, clk.epoch) if r.mode == MODE_SLEEPS else None
    if d.always_on:
        age = max(0, int((clk.epoch - d.last_seen) // 60)) if d.last_seen is not None else None
        if d.powered and d.heard:
            # Nothing checks in: "just now" read like a sleeping display. Contact
            # that has gone old still says when it was.
            label = "Always on"
        elif age is None:
            label = ""
        elif age == 0:
            label = "Checked in just now"
        else:
            label = f"Checked in {rel_long(age)} ago"
        title = f"Last contact at {clk.clock(d.last_seen)}" if d.last_seen is not None else ""
    elif r.mode == MODE_CONNECTED:
        label = "Online"
        title = (
            "Holds an open connection; changes land right away"
            if r.live
            else "Stays awake and polls; changes land on its next poll"
        )
    elif r.mode == MODE_SLEEPS:
        # The same wake time as the "next at" lines (reach.next_checkin_at is
        # the telemetry prediction, which is the device's own sleep_until when
        # it states one). A cadence is only named when it is a stable one.
        if r.next_checkin_at is not None and r.next_checkin_at > clk.epoch:
            at = clk.clock(r.next_checkin_at)
            same_day = at == clk.time_of(r.next_checkin_at)
            label = f"Wakes at {at}" if same_day else f"Wakes {at}"
            title = f"Sleeping; it wakes {'at' if same_day else 'on'} {at} and changes land then"
        elif gap and r.cadence_stable:
            label = f"Wakes every {gap} min"
            title = "Sleeps between check-ins; changes land when it wakes"
        else:
            label = "Sleeps"
            title = "Sleeps between check-ins; its next wake time is not known yet"
    elif d.heard:
        label = "Checked in"
        title = "Heard from recently; how often it checks in is not known yet"
    else:
        label = "Offline"
        title = "Nothing known about when it checks in"
    return LinkView(
        mode=r.mode,
        connected=r.mode == MODE_CONNECTED,
        live=r.live,
        label=label,
        title=title,
        checkin_minutes=gap,
        next_checkin=clk.clock(nxt) if nxt is not None else None,
    )


def _pause_view(p: PauseInput | None) -> PauseView | None:
    if p is None:
        return None
    label = pause_label(p)
    return PauseView(
        start=hhmm(p.start_min),
        end=end_hhmm(p.end_min),
        label=label,
        title=f"Quiet hours: nothing is pushed {label}",
        start_min=p.start_min,
        end_min=p.end_min,
        days=[i in p.days for i in range(7)],
        all_day=[i in p.all_day for i in range(7)],
    )


def _screen(
    dash: DashboardInfo | None, dashboard_id: str, d: DisplayInput, since: str | None = None
) -> ScreenView:
    w = dash.width if dash and dash.width > 0 else d.width
    h = dash.height if dash and dash.height > 0 else d.height
    thumb_url = dash.thumb_url if dash else ""
    shot = d.shots.get(dashboard_id)
    if shot is not None and shot.width > 0 and shot.height > 0:
        w, h, thumb_url = shot.width, shot.height, shot.thumb_url
    aspect, orient = _aspect(w, h)
    return ScreenView(
        dashboard_id=dashboard_id,
        name=MISSING_NAME if dash and dash.missing else dash.name if dash else dashboard_id,
        thumb_url=thumb_url,
        width=w,
        height=h,
        aspect=aspect,
        orientation=orient,
        since=since,
        missing=bool(dash and dash.missing),
    )


def _day_pieces(model: _Model, day: int) -> list[tuple[_Block, int, int, bool]]:
    """Blocks and holds clipped to weekday ``day``: ``(block, s, e, push)``
    in day minutes."""
    a, z = day * DAY_MIN, (day + 1) * DAY_MIN
    out: list[tuple[_Block, int, int, bool]] = []
    for x in [*model.blocks, *model.holds]:
        for off in (0, WEEK_MIN, -WEEK_MIN):
            s = x.s + off
            e = max(x.e + off, s)
            if x.push and a <= s < z:
                out.append((x, s - a, s - a, True))
            elif not x.push and e > a and s < z and e > s:
                out.append((x, max(s, a) - a, min(e, z) - a, False))
    out.sort(key=lambda p: (p[1], p[0].hold))
    return out


MISSING_NAME = "Missing dashboard"
MISSING_TITLE = "This dashboard was deleted; remove it from the lineup"


def _name(dashboards: Mapping[str, DashboardInfo], dashboard_id: str) -> str:
    dash = dashboards.get(dashboard_id)
    if dash and dash.missing:
        return MISSING_NAME
    return dash.name if dash else dashboard_id


def _next_name(dashboards: Mapping[str, DashboardInfo], dashboard_id: str) -> str:
    """A step's name in 'next' copy. The scheduler still tries a deleted
    dashboard when its turn comes, fails to push it and leaves the previous
    frame up, so say that rather than name it like a real dashboard."""
    dash = dashboards.get(dashboard_id)
    if dash and dash.missing:
        return f"{MISSING_NAME} (can't be shown)"
    return _name(dashboards, dashboard_id)


# An update landing this much after its tick says so on the tick.
_LATE_LANDING_SEC = 30 * 60


def _day_bar(
    d: DisplayInput,
    model: _Model,
    day: int,
    clk: _Clock,
    dashboards: Mapping[str, DashboardInfo],
    roles: Mapping[tuple[str, int], str],
    next_tick: int | None,
    screens: Mapping[str, ScreenView],
    next_epoch: float | None = None,
    *,
    live_id: str | None = None,
    standing: Mapping[str, _Standing] | None = None,
) -> DayBarView:
    today = clk.now_abs // DAY_MIN
    is_today = day == today
    segs: list[SegmentView] = []
    for x, s, e, push in _day_pieces(model, day):
        lineup = x.lineup
        # ``driving``: the block the scheduler advances next (its next tick);
        # ``on_glass``: the live lineup's block or hold, drawn in the accent.
        driving = is_today and (x is model.live_block or x is model.live_hold)
        on_glass = is_today and lineup.id == live_id and _within(x, clk.now_abs)
        state = ""
        if is_today and not x.hold and _within(x, clk.now_abs):
            st_ = (standing or {}).get(lineup.id)
            if st_ is not None:
                state = st_.status
        elif on_glass:
            state = "live"
        carried: ScreenView | None = None
        from_prev_day = False
        from_day_label: str | None = None
        if x.hold:
            last = lineup.steps[x.last].dashboard_id if lineup.steps else ""
            carried = screens.get(last)
            if x.after is not None:
                # Find this clipped piece's occurrence, including Sunday-to-
                # Monday and holds spanning several days without a new run.
                offset = (day * DAY_MIN + s - x.s) // WEEK_MIN * WEEK_MIN
                source_day = (x.after.s + offset) // DAY_MIN
                from_prev_day = source_day < day
                if from_prev_day:
                    from_day_label = DAY_ABBR[source_day % 7]
            nxt = x.next.lineup.name if x.next else ""
            title = f"{lineup.name}: keeps {_name(dashboards, last)} on the panel until {nxt}"
            kind: SegmentKind = "hold"
        elif push:
            title = f"{lineup.name} at {clock(s)}"
            if x.beaten is not None:
                title += f". Skipped: {x.beaten.name} has the display then"
            kind = "push"
        else:
            title = f"{lineup.name} {window_label(lineup)}"
            for lo, hi, who in x.away:
                a, z = lo % WEEK_MIN - day * DAY_MIN, hi - lo
                if -z < a < DAY_MIN:
                    owners = " and ".join(lu.name for lu in who)
                    verb = "has" if len(who) == 1 else "have"
                    title += f". {owners} {verb} the display {clock_range(max(a, 0), a + z)}"
            kind = "window"
        ticks: list[TickView] = []
        points: list[PointView] = []
        if not x.hold:
            base = day * DAY_MIN
            for off in (0, WEEK_MIN, -WEEK_MIN):
                for p in x.pts:
                    m = p.t + off - base
                    if not (s <= m <= e) or (m == e and not push):
                        continue
                    abs_t = p.t + off
                    role = roles.get((lineup.id, abs_t), "") if is_today else ""
                    points.append(
                        PointView(
                            minute=m,
                            step_index=p.i,
                            dashboard_id=lineup.steps[p.i].dashboard_id,
                            role=role,  # type: ignore[arg-type]
                        )
                    )
                    if not push and s < m < e:
                        is_next = driving and next_tick is not None and abs_t == next_tick
                        in_sec = (
                            max(0, int((next_epoch or clk.epoch_of(abs_t % WEEK_MIN)) - clk.epoch))
                            if is_next
                            else None
                        )
                        in_min = in_sec // 60 if in_sec is not None else None
                        lands = ""
                        if is_next and next_epoch is not None:
                            due = clk.epoch_of(abs_t % WEEK_MIN)
                            if next_epoch - due >= _LATE_LANDING_SEC:
                                lands = clk.clock(next_epoch)
                        ticks.append(
                            TickView(
                                minute=m,
                                pct=round((m - s) / (e - s) * 100, 4),
                                next=is_next,
                                label=clock(m),
                                in_min=in_min,
                                in_sec=in_sec,
                                in_label=update_in_label(in_min) if in_min is not None else "",
                                lands=lands,
                            )
                        )
        if (
            next_epoch is not None
            and next_tick is not None
            and driving
            and not push
            and not any(t.next for t in ticks)
        ):
            # A held advance lands off the window's grid (the wake after quiet
            # hours), so it gets a tick of its own.
            m = next_tick % WEEK_MIN - day * DAY_MIN
            if s < m < e:
                in_sec = max(0, int(next_epoch - clk.epoch))
                ticks.append(
                    TickView(
                        minute=m,
                        pct=round((m - s) / (e - s) * 100, 4),
                        next=True,
                        label=clock(m),
                        in_min=in_sec // 60,
                        in_sec=in_sec,
                        in_label=update_in_label(in_sec // 60),
                    )
                )
                ticks.sort(key=lambda t: t.minute)
        steps: list[SegmentStepView] = []
        for point in points[:60]:
            screen = screens[point.dashboard_id]
            steps.append(
                SegmentStepView(
                    index=point.step_index,
                    dashboard_id=point.dashboard_id,
                    name=screen.name,
                    thumb_url=screen.thumb_url,
                    aspect=screen.aspect,
                    at_min=point.minute,
                    at_label=clock(point.minute),
                    current=point.role in ("now", "waiting"),
                    next=point.role == "next",
                )
            )
        segs.append(
            SegmentView(
                lineup_id=lineup.id,
                lineup_name=lineup.name,
                kind=kind,
                start_min=s,
                end_min=e,
                left_pct=_pct(s),
                width_pct=0.4 if push else _pct(e - s),
                live=on_glass,
                planned=not is_today and not x.hold,
                title=title,
                label="" if x.hold else lineup.name,
                ticks=ticks,
                points=points,
                carried=carried,
                from_lineup_id=lineup.id if x.hold else None,
                from_prev_day=from_prev_day,
                from_day_label=from_day_label,
                predicted=x.hold and day * DAY_MIN + s > clk.now_abs,
                is_current=on_glass,
                steps=steps,
                steps_total=len(points),
                state=state,
            )
        )
        sg = segs[-1]
        st_ = (standing or {}).get(lineup.id) if state else None
        if st_ is not None and st_.status != "live":
            sg.title += f". {st_.label}" + (f", {st_.reason}" if st_.reason else "")
    lanes = assign_lanes(segs, live_id if is_today else None)
    pause_segs: list[PauseSegmentView] = []
    if d.pause is not None:
        pz = d.pause
        ptitle = f"Quiet hours {pause_label(pz)}: nothing is pushed"
        for s, e in _pause_display_parts(pz, day):
            over: list[dict[str, float]] = []
            for sg in segs:
                if sg.kind != "window":
                    continue
                lo, hi = max(s, sg.start_min), min(e, sg.end_min)
                if hi > lo:
                    over.append({"left_pct": _pct(lo), "width_pct": _pct(hi - lo)})
            pause_segs.append(PauseSegmentView(s, e, _pct(s), _pct(e - s), ptitle, over))
    now_min = clk.now_abs % DAY_MIN if is_today else None
    names = [f"{sg.lineup_name} {clock(sg.start_min)}" for sg in segs if sg.kind != "hold"]
    present = {sg.lineup_id for sg in segs}
    absent = [
        f"{lu.name}, runs {' + '.join(DAY_ABBR[x] for x in sorted(lu.days))}"
        for lu in d.lineups
        if lu.enabled and lu.kind != "manual" and lu.id not in present
    ]
    return DayBarView(
        weekday=day,
        label=DAY_ABBR[day],
        relative=day_relative(day, today),
        is_today=is_today,
        now_min=now_min,
        now_pct=_pct(now_min) if now_min is not None else None,
        segments=segs,
        pause=pause_segs,
        aria_label=f"{DAY_ABBR[day]}: " + (", ".join(names) or "no lineups"),
        absent=absent,
        now_label=clock(now_min) if now_min is not None else None,
        starts=start_labels(segs),
        lanes=lanes,
    )


_BADGE: dict[str, tuple[str, str]] = {
    "cycle": ("Rotation", "Rotation"),
    "interval": ("Interval", "Interval"),
    "daily": ("Daily", "Daily push"),
    "manual": ("By hand", "By hand"),
}


def _step_meta(lineup: LineupInput) -> tuple[int | None, str, int, str]:
    if lineup.kind == "interval":
        step = max(1, lineup.interval_minutes or 1)
        return step, dur_short(step), step, dur_short(step)
    if lineup.kind != "cycle":
        return None, "", 0, ""
    dw = _dwells(lineup)
    cycle = sum(dw)
    if not dw:
        return None, "", 0, ""
    if len(set(dw)) == 1:
        return dw[0], dur_short(dw[0]), cycle, dur_short(cycle)
    return None, f"{dur_short(min(dw))}–{dur_short(max(dw))}", cycle, dur_short(cycle)


def build_display(
    d: DisplayInput,
    clk: _Clock,
    dashboards: Mapping[str, DashboardInfo],
    selected_day: int,
    fold_default: bool,
) -> DisplayView:
    now_abs = clk.now_abs
    model = _build_model(d.lineups, clk)
    lb = model.live_block
    lineup_names = {lu.id: lu.name for lu in d.lineups}

    # -- what the schedule says is up, and what the glass holds ------------
    sched = _scheduled_now(model, now_abs)
    runtime = lb.lineup.runtime if lb is not None else None
    next_adv: int | None = None
    if lb is not None:
        _, _, next_adv = _live_step(lb, now_abs)
    if sched is not None and runtime is not None and lb is not None and lb.lineup.steps:
        idx = runtime.step_index % len(lb.lineup.steps)
        since = clk.week_minute(runtime.since) if runtime.since is not None else sched.at
        sched = _Scheduled(sched.lineup, idx, since, hold=False)
        if runtime.next_at is not None:
            next_adv = clk.week_minute(runtime.next_at)

    # The advance as the scheduler will really send it. Its projection replays
    # the engine's own gates (minimum hold, quiet hours and pauses, the
    # condition / priority picker), so when there is one the next advance, its
    # dashboard and the countdown come from it rather than from the raw dwell
    # boundary, which the engine can skip or move. The same event tells when
    # the frame reaches a display that sleeps between check-ins. Without a
    # projection, a boundary inside quiet hours (or a pause) is moved to the end
    # of the hold.
    adv_lands: _Lands | None = None
    adv_dash: str | None = None
    if next_adv is not None and lb is not None:
        adv_epoch = (
            runtime.next_at
            if runtime is not None and runtime.next_at is not None
            else clk.epoch_of(next_adv)
        )
        held_adv = _lands_at(d, clk, adv_epoch)
        if d.upcoming is None:
            if held_adv.held and held_adv.epoch is not None:
                adv_lands = held_adv
                next_adv = clk.week_minute(held_adv.epoch)
        else:
            fires = next(
                (ev for ev in d.upcoming if ev.at > clk.epoch and ev.lineup_id == lb.lineup.id),
                None,
            )
            if fires is not None:
                adv_dash = fires.dashboard_id
                adv_lands = _lands_at(d, clk, fires.at)
                next_adv = clk.week_minute(fires.at)
            elif held_adv.held:
                next_adv = None

    # A daily push that fired after the live window's latest step owns the
    # panel (a noon override inside an hourly rotation); windows alone miss
    # it because a push has no duration.
    lp = _last_push(model, now_abs)
    if lp is not None and sched is not None and not sched.hold:
        t, pb = lp
        if t > sched.at or (t == sched.at and _tie_key(pb.lineup) > _tie_key(sched.lineup)):
            sched = _Scheduled(pb.lineup, 0, t, hold=True)

    sched_dash = sched.lineup.steps[sched.index].dashboard_id if sched else None
    connected = d.reach.mode == MODE_CONNECTED
    pub = d.published
    on_id: str | None = d.on_screen.dashboard_id if d.on_screen else None
    on_since: str | None = None
    if d.on_screen is not None and d.on_screen.since is not None:
        on_since = clk.clock(d.on_screen.since)
    if on_id is None and connected:
        # A connected display shows what was sent (or, failing that, what the
        # schedule says) right away.
        if pub is not None:
            on_id = pub.dashboard_id
            on_since = clk.clock(pub.at) if pub.at is not None else None
        elif sched_dash is not None and sched is not None and not d.published_known:
            on_id = sched_dash
            on_since = clock(sched.at)
    on_known = on_id is not None

    # Queued = published but not on the glass yet. With the publish state
    # known that is the whole truth; without it, the scheduled step stands in.
    queued: QueuedView | None = None
    queued_push: float | None = None
    queued_lineup: str | None = None
    if pub is not None or d.published_known:
        in_sync = on_id is not None and (pub is None or on_id == pub.dashboard_id)
        if pub is not None and not in_sync and not connected:
            queued_push = pub.at if pub.at is not None else clk.epoch
            if sched is not None and sched_dash == pub.dashboard_id:
                queued_lineup = sched.lineup.id
            lands = _lands_at(d, clk, max(queued_push, clk.epoch))
            queued = QueuedView(
                dashboard_id=pub.dashboard_id,
                name=_name(dashboards, pub.dashboard_id),
                sent_at=clk.time_of(queued_push),
                lands=lands.label,
                lands_epoch=lands.epoch,
            )
    else:
        # Unknown glass is never "in sync": a sleeping display that has not
        # fetched the scheduled frame is waiting for it.
        in_sync = sched_dash is None or (on_id is not None and on_id == sched_dash)
        if (
            not in_sync
            and not connected
            and sched is not None
            and sched_dash is not None
            and d.upcoming != ()
        ):
            queued_push = clk.epoch_of(sched.at)
            queued_lineup = sched.lineup.id
            lands = _lands_at(d, clk, max(queued_push, clk.epoch))
            queued = QueuedView(
                dashboard_id=sched_dash,
                name=_name(dashboards, sched_dash),
                sent_at=clock(sched.at),
                lands=lands.label,
                lands_epoch=lands.epoch,
            )

    # -- next update ---------------------------------------------------------
    # The scheduler's projection when there is one (it knows cooldowns,
    # overrides and which of several due records wins), else the model. Items
    # keep the exact epoch; week minutes are only for drawing the bar.
    Item = tuple[float, str | None, str | None]  # (epoch, dashboard, lineup)
    upcoming: Item | None = None
    following: Item | None = None  # strictly after now
    if d.upcoming is not None:
        for ev in d.upcoming:
            item = (ev.at, ev.dashboard_id, ev.lineup_id)
            if upcoming is None and (
                ev.at > clk.epoch
                or (ev.dashboard_id is not None and ev.dashboard_id != on_id)
                # A due repaint is still the next update attempt for an
                # always-on display, even when its picture does not change.
                or (ev.cause == "dashboard_refresh" and d.always_on)
            ):
                upcoming = item
            if following is None and ev.at > clk.epoch:
                following = item
    if d.upcoming is None:
        # No projection to ask (unavailable, or tests and the sample): the
        # schedule model stands in. A projection that ran and came back empty
        # is an answer, not a gap: the scheduler sees nothing it will deliver
        # in its horizon (a daily fire inside quiet hours is skipped, not
        # retried), so the header says so instead of promising a model time.
        nf = _next_fire(model, now_abs)
        if nf is not None:
            t, b, p = nf
            item = (clk.epoch_of(t), b.lineup.steps[p.i].dashboard_id, b.lineup.id)
            upcoming = upcoming or item
            following = following or item

    def label_of(item: Item) -> str:
        if item[1] is not None:
            return _next_name(dashboards, item[1])
        return lineup_names.get(item[2] or "", "") or "An update"

    next_update: NextUpdateView | None = None
    if queued is not None and queued_push is not None:
        lands = _lands_at(d, clk, max(queued_push, clk.epoch))
        gap = d.reach.gap_s
        if lands.epoch is not None and gap:
            from_epoch = lands.epoch - gap
            from_label = f"{clk.clock(from_epoch)} check-in"
        else:
            from_epoch = queued_push
            from_label = queued.sent_at
        then = None
        if following is not None:
            t_lands = _lands_at(d, clk, following[0])
            then = (
                f"Then {label_of(following)} at {clk.time_of(following[0])}, lands {t_lands.label}"
            )
        next_update = _next_update_view(
            clk,
            dashboard_id=queued.dashboard_id,
            name=queued.name,
            lineup_id=queued_lineup,
            push_epoch=queued_push,
            lands=lands,
            text=(
                f"Display sleeps between check-ins. {queued.name} went out "
                f"at {queued.sent_at} and lands at the next check-in."
            ),
            from_epoch=from_epoch,
            from_label=from_label,
            then=then,
        )
    elif upcoming is not None:
        lands = _lands_at(d, clk, upcoming[0])
        if sched is not None:
            from_epoch, from_label = clk.epoch_of(sched.at), clock(sched.at)
        elif d.on_screen is not None and d.on_screen.since is not None:
            from_epoch, from_label = d.on_screen.since, clk.clock(d.on_screen.since)
        else:
            from_epoch, from_label = clk.epoch, clock(now_abs)
        next_update = _next_update_view(
            clk,
            dashboard_id=upcoming[1] or "",
            name=label_of(upcoming),
            lineup_id=upcoming[2],
            push_epoch=upcoming[0],
            lands=lands,
            text=lands.text,
            from_epoch=from_epoch,
            from_label=from_label,
            then=None,
        )

    on_screen = _screen(dashboards.get(on_id), on_id, d, on_since) if on_id is not None else None
    if on_screen is not None and d.glass_thumb_url:
        on_screen.thumb_url = d.glass_thumb_url
    scheduled_view: ScheduledView | None = None
    if sched is not None and sched_dash is not None:
        scheduled_view = ScheduledView(
            lineup_id=sched.lineup.id,
            lineup_name=sched.lineup.name,
            step_index=sched.index,
            steps_total=len(sched.lineup.steps),
            dashboard_id=sched_dash,
            name=_name(dashboards, sched_dash),
            since=clock(sched.at),
            holding=sched.hold,
        )

    # Header copy -------------------------------------------------------------
    if sched is not None and sched_dash is not None:
        n = len(sched.lineup.steps)
        if in_sync:
            tail = f", on screen since {on_since}" if on_since else ""
        elif on_id is None:
            tail = f". Scheduled since {clock(sched.at)}; not known yet what the display shows"
        else:
            tail = (
                f". Scheduled since {clock(sched.at)}; {_name(dashboards, on_id)} "
                f"on screen since {on_since or '?'}"
            )
        show_title = f"{sched.lineup.name}, step {sched.index + 1} of {n}{tail}"
    else:
        show_title = f"On screen since {on_since}" if on_since else "Nothing known on screen"
    frame_view: FrameView | None = None
    show_note = ""
    nothing_sent = False
    if on_screen is None:
        if d.frame is not None:
            frame_since = clk.clock(d.frame.at) if d.frame.at is not None else None
            title = d.frame.label[:1].upper() + d.frame.label[1:]
            frame_view = FrameView(
                label=d.frame.label,
                thumb_url=d.frame.thumb_url,
                since=frame_since,
                title=f"{title}, on screen since {frame_since}" if frame_since else title,
            )
            show_title = frame_view.title
        elif d.nothing_sent:
            nothing_sent = True
            show_title = "Nothing has been sent to this display yet"
        elif connected:
            pass
        elif d.heard:
            show_note = (
                f", checked in {clk.clock(d.last_seen)}"
                if d.last_seen is not None
                else ", checked in recently"
            )
        else:
            show_note = ", waiting for check-in"
    placeholder, queued_thumb = _header_notes(
        d, clk, dashboards, on_screen, queued, connected, in_sync
    )
    next_title = (
        next_update.text + (f" {next_update.then_text}." if next_update.then_text else "")
        if next_update
        else ""
    )
    if next_update is None:
        next_line = NextLineView("No update scheduled", "", "", next_title)
    elif queued is not None:
        next_line = NextLineView(
            f"{queued.name} next, lands",
            queued.lands,
            "when it wakes",
            next_title,
            [NextLinePart(queued.name, queued.dashboard_id), NextLinePart(" next, lands")],
        )
    elif not in_sync and sched_dash is not None and pub is None and not d.published_known:
        next_line = NextLineView(
            f"{_next_name(dashboards, sched_dash)} next, lands",
            next_update.at_label,
            "",
            next_title,
            [
                NextLinePart(_next_name(dashboards, sched_dash), sched_dash),
                NextLinePart(" next, lands"),
            ],
        )
    else:
        next_line = NextLineView(
            f"{next_update.name} next at",
            next_update.at_label,
            "",
            next_title,
            [
                NextLinePart(next_update.name, next_update.dashboard_id or None),
                NextLinePart(" next at"),
            ],
        )
    shown = dashboards.get(on_id or "")
    if d.always_on and shown is not None and shown.refresh_minutes > 0:
        cadence = f"{shown.name} refreshes every {rel_long(shown.refresh_minutes)}"
        parts = [
            NextLinePart(shown.name, shown.id),
            NextLinePart(f" refreshes every {rel_long(shown.refresh_minutes)}"),
        ]
        advance = next((ev for ev in d.upcoming or () if ev.at > clk.epoch and ev.lineup_id), None)
        if advance is not None:
            target = (
                _next_name(dashboards, advance.dashboard_id)
                if advance.dashboard_id
                else "Next dashboard"
            )
            next_line = NextLineView(
                f"{cadence} · {target} at",
                clk.clock(advance.at),
                "",
                next_title,
                [
                    *parts,
                    NextLinePart(" · "),
                    NextLinePart(target, advance.dashboard_id),
                    NextLinePart(" at"),
                ],
            )
        else:
            next_line = NextLineView(cadence, "", "", next_title, parts)
    for part in next_line.before_parts:
        dashboard = dashboards.get(part.dashboard_id or "")
        if dashboard is not None and dashboard.missing:
            part.dashboard_id = None

    if connected:
        push_lands = "lands now"
    else:
        lands_now = _lands_at(d, clk, clk.epoch)
        push_lands = f"lands {lands_now.label}" if lands_now.label else "lands later"

    # -- which row is live, queued or waiting ----------------------------------
    live_id = _live_lineup_id(d, model, sched, on_id, now_abs)
    standing = _standings(
        d,
        model,
        clk,
        sched=sched,
        live_id=live_id,
        queued=queued,
        next_adv=next_adv if lb is not None else None,
    )

    # -- step roles on the live block (for the lanes) --------------------------
    roles: dict[tuple[str, int], str] = {}
    if lb is not None and sched is not None and sched.lineup is lb.lineup:
        roles[(lb.lineup.id, sched.at if sched.at >= 0 else sched.at + WEEK_MIN)] = (
            "waiting" if queued and queued.dashboard_id == sched_dash else "now"
        )
        if next_adv is not None:
            roles[(lb.lineup.id, next_adv % WEEK_MIN)] = "next"

    # -- lineups ---------------------------------------------------------------
    views: list[LineupView] = []
    for lineup in d.lineups:
        views.append(
            _lineup_view(
                d,
                lineup,
                model,
                clk,
                dashboards,
                sched=sched,
                next_adv=next_adv,
                next_dash=adv_dash,
                on_id=on_id,
                queued=queued,
                fold_default=fold_default,
                live_id=live_id,
                standing=standing.get(lineup.id),
            )
        )
    views.sort(key=_lineup_sort_key)

    refreshes = (
        _always_on_refreshes_today(d, model, clk, dashboards)
        if d.always_on
        else sum(v.refreshes_today for v in views)
    )
    w, h = d.width, d.height
    _, orient = _aspect(w, h)
    next_tick = next_adv % WEEK_MIN if next_adv is not None else None
    dashboard_ids = {step.dashboard_id for lineup in d.lineups for step in lineup.steps}
    screens = {pid: _screen(dashboards.get(pid), pid, d) for pid in dashboard_ids}
    next_epoch = adv_lands.epoch if adv_lands is not None else None
    # The flag counts down to the display's next update, whichever lineup sends
    # it: another one can come in before the live lineup's own next step.
    if lb is not None and not d.always_on:
        first_at: float | None = None
        if d.upcoming is not None:
            first_at = next(
                (ev.at for ev in d.upcoming if ev.at > clk.epoch and ev.lineup_id), None
            )
        elif (soonest := _next_fire(model, now_abs)) is not None:
            first_at = clk.epoch_of(soonest[0])
        if first_at is not None:
            first_lands = _lands_at(d, clk, first_at)
            if d.upcoming is None and first_lands.held and first_lands.epoch is not None:
                first_at = first_lands.epoch  # nothing goes out before the hold ends
            first_min = clk.week_minute(first_at)
            if first_lands.epoch is not None and (next_adv is None or first_min < next_adv):
                next_epoch = first_lands.epoch
                next_tick = first_min % WEEK_MIN
    if d.always_on:
        # The header has already resolved refreshes versus lineup advances.
        # Use that same instant for both the bar marker and its countdown.
        next_epoch = next_update.at_epoch if next_update is not None else None
        next_tick = clk.week_minute(next_epoch) if next_epoch is not None else None
    week = [
        _day_bar(
            d,
            model,
            i,
            clk,
            dashboards,
            roles,
            next_tick,
            screens,
            next_epoch,
            live_id=live_id,
            standing=standing,
        )
        for i in range(7)
    ]
    return DisplayView(
        gamut=d.gamut,
        grey_levels=d.grey_levels,
        dither=d.dither,
        id=d.id,
        name=d.name,
        settings_url=d.settings_url,
        icon=d.icon or ("portrait" if orient == "p" else "landscape"),
        orientation=orient,
        width=w,
        height=h,
        size_label=f"{w}×{h}" if w and h else "",
        spec=d.spec or (f"{w}×{h}" if w and h else ""),
        link=_link_view(d, clk),
        pause=_pause_view(d.pause),
        refreshes_today=refreshes,
        refreshes_title=(
            f"{refreshes} scheduled updates today: lineup steps and dashboard refresh attempts, "
            "including refreshes outside lineup windows. Steps and refreshes at the same time "
            "count once. Pictures may stay the same."
            if d.always_on
            else f"{refreshes} refreshes projected today"
        ),
        on_screen=on_screen,
        scheduled=scheduled_view,
        in_sync=in_sync,
        queued=queued,
        next_update=next_update,
        next_line=next_line,
        show_title=show_title,
        push_lands=push_lands,
        selected_day=selected_day,
        day=week[selected_day % 7],
        week=week,
        lineups=views,
        on_screen_known=on_known,
        frame=frame_view,
        nothing_sent=nothing_sent,
        show_note=show_note,
        placeholder=placeholder,
        queued_thumb=queued_thumb,
    )


@dataclass(frozen=True)
class _Standing:
    """A row's status while its window is open (or it holds the panel)."""

    status: LineupStatus
    label: str
    reason: str = ""
    title: str = ""


def _always_on_refreshes_today(
    d: DisplayInput, model: _Model, clk: _Clock, dashboards: Mapping[str, DashboardInfo]
) -> int:
    """Scheduled sends plus page refresh attempts, coalesced on slot boundaries."""
    from app.device_upcoming import _next_refresh_slot_start

    start = clk.now_abs // DAY_MIN * DAY_MIN
    end = start + DAY_MIN
    start_epoch, end_epoch = clk.epoch_of(start), clk.epoch_of(end)
    quiet = _quiet_window(d.pause) if d.pause is not None else None
    fires: dict[float, tuple[tuple[int, int, int, str], str]] = {}
    for block in model.blocks:
        if not block.lineup.ready:
            continue
        for point in block.pts:
            for offset in (-WEEK_MIN, 0):
                minute = point.t + offset
                at = clk.epoch_of(minute)
                hold = pause_hold_at(quiet, at, clk.tz) if quiet is not None else None
                if hold is not None:
                    if block.push or hold.until is None:
                        continue
                    at = hold.until
                    if not _within(block, clk.week_minute(at)):
                        continue
                if at >= end_epoch:
                    continue
                key = (minute, block.lineup.priority, _rank(block.lineup), block.lineup.id)
                if at not in fires or key > fires[at][0]:
                    fires[at] = (key, block.lineup.steps[point.i].dashboard_id)

    def available(at: float) -> bool:
        if quiet is not None and is_in_window(quiet, datetime.fromtimestamp(at, UTC), clk.tz):
            return False
        return not (
            d.hold is not None and at >= clk.epoch and (d.hold.until is None or at < d.hold.until)
        )

    prior = [at for at in fires if at < start_epoch]
    page = fires[max(prior)][1] if prior else (d.on_screen.dashboard_id if d.on_screen else None)
    today = sorted(at for at in fires if at >= start_epoch and available(at))
    timeline = {start_epoch: page, **{at: fires[at][1] for at in today}, end_epoch: None}
    count = len(today)
    points = sorted(timeline)
    for begins, ends in itertools.pairwise(points):
        dashboard = dashboards.get(timeline[begins] or "")
        if dashboard is None or dashboard.refresh_minutes <= 0:
            continue
        # Midnight is itself a refresh slot when a page carries over; a
        # lineup send at a boundary already paints that slot.
        after = begins - 1 if begins == start_epoch and begins not in today else begins
        slot = _next_refresh_slot_start(
            datetime.fromtimestamp(after, UTC), dashboard.refresh_minutes, clk.tz
        )
        while slot.timestamp() < ends:
            count += int(available(slot.timestamp()))
            slot = _next_refresh_slot_start(slot, dashboard.refresh_minutes, clk.tz)
    return count


def _step_reason(
    lineup: LineupInput,
    dashboards: Mapping[str, DashboardInfo],
    i: int,
    winner: int,
) -> tuple[str, Literal["waiting", "skipped", ""]]:
    """Why a running priority lineup's step ``i`` is not the one on screen,
    from the conditions' last evaluation (``cond_ok``): its conditions fail,
    or they pass and the step the lineup shows (``winner``) comes first."""
    if winner < 0 or i == winner:
        return "", ""
    st = lineup.steps[i]
    if st.conditional and st.cond_ok is False:
        if st.cond_fail_window:
            why = "outside " + clock_range(*st.cond_fail_window)
        else:
            why = st.cond_fail or "its conditions do not pass"
        return f"Skipped: {why}", "skipped"
    if i > winner and (not st.conditional or st.cond_ok):
        ahead = _name(dashboards, lineup.steps[winner].dashboard_id)
        return f"Waiting: {ahead} is ahead of it", "waiting"
    return "", ""


def _ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th ... 11th, 12th, 13th, 21st."""
    tail = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{tail}"


def short_name(name: str, display_name: str) -> str:
    """A lineup's name in a reason: "Printing now: Printer A (Test Display)" reads
    "Printing now: Printer A" under the Test Display, which already says where."""
    tail = f" ({display_name})"
    if display_name and name.endswith(tail) and len(name) > len(tail):
        return name[: -len(tail)]
    return name


def _live_lineup_id(
    d: DisplayInput,
    model: _Model,
    sched: _Scheduled | None,
    on_id: str | None,
    now_abs: int,
) -> str | None:
    """The one lineup whose picture is on the glass now, or ``None``.

    The header's own answer first (``OnScreenInput.lineup_id``: the nav record
    or the push log names where the frame came from). Without it, the lineup
    that shows the dashboard on the glass, preferring the scheduler's pick,
    then the one the display was last driven by, then any whose window is
    open. With the glass unknown, the lineup the display was last driven by,
    else the scheduler's pick, stands in."""
    enabled = {lu.id: lu for lu in d.lineups if lu.enabled}
    shown = d.on_screen
    if shown is not None and shown.origin_known:
        return shown.lineup_id if shown.lineup_id in enabled else None
    if on_id is None:
        driven = next((lu.id for lu in enabled.values() if lu.playing), None)
        return driven or (sched.lineup.id if sched is not None else None)

    def shows(lu: LineupInput) -> bool:
        return any(st.dashboard_id == on_id for st in lu.steps)

    if sched is not None and shows(sched.lineup):
        return sched.lineup.id
    playing = [lu for lu in enabled.values() if lu.playing]
    running = [b.lineup for b in model.blocks if _running(b, now_abs)]
    return next((lu.id for lu in [*playing, *running] if shows(lu)), None)


def _standings(
    d: DisplayInput,
    model: _Model,
    clk: _Clock,
    *,
    sched: _Scheduled | None,
    live_id: str | None,
    queued: QueuedView | None,
    next_adv: int | None,
) -> dict[str, _Standing]:
    """Live / queued / waiting for the rows that have a say right now.

    Exactly one row is live: the lineup on the glass (``live_id``). Of the
    others whose window is open, one whose conditions fail waits for them; the
    scheduler's pick (``sched``, which already skips those) is queued until its
    picture lands; the rest are queued behind it. A lineup the display was last
    driven by that is not on the glass yet is queued too. Rows not listed keep
    their schedule status (later today, not today, off)."""
    now_abs = clk.now_abs
    by_id = {lu.id: lu for lu in d.lineups}
    running = {b.lineup.id for b in model.blocks if _running(b, now_abs)}
    winner = sched.lineup if sched is not None and not sched.hold else None
    live = by_id.get(live_id or "")
    out: dict[str, _Standing] = {}
    # A lineup holding the panel after its window (its last frame kept until the
    # next one starts) keeps its schedule status and the ``holding`` flag.
    if live is not None and live.enabled and (live.id in running or live.playing):
        out[live.id] = _Standing("live", "Live")

    def lands_for(lu: LineupInput) -> tuple[str, str] | None:
        """``(when, sentence)`` its picture reaches the glass."""
        if queued is not None and any(st.dashboard_id == queued.dashboard_id for st in lu.steps):
            return queued.lands, f"{queued.name} is waiting for the display's next check-in."
        ev = next(
            (e for e in d.upcoming or () if e.lineup_id == lu.id and e.at > clk.epoch),
            None,
        )
        lands = (
            _lands_at(d, clk, ev.at)
            if ev is not None
            else _lands(d, clk, next_adv)
            if winner is lu and next_adv is not None
            else None
        )
        return (lands.label, lands.text) if lands is not None else None

    for lu in d.lineups:
        if not lu.enabled or lu.id in out:
            continue
        is_running = lu.id in running
        if is_running and not lu.ready:
            what = lu.waits_for or "its conditions pass"
            out[lu.id] = _Standing(
                "waiting",
                "Waiting",
                f"until {what}",
                lu.waits_title or f"Its window is open, but it waits until {what}.",
            )
        elif (is_running and lu is winner) or (lu.playing and not is_running):
            lands = lands_for(lu)
            if lands is not None and lands[0]:
                reason = f"lands {lands[0]}"
                title = f"Next on {d.name}. {lands[1]}"
            else:
                reason = "lands at the next update"
                title = f"Next on {d.name}; it lands at the display's next update."
            out[lu.id] = _Standing("queued", "Queued", reason, title)
        elif is_running:
            ahead = winner if winner is not None and winner is not lu else live
            nxt = _next_point(model, lu, now_abs)
            away = next(
                (
                    found
                    for b in model.blocks
                    if b.lineup is lu and (found := _away_now(b, now_abs)) is not None
                ),
                None,
            )
            if away is not None:
                until, first = away
                if ahead is not None and ahead.priority > lu.priority:
                    first = ahead  # the one of them on the display now
                back = (
                    f"It comes back at {clock(until)}."
                    if nxt == until
                    else "Its window ends before that lineup does."
                )
                out[lu.id] = _Standing(
                    "queued",
                    "Queued",
                    f"behind {short_name(first.name, d.name)}",
                    f"Its window is open, but {first.name} has the display "
                    f"(priority {first.priority} over {lu.priority}). {back}",
                )
            elif (ahead is not None and ahead.priority > lu.priority) or nxt is None:
                # Out-ranked: the higher priority lineup wins every tie.
                name = short_name(ahead.name, d.name) if ahead is not None else ""
                out[lu.id] = _Standing(
                    "queued",
                    "Queued",
                    f"behind {name}" if name else "",
                    (
                        f"Its window is open, but {ahead.name} has the display "
                        f"(priority {ahead.priority} over {lu.priority})."
                        if ahead is not None
                        else "Its window is open; it takes over at its next step."
                    ),
                )
            else:
                # Not out-ranked, only fired before the one on the panel: its
                # next step lands over it.
                nl = _lands(d, clk, nxt)
                out[lu.id] = _Standing(
                    "queued",
                    "Queued",
                    f"next {nl.label or clock(nxt)}",
                    f"Its next step goes to {d.name} at {clock(nxt)}. {nl.text}",
                )
    if d.always_on:
        stalled = (
            d.pending
            and d.published is not None
            and d.published.at is not None
            and clk.epoch - d.published.at > 120
        )
        for lineup_id, status in list(out.items()):
            if status.status == "queued":
                out[lineup_id] = _Standing("waiting", "Scheduled", status.reason, status.title)
        if stalled and d.published is not None:
            target = next(
                (
                    lu
                    for lu in d.lineups
                    if lu.enabled
                    and any(st.dashboard_id == d.published.dashboard_id for st in lu.steps)
                ),
                None,
            )
            if target is not None:
                out[target.id] = _Standing(
                    "queued",
                    "Delivery pending",
                    "awaiting delivery",
                    "The latest frame has not been confirmed delivered for more than 2 min.",
                )
    return out


def _next_point(model: _Model, lineup: LineupInput, now_abs: int) -> int | None:
    """The lineup's next advance strictly after now, in week minutes relative
    to now (it may be next week's)."""
    found = [
        p.t + off
        for b in model.blocks
        if b.lineup is lineup
        for off in (-WEEK_MIN, 0, WEEK_MIN)
        for p in b.pts
        if p.t + off > now_abs
    ]
    return min(found) if found else None


def assign_lanes(segs: Sequence[SegmentView], first: str | None = None) -> int:
    """Put overlapping windows on separate rows (``lane``), so each one shows;
    returns how many rows the day needs. ``first`` (the live lineup) takes the
    main row; the rest go by start, the longer first. Holds and single pushes
    stay on the main row: a hold fills a gap and a push is a moment. Mirrored
    by ``assignLanes`` in static/lineups_render.js for the edit preview."""
    wins = [sg for sg in segs if sg.kind == "window"]
    wins.sort(
        key=lambda sg: (
            sg.lineup_id != first,
            sg.start_min,
            sg.start_min - sg.end_min,
            sg.lineup_id,
        )
    )
    rows: list[list[tuple[int, int]]] = []
    for sg in wins:
        for k, row in enumerate(rows):
            if all(sg.end_min <= a or sg.start_min >= b for a, b in row):
                row.append((sg.start_min, sg.end_min))
                sg.lane = k
                break
        else:
            rows.append([(sg.start_min, sg.end_min)])
            sg.lane = len(rows) - 1
    return max(1, len(rows))


def _next_update_view(
    clk: _Clock,
    *,
    dashboard_id: str,
    name: str,
    lineup_id: str | None,
    push_epoch: float,
    lands: _Lands,
    text: str,
    from_epoch: float,
    from_label: str,
    then: str | None,
) -> NextUpdateView:
    at = lands.epoch
    pct = 0
    in_label = ""
    if at is not None:
        span = at - from_epoch
        if span > 0:
            pct = round(min(100.0, max(0.0, (clk.epoch - from_epoch) / span * 100)))
        mins = max(0, math.ceil((at - clk.epoch) / 60))
        in_label = f"in {'~' if lands.label.startswith('~') else ''}{rel_long(mins)}"
    return NextUpdateView(
        dashboard_id=dashboard_id,
        name=name,
        lineup_id=lineup_id,
        at_epoch=at,
        at_label=lands.label,
        push_at_label=clk.time_of(push_epoch),
        reason=lands.reason,
        text=text,
        warn=lands.held or lands.label.startswith("~"),
        held=lands.held,
        from_label=from_label,
        pct=pct,
        in_label=in_label,
        then_text=then,
    )


_GREY_NOTE = "Shown grey because it is not running now. Its pictures are in colour when it runs."


def _off_why(status: LineupStatus, *, manual: bool, runs_today: bool) -> OffWhyView | None:
    """The tag on a row drawn grey: a lineup that is off, by hand and idle, due
    on another day, or due today but already finished (its window has ended)."""
    if status == "off":
        return OffWhyView("Off", f"Switched off; nothing runs until it is enabled. {_GREY_NOTE}")
    if status != "not_today":
        return None
    if manual:
        return OffWhyView("Not playing", f"Runs by hand and is not playing. {_GREY_NOTE}")
    if runs_today:
        return OffWhyView("Done for today", f"Today's run has ended. {_GREY_NOTE}")
    return OffWhyView("Not today", f"It does not run today. {_GREY_NOTE}")


def _lineup_sort_key(v: LineupView) -> tuple[int, int, str]:
    """Live first, then queued, then waiting, then by when each plays next;
    switched off last."""
    if v.status == "off":
        return (4, 0, v.name.lower())
    group = {"live": 0, "queued": 1, "waiting": 2}.get(v.status, 0 if v.holding else 3)
    return (group, v.sort_minutes, v.name.lower())


def _lineup_view(
    d: DisplayInput,
    lineup: LineupInput,
    model: _Model,
    clk: _Clock,
    dashboards: Mapping[str, DashboardInfo],
    *,
    sched: _Scheduled | None,
    next_adv: int | None,
    next_dash: str | None = None,
    on_id: str | None,
    queued: QueuedView | None,
    fold_default: bool,
    live_id: str | None = None,
    standing: _Standing | None = None,
) -> LineupView:
    now_abs = clk.now_abs
    today = now_abs // DAY_MIN
    mine = [b for b in model.blocks if b.lineup is lineup]
    # Its own run in progress: with overlapping lineups more than one can be
    # running, though only one is on the glass (``standing`` says which).
    lb = next((b for b in mine if _running(b, now_abs)), None)
    live = lb is not None
    holding = model.live_hold is not None and model.live_hold.lineup is lineup
    later = any(now_abs < b.s < (today + 1) * DAY_MIN for b in mine)
    refreshes = sum(1 for b in mine for p in b.pts if (p.t // DAY_MIN) % 7 == today)
    badge, mode_label = _BADGE[lineup.kind]
    days_sorted = sorted(set(lineup.days))

    status: LineupStatus
    if not lineup.enabled:
        status, status_label = "off", "Off"
    elif standing is not None:
        status, status_label = standing.status, standing.label
    elif later:
        status, status_label = "later_today", "Later today"
    elif lineup.kind == "manual":
        status, status_label = "not_today", "By hand"
    else:
        # The row's day tiles say which days; the tag says where it stands.
        status = "not_today"
        status_label = "Done today" if today % 7 in lineup.days else "Not today"

    off_why = _off_why(status, manual=lineup.kind == "manual", runs_today=today % 7 in lineup.days)
    if status == "waiting":
        off_why = OffWhyView(
            "Scheduled" if standing and standing.label == "Scheduled" else "Conditions not met",
            f"{standing.title if standing else ''} {_GREY_NOTE}".strip(),
        )

    # -- window ------------------------------------------------------------
    win = window_minutes(lineup)
    window: WindowView | None = None
    if win is not None:
        s, e = win
        point = lineup.kind == "daily"
        overlaps = window_overlaps_pause(d.pause, lineup)
        p = d.pause
        window = WindowView(
            start=hhmm(s),
            end=None if point else end_hhmm(e),
            label=window_label(lineup),
            start_min=s,
            end_min=e,
            is_point=point,
            wraps=e > DAY_MIN,
            overlaps_pause=overlaps,
            pause_title=(
                f"Part of this window falls in Quiet hours ({pause_label(p)}); "
                "nothing is pushed then"
                if overlaps and p is not None
                else None
            ),
            editable=True,
            end_hint=lineup.end_hint if point else None,
        )

    # -- next run ------------------------------------------------------------
    next_abs = _next_start(mine, now_abs)
    next_run: NextRunView | None = None
    if next_abs is not None and lineup.enabled:
        nday = (next_abs // DAY_MIN) % 7
        diff = next_abs // DAY_MIN - today
        if diff == 0:
            day_lbl = "today"
            main = f"today {clock(next_abs)}"
            sub = f"in {rel_long(next_abs - now_abs)}"
        elif diff == 1:
            day_lbl = "tomorrow"
            main = f"{DAY_ABBR[nday]} {clock(next_abs)}"
            sub = "tomorrow"
        else:
            day_lbl = DAY_ABBR[nday]
            main = f"{DAY_ABBR[nday]} {clock(next_abs)}"
            sub = f"in {diff} days"
        lands = _lands(d, clk, next_abs)
        schedule_only = d.upcoming == ()
        next_run = NextRunView(
            epoch=clk.epoch_of(next_abs),
            week_minute=next_abs,
            hhmm=hhmm(next_abs),
            weekday=nday,
            day_label=day_lbl,
            main=main,
            sub=sub,
            text=f"scheduled {main}" if schedule_only else f"next {main}",
            lands="" if schedule_only else lands.label,
            held=False if schedule_only else lands.held,
            note="Scheduled run only; no delivery projected." if schedule_only else lands.text,
        )

    # -- progress ----------------------------------------------------------
    progress: ProgressView | None = None
    if live and lb is not None and _always_on(lineup, lb):
        # Runs all day and on into tomorrow (12 AM to 12 AM): there is no end to
        # count down to. Only an interruption by quiet hours is worth saying.
        pause = next_pause(d.pause, now_abs)
        pauses_in = paused_until = None
        if pause is not None:
            if pause[2]:
                paused_until = clock(pause[1] % DAY_MIN)
            else:
                pauses_in = pause[0] - now_abs
        title = f"{refreshes} refreshes today. Runs all day."
        if pauses_in is not None:
            title += (
                f" Quiet hours ({pause_label(d.pause)}) pause it in {rel_short(pauses_in)}."
                if d.pause
                else ""
            )
        progress = ProgressView(
            refreshes_today=refreshes,
            window_pct=None,
            ends_in_minutes=None,
            ends_in_label=None,
            starts_in_minutes=None,
            starts_in_label=None,
            title=title,
            always_on=True,
            pauses_in_minutes=pauses_in,
            pauses_in_label=rel_short(pauses_in) if pauses_in is not None else None,
            paused_until_label=paused_until,
        )
    elif live and lb is not None:
        s_rel = lb.s if lb.s <= now_abs else lb.s - WEEK_MIN
        e_rel = lb.e if lb.s <= now_abs else lb.e - WEEK_MIN
        span = max(1, e_rel - s_rel)
        pct = round((now_abs - s_rel) / span * 100)
        ends = e_rel - now_abs
        hold = next((h for h in model.holds if h.after is lb), None)
        title = f"{refreshes} refreshes today. {pct}% through this window."
        if hold is not None and hold.next is not None and lineup.steps:
            last = lineup.steps[hold.last].dashboard_id
            title += (
                f" After {clock(lb.e % DAY_MIN or DAY_MIN, end=True)} {_name(dashboards, last)} "
                f"stays on the panel until {hold.next.lineup.name} at {clock(hold.e)}."
            )
        progress = ProgressView(
            refreshes_today=refreshes,
            window_pct=pct,
            ends_in_minutes=ends,
            ends_in_label=rel_short(ends),
            starts_in_minutes=None,
            starts_in_label=None,
            title=title,
        )
    elif status == "later_today" and next_abs is not None:
        progress = ProgressView(
            refreshes_today=refreshes,
            window_pct=None,
            ends_in_minutes=None,
            ends_in_label=None,
            starts_in_minutes=next_abs - now_abs,
            starts_in_label=rel_short(next_abs - now_abs),
            title=next_run.note if next_run else "",
        )

    # -- steps ---------------------------------------------------------------
    n = len(lineup.steps)
    intended = on_panel = nxt = -1
    next_at = ""
    if lineup.id == live_id and on_id is not None:
        on_panel = next((i for i, s in enumerate(lineup.steps) if s.dashboard_id == on_id), -1)
    if live and sched is not None and sched.lineup is lineup:
        intended = sched.index
        if next_adv is not None and lb is not None and next_adv < _rel_now(lb.e, now_abs):
            nxt = next(
                (p.i for p in lb.pts if p.t % WEEK_MIN == next_adv % WEEK_MIN),
                (intended + 1) % n,
            )
            if next_dash is not None and lineup.steps[nxt].dashboard_id != next_dash:
                # The engine's picker sends another dashboard than the clock's
                # slot names (a rule skips it, priority mode keeps the first).
                nxt = next(
                    (
                        j
                        for k in range(1, n + 1)
                        if lineup.steps[j := (nxt + k) % n].dashboard_id == next_dash
                    ),
                    nxt,
                )
            next_at = clock(next_adv)
    steps: list[StepView] = []
    loops = lineup.kind == "cycle" and n > 1
    ranked = lineup.priority_mode and n > 1
    blocked = (
        blockers([st.always or not st.conditional for st in lineup.steps]) if ranked else [-1] * n
    )
    late = _late_steps(lineup)
    # The step a running priority lineup shows, picked as the scheduler does
    # (``Scheduler._pick_eligible_step``): the first whose conditions do not
    # fail. The others wait behind it or are skipped.
    winner = (
        next(
            (
                j
                for j, st in enumerate(lineup.steps)
                if not (st.conditional and st.cond_ok is False)
            ),
            -1,
        )
        if ranked and status == "live"
        else -1
    )
    for i, st in enumerate(lineup.steps):
        dash = dashboards.get(st.dashboard_id)
        scr = _screen(dash, st.dashboard_id, d)
        pill: PillView | None = None
        if i == on_panel:
            pill = PillView("now", "Now", "On screen now")
        is_queued = (
            i == intended
            and intended != on_panel
            and queued is not None
            and queued.dashboard_id == st.dashboard_id
        )
        if is_queued and queued is not None:
            pill = PillView(
                "queued",
                f"Queued · {queued.lands}" if queued.lands else "Queued",
                "Sent; the display picks it up at its next check-in",
            )
        if i == nxt and not is_queued:
            pill = PillView("next", f"Next {next_at}", f"Next advance {next_at}")
        shot = d.shots.get(st.dashboard_id)
        items = list(dash.items) if dash else []
        count = max(dash.item_count if dash else 1, len(items), 1)
        off_display = bool(
            lineup.explicit_display
            and dash
            and not dash.missing
            and dash.bound_ids
            and d.id not in dash.bound_ids
        )
        fallback = ranked and not st.conditional
        by = blocked[i]
        by_name = _name(dashboards, lineup.steps[by].dashboard_id) if by >= 0 else ""
        never_title = (
            f"{by_name} ({_ordinal(by + 1)}) "
            + (
                "always passes while this lineup runs"
                if lineup.steps[by].conditional
                else "has no conditions"
            )
            + ", so it always wins first."
            if by >= 0
            else f"The lineup ends at {clock(win[1], end=True)}, before its turn."
            if late[i] and win is not None
            else ""
        )
        reason, reason_kind = _step_reason(lineup, dashboards, i, winner)
        if ranked:
            position = f"{_ordinal(i + 1)} choice"
            separator: Literal["arrow", "loop", "else", ""] = "else" if i < n - 1 else ""
        else:
            position = f"{i + 1}/{n}" if n > 1 else "only"
            separator = "arrow" if i < n - 1 else ("loop" if loops else "")
        refresh_minutes = (
            dash.refresh_minutes
            if lineup.kind == "cycle" and not lineup.priority_mode and dash
            else 0
        )
        steps.append(
            StepView(
                index=i,
                position=position,
                # Beside the position, in the chips' own short form ("15m", "1h30").
                refresh_label=dur_short(refresh_minutes) if refresh_minutes > 0 else "",
                refresh_title=(
                    f"Refreshes every {rel_long(refresh_minutes)}" if refresh_minutes > 0 else ""
                ),
                dashboard_id=st.dashboard_id,
                name=scr.name,
                thumb_url="" if off_display else scr.thumb_url,
                composition_digest=(
                    shot.composition_digest if shot else (dash.composition_digest if dash else None)
                ),
                width=scr.width,
                height=scr.height,
                aspect=scr.aspect,
                orientation=scr.orientation,
                dwell_minutes=st.dwell_minutes,
                conditional=st.conditional,
                item_count=count,
                items=[ItemView(it.index, it.label, it.thumb_url, it.key) for it in items],
                pick_items=not (off_display or scr.missing) and any(it.key for it in items),
                draw_items=not (off_display or scr.missing) and bool(dash and dash.draw),
                draw_count=dash.draw_count if dash and dash.draw else 0,
                order_icon=dash.order_icon if dash else "",
                order_title=dash.order_title if dash else "",
                stacked=bool(dash and dash.empty_list and dash.composition_digest),
                item_fit=bool(dash and dash.item_fit),
                current=i == intended,
                next=i == nxt,
                queued=is_queued,
                on_screen=i == on_panel,
                pill=pill,
                separator=separator,
                cond_label=st.cond_label,
                cond_title=st.cond_title,
                cond_ok=st.cond_ok,
                fallback=fallback,
                never=by >= 0 or late[i],
                never_title=never_title,
                blocked_by=by,
                blocked_by_name=by_name,
                reason=reason,
                reason_kind=reason_kind,
                push_title=MISSING_TITLE if scr.missing else f"Push {scr.name} to {d.name} now",
                missing=scr.missing,
                off_display=off_display,
                off_display_note=(
                    "Bound to " + ", ".join(dash.bound_labels or dash.bound_ids)
                    if off_display and dash
                    else ""
                ),
            )
        )
    missing_count = sum(1 for sv in steps if sv.missing)

    live_now: LiveNowView | None = None
    shown = intended if intended >= 0 else on_panel
    if status == "live" and shown >= 0:
        sd = lineup.steps[shown].dashboard_id
        live_now = LiveNowView(
            scheduled_name=_name(dashboards, sd),
            on_screen_name=_name(dashboards, on_id) if on_id else None,
            in_sync=on_id is None or on_id == sd,
            lands=queued.lands if queued and queued.dashboard_id == sd else None,
        )

    step_min, step_lbl, cycle_min, cycle_lbl = _step_meta(lineup)
    folded = status in ("not_today", "off", "waiting") or (fold_default and status == "later_today")
    if lineup.kind == "daily":
        primary: PrimaryAction = "push"
        primary_label = "Push now: send it to the display"
    elif live and lineup.kind == "cycle":
        primary, primary_label = "skip", "Advance to the next dashboard"
    else:
        primary, primary_label = "play", "Play now: start this lineup on the panel"
    u = lineup.urls
    sort_minutes = (
        0
        if live or status == "live"
        else ((next_abs - now_abs) if next_abs is not None else WEEK_MIN)
    )
    return LineupView(
        id=lineup.id,
        name=lineup.name,
        display_id=d.id,
        kind=lineup.kind,
        badge=badge,
        mode_label=mode_label,
        enabled=lineup.enabled,
        status=status,
        status_label=status_label,
        holding=holding,
        days=[i in lineup.days for i in range(7)],
        today_index=today,
        days_label=days_label(days_sorted),
        days_text="every day"
        if len(days_sorted) == 7
        else ", ".join(DAY_ABBR[x] for x in days_sorted),
        window=window,
        step_count=n - missing_count,
        missing_count=missing_count,
        step_minutes=step_min,
        step_label=step_lbl,
        cycle_minutes=cycle_min,
        cycle_label=cycle_lbl,
        refreshes_today=refreshes,
        progress=progress,
        next_run=next_run,
        live_now=live_now,
        folded=folded,
        steps=steps,
        actions=ActionsView(
            primary=primary,
            primary_label=primary_label,
            edit_url=u.edit,
            toggle_url=u.toggle,
            delete_url=u.delete,
            fire_url=u.fire,
            play_url=u.play,
            push_step_url=u.push_step,
            window_url=u.window,
            days_url=u.days,
            can_push_step=bool(lineup.steps),
            bind_url=u.bind,
            fit_url=u.fit,
            step_item_url=u.step_item,
            name_url=u.name,
            order_url=u.order,
            export_url=u.export,
            duplicate_url=u.duplicate,
        ),
        sort_minutes=sort_minutes,
        off_why=off_why,
        priority=lineup.priority,
        priority_mode=lineup.priority_mode,
        late=_late_view(lineup, d),
        status_reason=standing.reason if standing and status == standing.status else "",
        status_title=standing.title if standing and status == standing.status else "",
    )


def resolve_day(raw: str | None, today: int) -> int:
    """The ``?day=`` parameter: a weekday ``0``-``6`` (``day=1`` is Tuesday),
    ``today``, ``tomorrow``, ``yesterday``, or an offset ``+1`` / ``-1``
    (send the plus encoded, ``day=%2B1``; ``?offset=1`` on the JSON route
    avoids it). An unencoded ``+1`` arrives decoded as `` 1`` and is read as
    the offset it meant, not as weekday 1. Anything else is today."""
    if raw is None:
        return today
    if raw[:1] == " " and raw.strip().isascii() and raw.strip().isdigit():
        raw = "+" + raw.strip()
    v = raw.strip().lower()
    if v in ("", "today"):
        return today
    if v == "tomorrow":
        return (today + 1) % 7
    if v == "yesterday":
        return (today - 1) % 7
    try:
        if v[0] in "+-":
            return (today + int(v)) % 7
        n = int(v)
    except ValueError:
        return today
    return n if 0 <= n <= 6 else today


def fold_by_default(displays: Sequence[DisplayInput]) -> bool:
    """More than one display has a multi-step lineup: later-today rows fold
    too, so the page reads as headers first."""
    busy = sum(1 for d in displays if any(len(lu.steps) > 1 for lu in d.lineups))
    return busy > 1


def build_view(
    displays: Sequence[DisplayInput],
    dashboards: Mapping[str, DashboardInfo],
    *,
    now: datetime,
    selected_day: int | None = None,
    unassigned: Sequence[LineupInput] = (),
    tz_name: str = "",
    time_cycle: str = "h23",
) -> LineupsView:
    """The whole Lineups page. ``now`` must be aware (local time); labels
    read on ``time_cycle`` (``h12`` / ``h23``, see :func:`clock`)."""
    clk = _make_clock(now)
    today = clk.now_abs // DAY_MIN
    day = today if selected_day is None else selected_day % 7
    fold = fold_by_default(displays)
    orphan = DisplayInput(
        id="",
        name="Not on a display yet",
        width=0,
        height=0,
        reach=Reach("unknown"),
        lineups=tuple(unassigned),
    )
    with using_time_cycle(time_cycle):
        views = [build_display(d, clk, dashboards, day, fold) for d in displays]
        # One at a time: with no display, they share none and replace nobody.
        orphans = [
            row
            for lu in unassigned
            for row in build_display(
                dataclasses.replace(orphan, lineups=(lu,)), clk, dashboards, day, fold
            ).lineups
        ]
        orphans.sort(key=_lineup_sort_key)
        # A time window can be active without a destination. Never present
        # that projection as a live or queued delivery, including on redraw.
        for row in orphans:
            if row.enabled:
                row.status = "waiting"
                row.status_label = "Unassigned"
                row.status_reason = "Choose a display"
                row.status_title = "Assign a display in the lineup editor to start sending."
            row.progress = row.live_now = row.next_run = None
            row.holding = False
            for step in row.steps:
                step.current = step.next = step.queued = step.on_screen = False
                step.pill = None
        cycle = _TIME_CYCLE.get()
    targets: dict[str, list[str]] = {}
    for view in views:
        for row in view.lineups:
            targets.setdefault(row.id, []).append(view.name)
    for view in views:
        for row in view.lineups:
            names = targets[row.id]
            if len(names) > 1:
                row.warnings.append("Shared lineup. Changes apply to " + ", ".join(names) + ".")
    count = len(set(targets).union(row.id for row in orphans))
    return LineupsView(
        now=NowView(
            epoch=clk.epoch,
            iso=clk.now.isoformat(),
            weekday=today,
            minute=clk.now_abs % DAY_MIN,
            hhmm=hhmm(clk.now_abs),
            tz=tz_name or (getattr(clk.tz, "key", "") or str(clk.tz)),
        ),
        selected_day=day,
        fold_default=fold,
        lineup_count=count,
        displays=views,
        unassigned=orphans,
        time_cycle=cycle,
    )


# ---------------------------------------------------------------------------
# Mockup sample
# ---------------------------------------------------------------------------

#: "Now" in the mockup: Wednesday 18:12 (2026-10-28 is a Wednesday).
SAMPLE_NOW = datetime(2026, 10, 28, 18, 12, tzinfo=UTC)

_SAMPLE_DASH: dict[str, str] = {
    "family": "Family",
    "newspaper": "Newspaper",
    "art": "Art",
    "ainews": "AI News",
    "quotes": "Quotes",
    "comics": "Comics",
    "nightsky": "Night sky",
    "weather": "Weather",
    "calendar": "Calendar",
    "recipes": "Recipes",
    "bus": "Bus times",
}
_SAMPLE_ITEMS: dict[str, int] = {"quotes": 20, "art": 12, "recipes": 8}


def sample_inputs() -> tuple[list[DisplayInput], dict[str, DashboardInfo]]:
    """The mockup's demo data as builder inputs."""

    def at(hh: int, mm: int) -> float:
        return SAMPLE_NOW.replace(hour=hh, minute=mm).timestamp()

    dashboards = {
        k: DashboardInfo(
            id=k,
            name=v,
            item_count=_SAMPLE_ITEMS.get(k, 1),
            items=tuple(
                ItemInfo(
                    i,
                    f"{v} {i + 1} of {_SAMPLE_ITEMS[k]}",
                    # Only the art gallery can show a chosen item (the others
                    # stand for widgets that cannot be pinned).
                    key=f"{k}-{i + 1}.jpg" if k == "art" else "",
                )
                for i in range(_SAMPLE_ITEMS.get(k, 0))
            ),
        )
        for k, v in _SAMPLE_DASH.items()
    }

    def cyc(
        id_: str,
        name: str,
        days: tuple[int, ...],
        start: str,
        end: str,
        step: int,
        steps: Sequence[str],
        cond: Sequence[str] = (),
    ) -> LineupInput:
        return LineupInput(
            id=id_,
            name=name,
            kind="cycle",
            days=days,
            start=start,
            end=end,
            steps=tuple(StepInput(s, step, s in cond) for s in steps),
            urls=_sample_urls(id_),
        )

    frame = DisplayInput(
        id="frame",
        settings_url="/settings/devices/frame",
        name="Visionect frame",
        gamut="grey16",
        grey_levels=16,
        width=1440,
        height=2560,
        icon="portrait",
        spec="32in portrait · 1440×2560",
        reach=Reach(MODE_CONNECTED, live=True),
        pause=PauseInput(23 * 60, 6 * 60 + 30),
        on_screen=OnScreenInput("family", at(18, 0)),
        published=PublishedInput("family", at(18, 0)),
        lineups=(
            cyc(
                "dinner",
                "Dinner (Mon–Wed)",
                (0, 1, 2),
                "17:00",
                "20:00",
                30,
                ["newspaper", "art", "family", "ainews", "quotes", "comics"],
                ["art", "comics"],
            ),
            LineupInput(
                id="night",
                name="Night",
                kind="daily",
                start="22:00",
                steps=(StepInput("nightsky"),),
                urls=_sample_urls("night"),
            ),
            cyc(
                "breakfast",
                "Breakfast",
                (1, 2, 3, 4),
                "06:30",
                "09:30",
                15,
                ["family", "newspaper", "quotes", "ainews"],
            ),
            cyc(
                "weekend",
                "Morning (weekend)",
                (5, 6),
                "08:00",
                "11:00",
                36,
                ["art", "comics", "quotes", "family", "newspaper"],
                ["comics"],
            ),
            cyc(
                "monday",
                "Morning (Mon)",
                (0,),
                "06:00",
                "09:00",
                60,
                ["family", "newspaper", "ainews"],
            ),
        ),
    )
    kitchen = DisplayInput(
        id="kitchen",
        settings_url="/settings/devices/kitchen",
        name="Kitchen display",
        width=800,
        height=480,
        icon="landscape",
        spec="7.5in · 800×480",
        reach=Reach(MODE_SLEEPS, next_checkin_at=at(18, 18), gap_s=1200),
        pause=PauseInput(22 * 60 + 30, 6 * 60),
        on_screen=OnScreenInput("bus", at(17, 58)),
        published=PublishedInput("weather", at(18, 0)),
        lineups=(
            cyc(
                "kitchen",
                "Kitchen all day",
                ALL_DAYS,
                "06:00",
                "22:30",
                30,
                ["weather", "calendar", "recipes", "bus"],
            ),
        ),
    )
    return [frame, kitchen], dashboards


def _sample_urls(lineup_id: str) -> LineupUrls:
    return LineupUrls(
        edit=f"/decks/{lineup_id}/edit",
        toggle=f"/decks/{lineup_id}/toggle",
        delete=f"/decks/{lineup_id}/delete",
        push_step=f"/decks/{lineup_id}/push-step",
        step_item=f"/decks/{lineup_id}/step-item",
        window=f"/decks/{lineup_id}/window",
        days=f"/decks/{lineup_id}/days",
        export=f"/bundles/export?lineup={lineup_id}",
        duplicate=f"/decks/{lineup_id}/duplicate",
    )


def sample_view_model(selected_day: int | None = None, time_cycle: str = "h23") -> LineupsView:
    """The mockup's demo page (Wednesday 18:12) through the real builder:
    a connected Visionect frame in sync showing Family with AI News next
    at 18:30, and a sleeping kitchen display showing Bus times with Weather
    queued to land ~18:18."""
    displays, dashboards = sample_inputs()
    return build_view(
        displays,
        dashboards,
        now=SAMPLE_NOW,
        selected_day=selected_day,
        tz_name="UTC",
        time_cycle=time_cycle,
    )


__all__ = [
    "ALL_DAYS",
    "DAY_ABBR",
    "DAY_LETTER",
    "DAY_MIN",
    "DAY_PLURAL",
    "SAMPLE_NOW",
    "SCALE_TIERS",
    "WEEK_MIN",
    "ActionsView",
    "Clash",
    "DashboardInfo",
    "DayBarView",
    "DisplayInput",
    "DisplayView",
    "FrameInput",
    "FrameView",
    "HeaderNoteView",
    "ItemInfo",
    "ItemView",
    "LineupInput",
    "LineupKind",
    "LineupStatus",
    "LineupUrls",
    "LineupView",
    "LineupsView",
    "LinkView",
    "LiveNowView",
    "NextLineView",
    "NextRunView",
    "NextUpdateView",
    "NowView",
    "OnScreenInput",
    "PauseInput",
    "PauseSegmentView",
    "PauseView",
    "PillKind",
    "PillView",
    "PointView",
    "PrimaryAction",
    "ProgressView",
    "PublishedInput",
    "QueuedThumbView",
    "QueuedView",
    "RuntimeStep",
    "ScheduledView",
    "ScreenView",
    "SegmentKind",
    "SegmentStepView",
    "SegmentView",
    "StartLabelView",
    "StepInput",
    "StepView",
    "TickView",
    "UpcomingInput",
    "WindowView",
    "build_display",
    "build_view",
    "clash_keys",
    "clock",
    "clock_range",
    "day_relative",
    "day_spans",
    "days_label",
    "dur_short",
    "end_hhmm",
    "find_clash",
    "find_clashes",
    "fold_by_default",
    "hhmm",
    "in_pause",
    "parse_hhmm",
    "pause_label",
    "rel_long",
    "rel_short",
    "resolve_day",
    "sample_inputs",
    "sample_view_model",
    "start_labels",
    "using_time_cycle",
    "window_label",
    "window_minutes",
    "window_overlaps_pause",
]
