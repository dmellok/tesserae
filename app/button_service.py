"""Button dispatch service.

Ties together the pieces the REST handler shouldn't have to know about:

* resolve the device's active rotation (highest-priority enabled
  rotation whose ``device_ids`` includes this device);
* load per-device rotation state (or default it);
* look up the button in the device's ``button_map`` with fallback to
  the app-global ``button_map`` and finally the hardcoded default
  (``left`` -> rotate_prev, ``right`` -> rotate_next,
  ``refresh`` -> refresh);
* dedup incoming events against the persisted
  ``last_button_event_id`` (or a same-button-within-N-seconds
  fallback when the firmware doesn't send an id);
* dispatch through ``button_actions.dispatch`` to compute a new step
  index / target page / refresh flag;
* update persistent state (new step, override_until, dedup
  fingerprints);
* trigger a push on the resolved page so the returned frame reflects
  the new state on this same wake.

Returns a ``ButtonHandleResult`` the REST handler can encode into the
``rotation`` block on ``/frame`` and ``/status`` responses.

mypy --strict applies to this module.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from app.button_actions import (
    DEFAULT_BUTTON_MAP,
    DEFAULT_DEBOUNCE_SECONDS,
    ActionContext,
    ActionResult,
    ButtonActionError,
    dispatch,
    page_name_index,
    parse_action_spec,
)
from app.device_loader import DeviceRegistry
from app.push import DELIVERED_STATUSES, PushManager, PushResult
from app.scheduler import RotationSource, _deck_to_rotation
from app.state.deck_model import Deck
from app.state.deck_nav_store import DeckNavStore, navigation_locked
from app.state.deck_store import DeckStore
from app.state.device_rotation_state_model import DeviceRotationState
from app.state.device_rotation_state_store import DeviceRotationStateStore
from app.state.event_log import EventLog
from app.state.page_store import Page, PageStore
from app.state.rotation_model import Rotation
from app.state.settings_store import SettingsStore
from app.touch_regions import (
    classify_stroke,
    hit_test,
    is_side_effecting,
    resolve_gesture_action,
    slide_declaration,
    slide_value,
    substitute_value,
)

log = logging.getLogger(__name__)


def _handles_swipe(region: dict[str, Any] | None, gesture: str) -> bool:
    """True when ``region`` declares an action for this swipe direction.
    Used by the swipe end-point fallback so a swipe is only re-homed onto a
    region that actually handles it (issue #49). Sliders aren't matched here
    (they're a press-on interaction, not a swipe target)."""
    return region is not None and resolve_gesture_action(region, gesture) is not None


# Relay prewarm TTL bounds (see ``spawn_relay_prewarm``). The floor keeps a
# one-minute dwell from expiring before home's ~30 s relay poll even sees
# the press; the ceiling bounds how stale a "next page" a sleeping panel
# can be handed when its rotation dwells for hours.
RELAY_PREWARM_MIN_TTL_S: float = 60.0
RELAY_PREWARM_MAX_TTL_S: float = 30 * 60.0

# Cap on how long a manual override sticks when we can't compute the
# rotation's next daily anchor (no rotation bound, or a degenerate
# anchor value). One hour is long enough to prevent a "scheduler yanks
# it back" surprise but short enough that an abandoned device doesn't
# get stuck forever. Overridable by ``settings.app.button_hold_seconds``.
_FALLBACK_HOLD_SECONDS = 3600

# Webhook fires happen in a daemon thread so the /frame response
# returns immediately (battery devices care). This is fire-and-forget:
# failures are logged and dropped, no retries. Timeout is short enough
# that a stuck external endpoint doesn't strand threads. Overridable
# via ``settings.app.button_webhook_timeout_s``.
_WEBHOOK_TIMEOUT_SECONDS = 3.0

# Home Assistant service calls fired from a touch action run
# synchronously (the wake's response must report dispatched vs failed),
# so keep the ceiling tight. Overridable via
# ``settings.app.touch_ha_timeout_s``.
_HA_TIMEOUT_SECONDS = 5.0

# Post-action reconcile debounce: after an HA action, the current page
# re-renders in the background so the panel catches up with the new
# state; a burst of taps coalesces into one render this many seconds
# after the last action. Patch-capable devices (overlay schema >= 2)
# get the short window (the reconcile lands as partial-refresh rects,
# so eagerness is cheap); everything else gets the longer one, because
# its reconcile is a full push -> full e-ink repaint. Overridable via
# ``settings.app.touch_patch_debounce_s`` /
# ``settings.app.touch_repush_debounce_s``.
_PATCH_DEBOUNCE_SECONDS = 0.4
_REPUSH_DEBOUNCE_SECONDS = 3.0

# ``webhook_refresh`` reconcile delay (#242). Unlike the HA path, the
# webhook POST is fire-and-forget: nothing tells us when the receiver has
# committed, so reconciling on the usual debounce risks re-rendering
# before the state the dashboard reads has actually changed. This floor
# is applied on top of the normal debounce and is deliberately generous,
# since only the operator knows their receiver's latency. Overridable via
# ``settings.app.button_webhook_refresh_delay_s``.
_WEBHOOK_REFRESH_DELAY_SECONDS = 5.0

# How long a press or a remote step waits for another navigation of the
# same display (a scheduler advance mid-render, another press) to finish.
# Past it a remote step gives up as busy; a physical press goes ahead
# unserialised rather than leave the panel's request hanging on a render
# that may be stuck.
NAV_LOCK_TIMEOUT_S = 30.0

# Actions whose spec carries a webhook URL to fire.
_WEBHOOK_ACTIONS = ("webhook", "webhook_refresh")

# ``room_book`` writes into the room's own calendar (#90). It reuses the
# webhook_refresh delay rather than having its own: the reason for
# waiting is the same, the calendar needs a moment to reflect the write
# before the panel re-reads it.


def _spec_label(spec: str | dict[str, Any] | None) -> str | None:
    """A loggable string form of an action spec (dict specs serialise)."""
    if spec is None:
        return None
    return spec if isinstance(spec, str) else json.dumps(spec, sort_keys=True)


@dataclass(frozen=True)
class ButtonHandleResult:
    """What the REST handler needs to encode into the response.

    Attributes carry both the *decision* (dedup vs unmapped vs
    dispatched) and the *state* that dispatch resolved to. When the
    device is bound to no rotation at all, ``rotation_id`` is None
    and downstream serialisation omits the whole rotation envelope.
    """

    device_id: str
    dedup: bool  # True if the event was a retry / debounced no-op
    unmapped: bool  # True if the button name wasn't in any button_map
    action_spec: str | None  # resolved spec from button_map
    action_description: str | None
    rotation_id: str | None
    step_index: int
    step_page_id: str | None
    step_count: int
    manual_override: bool
    override_until: datetime | None
    pushed_page_id: str | None
    push_result: PushResult | None
    force_download: bool = False
    # True when the action's visible outcome is up to an external receiver
    # (a fire-and-forget webhook) and nothing was pushed on this wake: the
    # frame route keeps the panel on what it already shows instead of
    # repainting an unrelated re-render ahead of the receiver's push (#274).
    hold_frame: bool = False
    # Why the action didn't land, for callers that report it (Home
    # Assistant's Last error): a push that didn't reach the panel. None when
    # it landed or there was nothing to do.
    error: str | None = None

    def to_envelope(self) -> dict[str, str | int | bool | None]:
        """Serialisable subset for the ``rotation`` block on ``/frame``
        and ``/status`` responses. Omits internal fields like
        ``push_result`` which are useful for logging but not the
        firmware."""
        return {
            "rotation_id": self.rotation_id,
            "step_index": self.step_index if self.rotation_id else None,
            "step_page_id": self.step_page_id,
            "step_count": self.step_count if self.rotation_id else None,
            "manual_override": self.manual_override,
            "override_until": (self.override_until.isoformat() if self.override_until else None),
        }


@dataclass(frozen=True)
class TouchStroke:
    """A raw touch stroke as reported by the firmware, in the served
    frame's pixel space. A tap is a stroke whose end point equals (or
    sits within the tap radius of) its start point; clients that only
    track a single point send the same coordinates for both."""

    x0: int
    y0: int
    x1: int
    y1: int
    duration_ms: int | None = None

    def to_log(self) -> dict[str, int | None]:
        return {
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True)
class TouchHandleResult:
    """Outcome of a touch stroke.

    ``outcome`` is one of ``deduped`` / ``no_frame`` / ``stale`` /
    ``no_target`` / ``blocked`` (guard-chain exits; ``blocked`` = a
    side-effecting action from raw markup, refused by the provenance
    gate) or ``dispatched`` / ``noop`` / ``webhook_dispatched`` /
    ``ha_dispatched`` / ``ha_failed`` / ``error`` (the action ran,
    mirroring the button statuses). ``gesture`` includes ``slide`` for
    slider regions, whose 0-100 ``value`` is what the stroke resolved
    to. ``base`` carries the rotation envelope the REST layer
    serialises, exactly as a button press would."""

    outcome: str
    gesture: str | None
    base: ButtonHandleResult
    magnitude: int = 0
    action_spec: str | None = None
    value: int | None = None


def _same_event_id(state: DeviceRotationState, event_id: int | None) -> bool:
    """Equality-only id dedup, as ``ButtonService._is_duplicate``: a retry
    resends the same id. Id 0 marks a counter that started over and never
    matches."""
    return (
        event_id is not None
        and event_id != 0
        and state.last_button_event_id is not None
        and event_id == state.last_button_event_id
    )


def menu_pages(pages: Iterable[Page], device_id: str) -> list[Page]:
    """The dashboards a panel's own menu may offer: those bound to the
    device and not archived, in dashboard-list order. Binding is what lets a
    push reach a device at all, and a bound dashboard already renders at that
    device's panel size, so nothing else is listed."""
    return [p for p in pages if not p.archived and device_id in p.device_ids]


def _first_mapped(button_map: object, names: list[str]) -> str | None:
    """The action ``button_map`` gives the first of ``names`` it maps to a
    non-empty string, or None."""
    if not isinstance(button_map, dict):
        return None
    for name in names:
        value = button_map.get(name)
        if isinstance(value, str) and value:
            return value
    return None


class ButtonService:
    def __init__(
        self,
        *,
        rotation_store: RotationSource,
        state_store: DeviceRotationStateStore,
        settings_store: SettingsStore,
        page_store: PageStore,
        push_manager: PushManager | Callable[[], PushManager | None] | None,
        event_log: EventLog | None = None,
        clock: Callable[[], datetime] | None = None,
        deck_store: DeckStore | None = None,
        deck_nav_store: DeckNavStore | None = None,
        devices: DeviceRegistry | None = None,
        device_status: Callable[[], dict[str, Any]] | None = None,
        timezone_provider: Callable[[], tzinfo | None] | None = None,
        live_step: Callable[[Rotation], int | None] | None = None,
        step_ok: Callable[[Rotation, int], bool] | None = None,
    ) -> None:
        # The scheduler's own picks (conditions, priority order): with no
        # manual hold a press starts from the step actually live, not step 0,
        # and Next / Previous skip steps whose conditions fail. Unset keeps
        # the old time-free behaviour (tests, hosts without a scheduler).
        self._live_step = live_step
        self._step_ok = step_ok
        self._rotations = rotation_store
        self._state = state_store
        self._settings = settings_store
        self._pages = page_store
        # Settings -> App -> Timezone, read at each call so a change picks up
        # live. None (or a provider returning None) means host-local. Only
        # used to place a rotation's daily anchor when a hold expires.
        self._tz_provider = timezone_provider
        # Optional Decks wiring: when both are present, a button that maps to a
        # deck-graph link on the device's current page navigates the deck
        # (promoting a pre-warmed frame) instead of the rotation.
        self._decks = deck_store
        self._deck_nav = deck_nav_store
        # Only needed to normalise a touch stroke (frame pixels) against a
        # deck zone (normalised 0..1); button navigation doesn't use it.
        self._devices = devices
        # Accept either a live PushManager (or any duck-type with a
        # ``.push`` method, useful for tests) or a zero-arg callable
        # that returns one on each call (production, where the
        # transport rebuild swaps the manager and a held reference
        # would go stale). Normalise to a getter.
        resolved: PushManager | None
        if push_manager is None:
            resolved = None
            self._push_getter: Callable[[], PushManager | None] = lambda: resolved
        elif hasattr(push_manager, "push"):
            resolved = push_manager  # type: ignore[assignment]
            self._push_getter = lambda: resolved
        else:
            self._push_getter = push_manager
        self._event_log = event_log
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        # Live device-status cache getter (heartbeat capabilities). The
        # post-action reconcile reads the sticky ``overlay`` capability
        # from it to pick the patch path over a full re-push.
        self._device_status = device_status
        # Post-action reconcile debounce state: device_id -> monotonic
        # time of its last action. Presence of a key means a worker
        # thread is already draining that device.
        self._reconcile_lock = threading.Lock()
        self._reconcile_last: dict[str, float] = {}
        # Per-device delay floor applied on top of the normal debounce,
        # raised by actions that need to outwait an external system
        # (``webhook_refresh``). Cleared with ``_reconcile_last``, so it
        # never leaks into a later unrelated reconcile.
        self._reconcile_min_delay: dict[str, float] = {}
        # Input-event listeners (HA discovery's per-display ``event``
        # entity). Called after a button / touch has been fully handled,
        # on the request thread, with a small serialisable dict.
        self._listeners: list[Callable[[dict[str, Any]], None]] = []

    # ---- event listeners --------------------------------------------

    def add_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Register ``callback`` for every handled button press / touch.

        The payload is ``{device_id, kind, name, outcome, ...}`` where
        ``kind`` is ``button`` / ``tap`` / ``swipe`` / ``slide`` and the rest
        are gesture details (button name, gesture, page landed on, slider
        value). Listeners must not raise; failures are logged and dropped
        so an observer can never break the wake that produced the event."""
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _emit(self, payload: dict[str, Any]) -> None:
        for callback in list(self._listeners):
            try:
                callback(payload)
            except Exception:
                log.exception("button listener failed")

    def _emit_button(self, device_id: str, button: str, result: ButtonHandleResult) -> None:
        if result.dedup:
            return
        self._emit(
            {
                "device_id": device_id,
                "kind": "button",
                "name": button,
                "outcome": (
                    "unmapped"
                    if result.unmapped
                    else ("pushed" if result.pushed_page_id else "dispatched")
                ),
                "action": result.action_spec,
                "page_id": result.pushed_page_id or result.step_page_id,
            }
        )

    def _emit_touch(self, device_id: str, result: TouchHandleResult) -> None:
        if result.outcome == "deduped":
            return
        gesture = result.gesture or "tap"
        kind = (
            "slide" if gesture == "slide" else ("swipe" if gesture.startswith("swipe") else "tap")
        )
        self._emit(
            {
                "device_id": device_id,
                "kind": kind,
                "name": gesture,
                "outcome": result.outcome,
                "action": result.action_spec,
                "value": result.value,
                "page_id": result.base.pushed_page_id or result.base.step_page_id,
            }
        )

    # ---- public API --------------------------------------------------

    def snapshot(self, device_id: str) -> ButtonHandleResult:
        """Read-only view of the current rotation position for a
        device. Used to attach the rotation envelope to a ``/frame``
        response when no button was pressed on this wake."""
        rotation = self._resolve_rotation(device_id)
        state = self._state.get(device_id)
        step_index, manual = self._effective_step_index(rotation, state)
        step_page_id = rotation.steps[step_index].page_id if rotation is not None else None
        return ButtonHandleResult(
            device_id=device_id,
            dedup=False,
            unmapped=False,
            action_spec=None,
            action_description=None,
            rotation_id=rotation.id if rotation is not None else None,
            step_index=step_index,
            step_page_id=step_page_id,
            step_count=len(rotation.steps) if rotation is not None else 0,
            manual_override=manual,
            override_until=state.override_until if (state is not None and manual) else None,
            pushed_page_id=None,
            push_result=None,
        )

    def handle_button(
        self,
        *,
        device_id: str,
        button: str,
        event_id: int | None,
        button_key: str | None = None,
    ) -> ButtonHandleResult:
        """Full path: resolve, dedup, dispatch, persist, push, then notify
        listeners (see :meth:`add_listener`).

        ``button_key`` names the physical button (``a``-``d`` on an Inky
        Impression) when the client sends one beside the ``button`` action
        name. A button map entry for the key wins over one for the name, so
        each physical button can be bound on its own; see
        :meth:`_resolve_action_spec`."""
        with navigation_locked(self._deck_nav, [device_id], timeout=NAV_LOCK_TIMEOUT_S) as held:
            if not held:
                log.warning(
                    "button press: device=%s navigation still busy after %.0fs; going ahead",
                    device_id,
                    NAV_LOCK_TIMEOUT_S,
                )
            result = self._handle_button(
                device_id=device_id, button=button, event_id=event_id, button_key=button_key
            )
        self._emit_button(device_id, button, result)
        return result

    def show_page(
        self,
        *,
        device_id: str,
        page_id: str,
        event_id: int | None,
    ) -> ButtonHandleResult:
        """A dashboard picked from the panel's own menu: the same path as a
        button bound to ``page:<id>``, minus the button map. Only a dashboard
        :func:`menu_pages` lists for the device is accepted, since a push
        reaches bound devices only; anything else is recorded as an error and
        the wake serves the current frame. The trigger label carries the page
        id, so the no-id dedup window can't swallow a second, different pick."""
        trigger = f"menu:{page_id}"
        with navigation_locked(self._deck_nav, [device_id], timeout=NAV_LOCK_TIMEOUT_S) as held:
            if not held:
                log.warning(
                    "menu pick: device=%s navigation still busy after %.0fs; going ahead",
                    device_id,
                    NAV_LOCK_TIMEOUT_S,
                )
            result = self._show_page(
                device_id=device_id, page_id=page_id, trigger=trigger, event_id=event_id
            )
        self._emit_button(device_id, trigger, result)
        return result

    def _show_page(
        self, *, device_id: str, page_id: str, trigger: str, event_id: int | None
    ) -> ButtonHandleResult:
        now = self._clock()
        rotation = self._resolve_rotation(device_id)
        state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)
        current_step_index, manual = self._effective_step_index(rotation, state)
        origin_extra: dict[str, object] = {"button": trigger, "button_event_id": event_id}
        if self._is_duplicate(state, button=trigger, event_id=event_id, now=now):
            result_dedup = ButtonHandleResult(
                device_id=device_id,
                dedup=True,
                unmapped=False,
                action_spec=None,
                action_description="duplicate; ignored",
                rotation_id=rotation.id if rotation is not None else None,
                step_index=current_step_index,
                step_page_id=(
                    rotation.steps[current_step_index].page_id if rotation is not None else None
                ),
                step_count=len(rotation.steps) if rotation is not None else 0,
                manual_override=manual,
                override_until=state.override_until if manual else None,
                pushed_page_id=None,
                push_result=None,
            )
            self._emit_history_row(
                result=result_dedup, origin="button", origin_extra=origin_extra, status="deduped"
            )
            return result_dedup

        # An unlisted id goes through as an unknown page so the action layer
        # refuses it and the refusal lands in History like any bad mapping.
        listed = {p.id for p in menu_pages(self._pages.list(), device_id)}
        ctx = ActionContext(
            device_id=device_id,
            current_step_index=current_step_index,
            rotation_step_count=len(rotation.steps) if rotation is not None else 0,
            rotation_id=rotation.id if rotation is not None else None,
            known_page_ids=frozenset(listed),
            page_ids_by_name={},
        )
        return self._dispatch_spec(
            device_id=device_id,
            spec=f"page:{page_id}",
            ctx=ctx,
            rotation=rotation,
            state=state,
            now=now,
            current_step_index=current_step_index,
            manual=manual,
            trigger_label=trigger,
            event_id=event_id,
            origin="button",
            origin_extra=origin_extra,
        )

    def following_deck(self, device_id: str) -> Deck | None:
        """The lineup a display is following right now.

        The one its nav record points at while that lineup still binds the
        display: the scheduler writes the record on every timer advance,
        and button / touch navigation and going live write it too, so it
        names the lineup whose page is on the glass. Otherwise the first
        enabled lineup bound to it (what :meth:`_bound_deck` picks). Same
        rule as ``HomeAssistantDiscovery._lineup_for_device``, so HA's
        Next / Previous step the lineup its Lineup select shows. None
        without deck wiring, or when nothing binds the display."""
        if self._decks is None or self._deck_nav is None:
            return None
        try:
            decks = self._decks.all()
        except Exception:
            log.exception("following deck: deck store read failed for %s", device_id)
            return None
        try:
            rec = self._deck_nav.get(device_id)
        except Exception:
            rec = None
        nav_deck_id = rec.get("deck_id") if isinstance(rec, dict) else None
        if isinstance(nav_deck_id, str) and nav_deck_id:
            for deck in decks:
                if deck.id == nav_deck_id and device_id in deck.device_ids:
                    return deck
        for deck in decks:
            if deck.enabled and device_id in deck.device_ids:
                return deck
        return None

    def step(
        self,
        *,
        device_id: str,
        forward: bool,
        source: str = "home_assistant",
        lock_timeout_s: float | None = None,
        settle_max_s: float | None = None,
    ) -> ButtonHandleResult:
        """Move one display a page forward or back on behalf of something
        other than the panel (Home Assistant's per-display Next / Previous).

        The same machinery as a physical ``right`` / ``left`` press under
        the default button map, minus what only makes sense for a press on
        the glass:

        * When the display follows a lineup (:meth:`following_deck`), it
          moves within THAT lineup, not the first one bound, so a display
          on several time-slot lineups steps the one it is showing. The
          page's graph link for the button wins, else the next / previous
          page in lineup order, wrapping; the warmed frame is promoted or
          the page rendered and the nav position recorded, as
          :meth:`_deck_navigate` does for a press, except that a render
          that never reached the display leaves the position alone. No
          hold: a timer lineup moves on at its next step boundary. From a
          recorded position the lineup no longer contains, it steps from
          the entry page. A one-page lineup has nowhere to go: a no-op,
          rather than falling through to some other lineup's rotation.
        * With no lineup, ``rotate_next`` / ``rotate_prev`` runs on the
          display's rotation (one targeting it directly or through its
          dashboards' bindings) and holds the way a button press does. No
          rotation either: a no-op.
        * The button map isn't consulted (a ``right`` remapped to a webhook
          still steps), the step isn't deduplicated, it leaves the panel's
          dedup fingerprint alone, and it emits no input event: it isn't
          physical input.

        Pushes reach this display only, ignore quiet hours and still run
        while automation is paused, like every user-initiated action. A
        manually pushed page doesn't change the lineup position, so a step
        from one goes to the page after the one the lineup was on. Every
        outcome, no-ops included, writes a History row under ``source``.

        The display's navigation lock is held from reading its position to
        recording the new one, so a scheduler advance or a press can't land
        in between. ``lock_timeout_s`` / ``settle_max_s`` bound the
        render-lock waits (promoting a warmed frame, the push) and the
        settle, so a caller such as Home Assistant's command worker can't
        block on a stuck render; past them the step reports the renderer
        busy."""
        label = "next" if forward else "previous"
        with navigation_locked(self._deck_nav, [device_id], timeout=NAV_LOCK_TIMEOUT_S) as held:
            if not held:
                return self._step_noop(
                    device_id,
                    source=source,
                    label=label,
                    reason=f"another change to this display is still running after "
                    f"{NAV_LOCK_TIMEOUT_S:.0f}s",
                    error="Display busy, try again.",
                )
            deadlines: dict[str, Any] = {}
            if lock_timeout_s is not None:
                deadlines["lock_timeout_s"] = lock_timeout_s
            if settle_max_s is not None:
                deadlines["settle_max_s"] = settle_max_s
            return self._step_locked(
                device_id=device_id, forward=forward, source=source, deadlines=deadlines
            )

    def _step_locked(
        self, *, device_id: str, forward: bool, source: str, deadlines: dict[str, Any]
    ) -> ButtonHandleResult:
        """:meth:`step` with the display's navigation lock held."""
        button = "right" if forward else "left"
        label = "next" if forward else "previous"
        now = self._clock()
        state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)
        deck = self.following_deck(device_id)
        if deck is not None:
            current = self._deck_current_page(deck, device_id)
            if deck.page(current) is None:
                current = deck.resolved_entry_page_id
            target = self._deck_link_target(deck, current, button)
            if target is None:
                return self._step_noop(
                    device_id,
                    source=source,
                    label=label,
                    reason=f"lineup {deck.id!r} has no page to step to from {current!r}",
                    deck_id=deck.id,
                )
            log.info(
                "%s step: device=%s %s in lineup %s: %s -> %s",
                source,
                device_id,
                label,
                deck.id,
                current,
                target,
            )
            return self._deck_navigate(
                device_id=device_id,
                deck=deck,
                target_page=target,
                trigger_label=button,
                event_id=None,
                state=state,
                origin_extra={"button": label, "deck_id": deck.id},
                source=source,
                remote=True,
                deadlines=deadlines,
            )
        rotation = self._resolve_rotation(device_id)
        if rotation is None:
            return self._step_noop(
                device_id,
                source=source,
                label=label,
                reason="the display follows no lineup or rotation",
            )
        current_step_index, manual = self._effective_step_index(rotation, state)
        ctx = ActionContext(
            device_id=device_id,
            current_step_index=current_step_index,
            rotation_step_count=len(rotation.steps),
            rotation_id=rotation.id,
            **self._page_refs(),
        )
        result = self._dispatch_spec(
            device_id=device_id,
            spec="rotate_next" if forward else "rotate_prev",
            ctx=ctx,
            rotation=rotation,
            state=state,
            now=now,
            current_step_index=current_step_index,
            manual=manual,
            trigger_label=button,
            event_id=None,
            origin=source,
            origin_extra={"button": label},
            record_press=False,
            commit_on_delivery=True,
            push_deadlines=deadlines,
        )
        push = result.push_result
        if self._push_getter() is None:
            return replace(result, pushed_page_id=None, error="push pipeline not ready")
        if result.pushed_page_id is not None and (
            push is None or push.status not in DELIVERED_STATUSES
        ):
            # Nothing reached the panel, so nothing was recorded either.
            error = (push.error or f"push {push.status}") if push is not None else "push failed"
            return replace(result, pushed_page_id=None, error=error)
        return result

    def _step_noop(
        self,
        device_id: str,
        *,
        source: str,
        label: str,
        reason: str,
        deck_id: str | None = None,
        error: str | None = None,
    ) -> ButtonHandleResult:
        """A :meth:`step` with nothing to step (or, with ``error``, one that
        couldn't run): no push, no state change, one ``noop`` History row
        saying why."""
        log.info("%s step: device=%s %s is a no-op: %s", source, device_id, label, reason)
        result = ButtonHandleResult(
            device_id=device_id,
            dedup=False,
            unmapped=False,
            action_spec=None,
            action_description=f"nothing to step: {reason}",
            rotation_id=None,
            step_index=0,
            step_page_id=None,
            step_count=0,
            manual_override=False,
            override_until=None,
            pushed_page_id=None,
            push_result=None,
            error=error,
        )
        extra: dict[str, object] = {"button": label}
        if deck_id is not None:
            extra["deck_id"] = deck_id
        self._emit_history_row(result=result, origin=source, origin_extra=extra, status="noop")
        return result

    def _record_press(
        self, device_id: str, trigger: str, event_id: int | None, now: datetime
    ) -> None:
        """Record a press's dedup fingerprint, and nothing else: patched into
        the stored record so fields other writers own (a Pause set while the
        press was rendering) keep their current values."""
        self._state.patch(
            device_id,
            {"last_button": trigger, "last_button_event_id": event_id, "last_button_at": now},
        )

    def _handle_button(
        self,
        *,
        device_id: str,
        button: str,
        event_id: int | None,
        button_key: str | None = None,
    ) -> ButtonHandleResult:
        now = self._clock()
        rotation = self._resolve_rotation(device_id)
        state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)

        # Dedup: monotonic id wins; fall back to same-button-within-N.
        if self._is_duplicate(state, button=button, event_id=event_id, now=now):
            log.info(
                "button dedup: device=%s button=%s event_id=%s (last=%s)",
                device_id,
                button,
                event_id,
                state.last_button_event_id,
            )
            step_index, manual = self._effective_step_index(rotation, state)
            step_page_id = rotation.steps[step_index].page_id if rotation is not None else None
            result_dedup = ButtonHandleResult(
                device_id=device_id,
                dedup=True,
                unmapped=False,
                action_spec=None,
                action_description="duplicate; ignored",
                rotation_id=rotation.id if rotation is not None else None,
                step_index=step_index,
                step_page_id=step_page_id,
                step_count=len(rotation.steps) if rotation is not None else 0,
                manual_override=manual,
                override_until=state.override_until if manual else None,
                pushed_page_id=None,
                push_result=None,
            )
            self._emit_history_row(
                result=result_dedup,
                origin="button",
                origin_extra={"button": button, "button_event_id": event_id},
                status="deduped",
            )
            return result_dedup

        # Deck navigation intercept: if the device is on a deck and this button
        # is a graph link on its current page, navigate the deck (promoting the
        # pre-warmed frame) and short-circuit. A button that isn't a deck link
        # falls through to the normal rotation / button_map path, so a device
        # can both deck-navigate and keep a "refresh" button.
        deck_target = self._try_deck_button(device_id, button)
        if deck_target is not None:
            return self._deck_navigate(
                device_id=device_id,
                deck=deck_target[0],
                target_page=deck_target[1],
                trigger_label=button,
                event_id=event_id,
                state=state,
                origin_extra={
                    "button": button,
                    "button_event_id": event_id,
                    "deck_id": deck_target[0].id,
                },
            )

        # Resolve action spec through per-device -> global -> default.
        spec = self._resolve_action_spec(device_id, button, button_key)

        current_step_index, _manual = self._effective_step_index(rotation, state)
        ctx = ActionContext(
            device_id=device_id,
            current_step_index=current_step_index,
            rotation_step_count=len(rotation.steps) if rotation is not None else 0,
            rotation_id=rotation.id if rotation is not None else None,
            **self._page_refs(),
        )

        # Unmapped button -> log + no-op, but still record the event
        # for dedup so a retry doesn't accidentally advance later.
        if spec is None:
            log.warning(
                "button unmapped: device=%s button=%s (no per-device or global map)",
                device_id,
                button,
            )
            self._record_press(device_id, button, event_id, now)
            step_page_id = (
                rotation.steps[current_step_index].page_id if rotation is not None else None
            )
            result_unmapped = ButtonHandleResult(
                device_id=device_id,
                dedup=False,
                unmapped=True,
                action_spec=None,
                action_description=f"unmapped button {button!r}",
                rotation_id=rotation.id if rotation is not None else None,
                step_index=current_step_index,
                step_page_id=step_page_id,
                step_count=len(rotation.steps) if rotation is not None else 0,
                manual_override=_manual,
                override_until=state.override_until if _manual else None,
                pushed_page_id=None,
                push_result=None,
            )
            self._emit_history_row(
                result=result_unmapped,
                origin="button",
                origin_extra={"button": button, "button_event_id": event_id},
                status="unmapped",
            )
            return result_unmapped

        # Dispatch. Malformed spec / unknown action -> log + no-op.
        return self._dispatch_spec(
            device_id=device_id,
            spec=spec,
            ctx=ctx,
            rotation=rotation,
            state=state,
            now=now,
            current_step_index=current_step_index,
            manual=_manual,
            trigger_label=button,
            event_id=event_id,
            origin="button",
            origin_extra={"button": button, "button_event_id": event_id},
        )

    # ---- deck navigation ---------------------------------------------

    def _bound_deck(self, device_id: str) -> Deck | None:
        """The enabled deck bound to a device (first when several), or None."""
        if self._decks is None or self._deck_nav is None:
            return None
        decks = self._decks.for_device(device_id)
        return decks[0] if decks else None

    def _deck_current_page(self, deck: Deck, device_id: str) -> str:
        """The page the device is on within ``deck``; its entry page if new."""
        assert self._deck_nav is not None
        return self._deck_nav.current_page(device_id, deck.id) or deck.resolved_entry_page_id

    def _try_deck_button(self, device_id: str, button: str) -> tuple[Deck, str] | None:
        """``(deck, target_page)`` when ``button`` navigates the device's
        current deck page: an explicit graph link, or the default
        ``left``/``right`` = previous/next in deck order (wrapping) when
        the graph is silent. The default keeps a graph-less deck (the
        management-page flow) navigable and mirrors the link table the
        sync manifest ships to cache-capable devices, so server-side and
        device-local navigation agree. None for non-nav buttons (fall
        through to rotation / button map)."""
        deck = self._bound_deck(device_id)
        if deck is None or deck.advance == "timer":
            # A timer-only lineup ("Taps also flip" off) ignores links for
            # navigation; only the cycle moves it.
            return None
        target = self._deck_link_target(deck, self._deck_current_page(deck, device_id), button)
        return (deck, target) if target is not None else None

    @staticmethod
    def _deck_link_target(deck: Deck, current: str, button: str) -> str | None:
        """Where ``button`` goes from ``current`` in ``deck``: the page's
        graph link for it, else (``left`` / ``right`` only) the previous /
        next page in deck order, wrapping. None when neither applies (a
        one-page deck, a page not in the deck, a non-nav button)."""
        target = deck.resolve_button(current, button)
        if target is None and button in ("left", "right"):
            from app.deck_sync import default_neighbours

            neighbours = default_neighbours(deck, current)
            if neighbours is not None:
                target = neighbours[0] if button == "left" else neighbours[1]
        return target

    def _panel_dims(self, device_id: str) -> tuple[int, int] | None:
        """The device's (width, height) in the frame's pixel space, used to
        normalise a touch point against a deck zone. None when unknown."""
        if self._devices is None:
            return None
        device = self._devices.get(device_id)
        if device is None:
            return None
        panel = device.panel or {}
        try:
            w, h = int(panel.get("w") or 0), int(panel.get("h") or 0)
        except (TypeError, ValueError):
            return None
        return (w, h) if w > 0 and h > 0 else None

    def _reconcile_deck_frame(self, device_id: str, frame_digest: str) -> dict[str, Any] | None:
        """When ``frame_digest`` matches a deck-cached render for this
        device, the panel is showing that frame via local (SD) nav:
        promote it into the live slot, record the nav position, and
        return the render info so the caller hit-tests the right
        composition. None when the digest matches nothing we know."""
        if not frame_digest or self._decks is None:
            return None
        deck = self._bound_deck(device_id)
        pusher = self._push_getter()
        if deck is None or pusher is None:
            return None
        render_for = getattr(pusher, "deck_render_for", None)
        promoter = getattr(pusher, "promote_deck_page", None)
        if not (callable(render_for) and callable(promoter)):
            return None
        latest_fn = getattr(pusher, "latest_render_for", None)
        latest = latest_fn(device_id) if callable(latest_fn) else None
        for page in deck.pages:
            info = render_for(device_id, page.page_id)
            if info is not None and str(info.get("digest") or "") == frame_digest:
                # RECENCY GUARD: hit-test against the frame the finger
                # actually touched either way, but only promote it into
                # the live slot when it isn't older than what's pending
                # there; otherwise a tap on a stale frame would silently
                # revert a fresh push awaiting delivery.
                try:
                    older = latest is not None and float(info.get("timestamp") or 0) < float(
                        latest.get("timestamp") or 0
                    )
                except (TypeError, ValueError):
                    older = False
                if not older:
                    promoter(device_id, page.page_id)
                if self._deck_nav is not None:
                    self._deck_nav.set(device_id, deck.id, page.page_id)
                log.info(
                    "touch reconcile: device=%s showing deck frame %s (page=%s, promoted=%s)",
                    device_id,
                    frame_digest,
                    page.page_id,
                    not older,
                )
                return dict(info)
        return None

    def _try_deck_touch(self, device_id: str, stroke: TouchStroke) -> tuple[Deck, str] | None:
        """``(deck, target_page)`` when the tap point lands in a deck zone on
        the device's current deck page, else None (fall through to markup
        touch regions)."""
        deck = self._bound_deck(device_id)
        if deck is None or deck.advance == "timer":
            return None  # timer-only lineup: zones don't navigate
        dims = self._panel_dims(device_id)
        if dims is None:
            return None
        w, h = dims
        target = deck.resolve_zone(
            self._deck_current_page(deck, device_id), stroke.x0 / w, stroke.y0 / h
        )
        return (deck, target) if target is not None else None

    def _deck_navigate(
        self,
        *,
        device_id: str,
        deck: Deck,
        target_page: str,
        trigger_label: str,
        event_id: int | None,
        state: DeviceRotationState,
        origin_extra: dict[str, Any],
        source: str = "deck",
        remote: bool = False,
        deadlines: dict[str, Any] | None = None,
    ) -> ButtonHandleResult:
        """Move the device to ``target_page`` within ``deck``: promote the
        pre-warmed frame when there is one (instant), else render on the fly.
        The nav position moves only when the frame reached the panel (a
        promote, or a push that came back ``sent`` / ``no_change``): after
        a failed, superseded or missing page the panel is still on the old
        one, and the next press must start from it. Dedup state is recorded
        either way. ``source`` labels the push and the history row.

        ``remote`` (a :meth:`step` from outside the panel) leaves the panel's
        dedup fingerprint untouched. Callers hold the device's navigation
        lock, so nothing else moves the panel between the read of its
        position and this commit."""
        pusher = self._push_getter()
        push_result: PushResult | None = None
        deadlines = deadlines or {}
        lock_kw = {k: v for k, v in deadlines.items() if k == "lock_timeout_s"}
        if pusher is not None:
            promoter = getattr(pusher, "promote_deck_page", None)
            # "When requested" (#642): the page is never warmed, and a frame
            # left from before the setting changed must not be served either,
            # so the press always renders.
            on_request = deck.renders_on_request(target_page)
            if (
                not on_request
                and callable(promoter)
                and promoter(
                    device_id, target_page, source=source, extra={"deck_id": deck.id}, **lock_kw
                )
            ):
                # The promote wrote the History row; link the press to it. The
                # press's own ``event_id`` stays as it is: it is the dedup key
                # for a firmware retry of this press.
                row_id_fn = getattr(pusher, "promote_event_id", None)
                row_id = row_id_fn(device_id) if callable(row_id_fn) else None
                if isinstance(row_id, int):
                    push_result = PushResult(status="sent", page_id=target_page, event_id=row_id)
            else:
                # No warmed frame ready, or a page drawn only when requested:
                # render on the fly (the background refresh keeps other decks
                # warm, so for them this is the cold-start / miss path).
                push_result = pusher.push(
                    target_page,
                    device_ids={device_id},
                    respect_quiet_hours=False,
                    source=source,
                    **deadlines,
                )
        delivered = pusher is not None and (
            push_result is None or push_result.status in DELIVERED_STATUSES
        )
        error: str | None = None
        if pusher is None:
            error = "push pipeline not ready"
        elif not delivered and push_result is not None:
            error = push_result.error or f"push {push_result.status}"
        if self._deck_nav is not None and delivered:
            self._deck_nav.set(device_id, deck.id, target_page)
        # Dedup bookkeeping so a retry of the same event doesn't double-navigate.
        # Timed from here, not from the press: a retry sent during a slow
        # render is only handled once that render is done (#857).
        if not remote:
            self._record_press(device_id, trigger_label, event_id, self._clock())
        result = ButtonHandleResult(
            device_id=device_id,
            dedup=False,
            unmapped=False,
            action_spec=f"deck:{deck.id}:{target_page}",
            action_description=f"deck {deck.id!r} -> {target_page}",
            rotation_id=None,
            step_index=0,
            step_page_id=None,
            step_count=0,
            manual_override=False,
            override_until=None,
            pushed_page_id=target_page if delivered else None,
            push_result=push_result,
            error=error,
        )
        self._emit_history_row(
            result=result,
            origin=source,
            origin_extra=origin_extra,
            status="dispatched" if delivered else "failed",
            error=error,
        )
        return result

    def _deck_touch_navigate(
        self, *, device_id: str, deck: Deck, target_page: str, event_id: int | None
    ) -> TouchHandleResult:
        """A deck-zone tap: dedup, navigate, wrap as a touch result."""
        now = self._clock()
        state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)
        if self._is_duplicate(state, button="touch", event_id=event_id, now=now):
            return TouchHandleResult(outcome="deduped", gesture=None, base=self.snapshot(device_id))
        base = self._deck_navigate(
            device_id=device_id,
            deck=deck,
            target_page=target_page,
            trigger_label="touch",
            event_id=event_id,
            state=state,
            origin_extra={"touch_event_id": event_id, "deck_id": deck.id, "target": target_page},
        )
        return TouchHandleResult(
            outcome="dispatched" if base.pushed_page_id is not None else "error",
            gesture="tap",
            base=base,
            action_spec=base.action_spec,
        )

    def handle_touch(
        self,
        *,
        device_id: str,
        stroke: TouchStroke,
        frame_digest: str,
        event_id: int | None = None,
    ) -> TouchHandleResult:
        """Public touch entry point: :meth:`_handle_touch_stroke` plus the
        listener notification (see :meth:`add_listener`)."""
        result = self._handle_touch_stroke(
            device_id=device_id, stroke=stroke, frame_digest=frame_digest, event_id=event_id
        )
        self._emit_touch(device_id, result)
        return result

    def _handle_touch_stroke(
        self,
        *,
        device_id: str,
        stroke: TouchStroke,
        frame_digest: str,
        event_id: int | None = None,
    ) -> TouchHandleResult:
        """Resolve + dispatch a touch stroke (see ``_handle_touch``),
        then speculatively prewarm the rotation's adjacent pages so a
        follow-up tap's synchronous push skips its Playwright capture
        (issue #49 linger). The prewarm runs on a daemon thread after the
        result is computed, so it never adds latency to this wake."""
        # Deck navigation intercept: a tap that lands in a deck zone on the
        # device's current deck page navigates the deck (promoting the warmed
        # frame). Taps outside every zone fall through to the markup touch
        # regions (widget actions) below.
        # Read the position, deliver and record under the display's
        # navigation lock, like a button press.
        with navigation_locked(self._deck_nav, [device_id], timeout=NAV_LOCK_TIMEOUT_S) as held:
            if not held:
                log.warning(
                    "touch: device=%s navigation still busy after %.0fs; going ahead",
                    device_id,
                    NAV_LOCK_TIMEOUT_S,
                )
            deck_touch = self._try_deck_touch(device_id, stroke)
            if deck_touch is not None:
                return self._deck_touch_navigate(
                    device_id=device_id,
                    deck=deck_touch[0],
                    target_page=deck_touch[1],
                    event_id=event_id,
                )
        result = self._handle_touch(
            device_id=device_id,
            stroke=stroke,
            frame_digest=frame_digest,
            event_id=event_id,
        )
        # Any live-session stroke qualifies (even a no_target tap means a
        # user is interacting with the current frame); the guard exits
        # mean there's no current-frame session to speculate for.
        if result.outcome not in ("deduped", "no_frame", "stale"):
            self._spawn_prewarm(device_id)
        return result

    def handle_region_report(
        self,
        *,
        device_id: str,
        region_id: str,
        gesture: str,
        frame_digest: str,
        value: int | None = None,
        event_id: int | None = None,
        stroke: TouchStroke | None = None,
    ) -> TouchHandleResult:
        """Protocol v2 dispatch: the device hit-tested locally and
        reports a manifest region id + gesture instead of coordinates.
        The server validates (the id must mint from the digest's own
        sidecar; the gesture must match the entry it names) and then
        dispatches through the same machinery as a coordinate stroke.
        Guard-chain outcomes mirror ``_handle_touch``: ``deduped`` /
        ``no_frame`` / ``stale`` / ``no_target``."""
        now = self._clock()
        state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)
        diag = stroke or TouchStroke(x0=0, y0=0, x1=0, y1=0)

        if _same_event_id(state, event_id):
            result = TouchHandleResult(
                outcome="deduped", gesture=None, base=self.snapshot(device_id)
            )
            self._emit_touch_row(result, stroke=diag, event_id=event_id)
            return result

        pusher = self._push_getter()
        latest = pusher.latest_render_for(device_id) if pusher is not None else None
        if latest is None:
            result = TouchHandleResult(
                outcome="no_frame", gesture=None, base=self.snapshot(device_id)
            )
            self._emit_touch_row(result, stroke=diag, event_id=event_id)
            return result
        if frame_digest != str(latest.get("digest") or ""):
            reconciled = self._reconcile_deck_frame(device_id, frame_digest)
            if reconciled is not None:
                latest = reconciled
            elif self._layout_unchanged(device_id, frame_digest, latest):
                # Protocol v2 staleness is anchored to LAYOUT, not pixels:
                # the region id fully identifies the action, and the frame
                # the finger touched differs from the live one only in
                # pixels (a clock tick or sensor re-render raced the tap).
                # Dispatch against the current sidecar instead of dropping
                # every tap on a dashboard that re-renders each 30 s.
                log.info(
                    "touch region report: frame %s superseded but layout "
                    "unchanged; dispatching (device=%s id=%s)",
                    frame_digest,
                    device_id,
                    region_id,
                )
            else:
                result = TouchHandleResult(
                    outcome="stale", gesture=None, base=self.snapshot(device_id)
                )
                self._emit_touch_row(result, stroke=diag, event_id=event_id)
                return result

        regions = (
            pusher.touch_regions_for(str(latest.get("composition_digest") or ""))
            if pusher is not None
            else []
        )
        panel = self._device_panel(device_id)
        from app.manifest import resolve_region_action

        resolved = resolve_region_action(regions, region_id, panel)
        if resolved is None or resolved[1] != gesture:
            log.info(
                "touch region report unresolved: device=%s id=%s gesture=%s",
                device_id,
                region_id,
                gesture,
            )
            result = TouchHandleResult(
                outcome="no_target", gesture=gesture, base=self.snapshot(device_id)
            )
            self._emit_touch_row(result, stroke=diag, event_id=event_id)
            return result
        region, _declared_gesture, spec = resolved
        magnitude = 0
        slide_val: int | None = None
        if gesture == "slide":
            slide_val = max(0, min(100, int(value or 0)))
            magnitude = slide_val
            spec = substitute_value(spec, slide_val)
        # Defense in depth: the manifest builder already refuses
        # markup-origin side effects, but the dispatch gate stays.
        if is_side_effecting(spec) and region.get("origin") != "config":
            result = TouchHandleResult(
                outcome="blocked",
                gesture=gesture,
                magnitude=magnitude,
                action_spec=_spec_label(spec),
                base=self.snapshot(device_id),
            )
            self._emit_touch_row(result, stroke=diag, event_id=event_id)
            return result

        origin_extra: dict[str, Any] = {
            "region_id": region_id,
            "touch_event_id": event_id,
            "gesture": gesture,
            "magnitude": magnitude,
            "value": slide_val,
        }
        if isinstance(spec, dict):
            result = self._dispatch_structured(
                device_id=device_id,
                action=spec,
                gesture=gesture,
                magnitude=magnitude,
                value=slide_val,
                stroke=diag,
                event_id=event_id,
                region_box={k: region[k] for k in ("x", "y", "w", "h") if k in region},
                state=state,
                now=now,
            )
            self._spawn_prewarm(device_id)
            return result

        rotation = self._resolve_rotation(device_id)
        current_step_index, manual = self._effective_step_index(rotation, state)
        ctx = ActionContext(
            device_id=device_id,
            current_step_index=current_step_index,
            rotation_step_count=len(rotation.steps) if rotation is not None else 0,
            rotation_id=rotation.id if rotation is not None else None,
            **self._page_refs(),
        )
        base = self._dispatch_spec(
            device_id=device_id,
            spec=spec,
            ctx=ctx,
            rotation=rotation,
            state=state,
            now=now,
            current_step_index=current_step_index,
            manual=manual,
            trigger_label="touch",
            event_id=event_id,
            origin="touch",
            origin_extra=origin_extra,
        )
        if base.action_spec is not None and base.unmapped:
            outcome = "error"
        elif base.pushed_page_id is not None:
            outcome = "dispatched"
        elif base.force_download:
            outcome = "fetched"
        elif spec.startswith("webhook"):
            outcome = "webhook_dispatched"
        else:
            outcome = "noop"
        self._spawn_prewarm(device_id)
        return TouchHandleResult(
            outcome=outcome,
            gesture=gesture,
            magnitude=magnitude,
            action_spec=spec,
            value=slide_val,
            base=base,
        )

    def dispatch_touch_spec(
        self,
        *,
        device_id: str,
        spec: str | dict[str, Any],
        value: int | None = None,
        event_id: int | None = None,
        region_box: dict[str, Any] | None = None,
    ) -> TouchHandleResult:
        """Public touch-v3 entry point: :meth:`_dispatch_touch_spec` plus the
        listener notification (see :meth:`add_listener`)."""
        result = self._dispatch_touch_spec(
            device_id=device_id,
            spec=spec,
            value=value,
            event_id=event_id,
            region_box=region_box,
        )
        self._emit_touch(device_id, result)
        return result

    def _dispatch_touch_spec(
        self,
        *,
        device_id: str,
        spec: str | dict[str, Any],
        value: int | None = None,
        event_id: int | None = None,
        region_box: dict[str, Any] | None = None,
    ) -> TouchHandleResult:
        """Dispatch a resolved touch-v3 primitive action (device-owned touch).

        The firmware hit-tested a primitive locally and reported it; the endpoint
        resolved it to an action spec. This runs that spec through the same
        dispatch machinery as a coordinate touch, with ``{value}`` substitution
        for sliders, but the HA path passes ``reconcile=False``: the device
        already drew its own feedback and dashboard data arrives via the values
        channel, so the old post-action re-render/frame-patch is skipped.
        Primitives are authored in the canvas editor (config origin), so the
        markup-origin side-effect gate does not apply."""
        now = self._clock()
        state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)
        diag = TouchStroke(x0=0, y0=0, x1=0, y1=0)
        if _same_event_id(state, event_id):
            result = TouchHandleResult(
                outcome="deduped", gesture=None, base=self.snapshot(device_id)
            )
            self._emit_touch_row(result, stroke=diag, event_id=event_id)
            return result

        magnitude = int(value) if value is not None else 0
        if value is not None:
            spec = substitute_value(spec, value)

        if isinstance(spec, dict):
            result = self._dispatch_structured(
                device_id=device_id,
                action=spec,
                gesture="tap",
                magnitude=magnitude,
                value=value,
                stroke=diag,
                event_id=event_id,
                region_box=region_box or {},
                state=state,
                now=now,
                reconcile=False,
            )
            self._spawn_prewarm(device_id)
            return result

        rotation = self._resolve_rotation(device_id)
        current_step_index, manual = self._effective_step_index(rotation, state)
        ctx = ActionContext(
            device_id=device_id,
            current_step_index=current_step_index,
            rotation_step_count=len(rotation.steps) if rotation is not None else 0,
            rotation_id=rotation.id if rotation is not None else None,
            **self._page_refs(),
        )
        base = self._dispatch_spec(
            device_id=device_id,
            spec=spec,
            ctx=ctx,
            rotation=rotation,
            state=state,
            now=now,
            current_step_index=current_step_index,
            manual=manual,
            trigger_label="touch",
            event_id=event_id,
            origin="touch",
            origin_extra={"touch_event_id": event_id, "value": value},
        )
        if base.action_spec is not None and base.unmapped:
            outcome = "error"
        elif base.pushed_page_id is not None:
            outcome = "dispatched"
        elif base.force_download:
            outcome = "fetched"
        elif spec.startswith("webhook"):
            outcome = "webhook_dispatched"
        else:
            outcome = "noop"
        self._spawn_prewarm(device_id)
        return TouchHandleResult(
            outcome=outcome,
            gesture="tap",
            magnitude=magnitude,
            action_spec=spec,
            value=value,
            base=base,
        )

    def _spawn_prewarm(self, device_id: str, *, ttl_s: float | None = None) -> None:
        """Fire ``_prewarm_adjacent`` on a daemon thread. Split out so
        tests can run it synchronously."""
        threading.Thread(
            target=self._prewarm_adjacent,
            args=(device_id,),
            kwargs={"ttl_s": ttl_s},
            name="tesserae-touch-prewarm",
            daemon=True,
        ).start()

    def spawn_relay_prewarm(self, device_id: str) -> None:
        """Keep a relay panel's neighbouring rotation steps composed while
        it sleeps, so a relayed button press is answered by a promote
        instead of a cold render.

        A relayed press is store-and-forward: home learns of it on its
        next relay poll (up to ~30 s), then has to render and upload the
        new step before the panel's fixed awake window closes. A cold
        Playwright capture of a widget-heavy page is the part of that
        budget home controls, and the one that loses the race. Called by
        the relay publisher after every frame it uploads, i.e. at each
        rotation fire and after each press, so the warm compositions are
        exactly as fresh as the frame on glass; the TTL is the current
        step's dwell so nothing older than that ever serves. No-op when
        the device is not on a rotation with at least two steps."""
        ttl_s = self._relay_prewarm_ttl_s(device_id)
        if ttl_s is None:
            return
        self._spawn_prewarm(device_id, ttl_s=ttl_s)

    def _relay_prewarm_ttl_s(self, device_id: str) -> float | None:
        """How long a relay prewarm may serve: the current step's dwell
        (the frame on glass is replaced by the scheduler no later than
        that), clamped so a very long dwell never hands a press an
        hours-old composition. None when there is nothing to warm."""
        try:
            rotation = self._resolve_rotation(device_id)
            if rotation is None or len(rotation.steps) < 2:
                return None
            state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)
            step_index, _ = self._effective_step_index(rotation, state)
            dwell_s = float(rotation.step_minutes(step_index) * 60)
        except Exception:
            log.exception("relay prewarm ttl failed for device=%s", device_id)
            return None
        return max(RELAY_PREWARM_MIN_TTL_S, min(RELAY_PREWARM_MAX_TTL_S, dwell_s))

    def _prewarm_adjacent(self, device_id: str, *, ttl_s: float | None = None) -> None:
        """Prewarm the compositions a linger session, or a sleeping relay
        panel's next press, will most likely ask for: the rotation steps
        either side of the device's current step (prev/next targets).
        ``ttl_s`` is forwarded when given so a relay prewarm outlives the
        linger default. Best-effort by design."""
        try:
            pusher = self._push_getter()
            prewarm = getattr(pusher, "prewarm_page", None)
            if not callable(prewarm):
                return
            rotation = self._resolve_rotation(device_id)
            if rotation is None or len(rotation.steps) < 2:
                return
            state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)
            step_index, _ = self._effective_step_index(rotation, state)
            count = len(rotation.steps)
            candidates: list[str] = []
            for offset in (1, -1):
                page_id = rotation.steps[(step_index + offset) % count].page_id
                if page_id and page_id not in candidates:
                    candidates.append(page_id)
            for page_id in candidates:
                if ttl_s is None:
                    prewarm(page_id, device_id=device_id)
                else:
                    prewarm(page_id, device_id=device_id, ttl_s=ttl_s)
        except Exception:
            log.exception("touch prewarm failed for device=%s", device_id)

    def _handle_touch(
        self,
        *,
        device_id: str,
        stroke: TouchStroke,
        frame_digest: str,
        event_id: int | None = None,
    ) -> TouchHandleResult:
        """Resolve a touch stroke against the frame the device is showing
        and dispatch the region's action (issue #49).

        The guard chain, in order:

        * **dedup**: monotonic ``event_id`` shared with the button
          counter (one wake-event counter per device). No time-window
          fallback, two quick intentional taps are legitimate.
        * **no_frame**: nothing rendered for this device yet.
        * **stale**: ``frame_digest`` (the artifact digest the firmware
          holds as its ETag) doesn't match the current frame. The stroke
          landed on content that has since been replaced; drop it, the
          device repaints and the user re-taps on current content.
        * **no_target**: no region handles this gesture. No-op, not an error.

        Coordinates are in the served frame's pixel space (the frame as
        downloaded, before any device-side rotation/mirror). A tap hit-tests
        on its point; a swipe hit-tests on its *start* point and, if that
        doesn't land on a region declaring the swipe direction, falls back to
        the *end* point, so a stroke that starts just outside a small zone
        and moves into it still triggers."""
        now = self._clock()
        state = self._state.get(device_id) or DeviceRotationState(device_id=device_id)

        # Equality-only dedup, same rationale as ``_is_duplicate``: a
        # retry resends the SAME id, while a lower id means the RTC
        # counter restarted on a power cycle or the offline queue is
        # replaying a stroke, both of which must dispatch.
        if _same_event_id(state, event_id):
            log.info(
                "touch dedup: device=%s event_id=%s (last=%s)",
                device_id,
                event_id,
                state.last_button_event_id,
            )
            base = self.snapshot(device_id)
            result = TouchHandleResult(outcome="deduped", gesture=None, base=base)
            self._emit_touch_row(result, stroke=stroke, event_id=event_id)
            return result

        pusher = self._push_getter()
        latest = pusher.latest_render_for(device_id) if pusher is not None else None
        if latest is None:
            result = TouchHandleResult(
                outcome="no_frame", gesture=None, base=self.snapshot(device_id)
            )
            self._emit_touch_row(result, stroke=stroke, event_id=event_id)
            return result
        if frame_digest != str(latest.get("digest") or ""):
            # Deck local nav (SD cache): the device may legitimately be
            # showing a deck-cached frame the server never served via
            # /frame. If the echoed digest matches one, that frame IS
            # current: promote it into the live slot (aligning ETag
            # polling and future strokes) and hit-test against it,
            # instead of dropping the user's tap as stale.
            reconciled = self._reconcile_deck_frame(device_id, frame_digest)
            if reconciled is not None:
                latest = reconciled
            else:
                log.info(
                    "touch stale: device=%s stroke_digest=%s current=%s",
                    device_id,
                    frame_digest,
                    latest.get("digest"),
                )
                result = TouchHandleResult(
                    outcome="stale", gesture=None, base=self.snapshot(device_id)
                )
                self._emit_touch_row(result, stroke=stroke, event_id=event_id)
                return result

        gesture, magnitude = classify_stroke(stroke.x0, stroke.y0, stroke.x1, stroke.y1)
        regions = (
            pusher.touch_regions_for(str(latest.get("composition_digest") or ""))
            if pusher is not None
            else []
        )
        region = hit_test(regions, stroke.x0, stroke.y0)
        # Swipe forgiveness (issue #49): a swipe often starts a hair outside a
        # small zone and moves into it (or the firmware's first sample lands
        # just outside the box). If the start point didn't land on a region
        # that declares this swipe direction, retry at the END point so the
        # stroke still triggers. Taps keep strict start-point hit-testing, and
        # sliders (which you press ON) are unaffected: this only rescues a
        # swipe onto a region that explicitly handles that direction.
        if gesture.startswith("swipe_") and not _handles_swipe(region, gesture):
            end_region = hit_test(regions, stroke.x1, stroke.y1)
            if _handles_swipe(end_region, gesture):
                region = end_region
        spec: str | dict[str, Any] | None = None
        slide_val: int | None = None
        if region is not None:
            slide = slide_declaration(region)
            if slide is not None:
                # A slider region absorbs every gesture: the stroke's end
                # point (== start point for a tap) sets an absolute 0-100
                # value along the axis, substituted into the action as
                # ``{value}``. Press-drag-lift to a level, or tap the bar
                # where you want it.
                gesture = "slide"
                slide_val = slide_value(region, str(slide["axis"]), stroke.x1, stroke.y1)
                magnitude = slide_val
                spec = substitute_value(slide["action"], slide_val)
            else:
                spec = resolve_gesture_action(region, gesture)
        if spec is None:
            log.info(
                "touch no target: device=%s stroke=%s gesture=%s regions=%d",
                device_id,
                stroke.to_log(),
                gesture,
                len(regions),
            )
            result = TouchHandleResult(
                outcome="no_target",
                gesture=gesture,
                magnitude=magnitude,
                base=self.snapshot(device_id),
            )
            self._emit_touch_row(result, stroke=stroke, event_id=event_id)
            return result

        # Provenance gate (issue #49 phase 2): side-effecting actions
        # (webhook / ha) fire only when the region's action came from
        # validated config (editor / MCP fields, a code element's named
        # actions map), never from raw widget markup, so a third-party
        # widget can't aim a webhook by annotating its own HTML.
        if region is not None and is_side_effecting(spec) and region.get("origin") != "config":
            log.warning(
                "touch action blocked (markup origin): device=%s spec=%s",
                device_id,
                spec,
            )
            result = TouchHandleResult(
                outcome="blocked",
                gesture=gesture,
                magnitude=magnitude,
                action_spec=_spec_label(spec),
                base=self.snapshot(device_id),
            )
            self._emit_touch_row(result, stroke=stroke, event_id=event_id)
            return result

        region_box: dict[str, Any] | None = (
            {k: region[k] for k in ("x", "y", "w", "h") if k in region}
            if region is not None
            else None
        )

        # Structured (dict) actions: currently the Home Assistant service
        # call. Fired synchronously (the wake's response reports the
        # outcome); the repaint that shows the new HA state happens via
        # the debounced background reconcile, never inside this wake.
        if isinstance(spec, dict):
            return self._dispatch_structured(
                device_id=device_id,
                action=spec,
                gesture=gesture,
                magnitude=magnitude,
                value=slide_val,
                stroke=stroke,
                event_id=event_id,
                region_box=region_box,
                state=state,
                now=now,
            )

        rotation = self._resolve_rotation(device_id)
        current_step_index, manual = self._effective_step_index(rotation, state)
        ctx = ActionContext(
            device_id=device_id,
            current_step_index=current_step_index,
            rotation_step_count=len(rotation.steps) if rotation is not None else 0,
            rotation_id=rotation.id if rotation is not None else None,
            **self._page_refs(),
        )
        base = self._dispatch_spec(
            device_id=device_id,
            spec=spec,
            ctx=ctx,
            rotation=rotation,
            state=state,
            now=now,
            current_step_index=current_step_index,
            manual=manual,
            trigger_label="touch",
            event_id=event_id,
            origin="touch",
            origin_extra={
                "touch": stroke.to_log(),
                "touch_event_id": event_id,
                "gesture": gesture,
                "magnitude": magnitude,
                "value": slide_val,
                "region": region_box,
            },
        )
        if base.action_spec is not None and base.unmapped:
            outcome = "error"
        elif base.pushed_page_id is not None:
            outcome = "dispatched"
        elif base.force_download:
            outcome = "fetched"
        elif spec.startswith("webhook"):
            outcome = "webhook_dispatched"
        else:
            outcome = "noop"
        # ``_dispatch_spec`` already emitted the history row.
        return TouchHandleResult(
            outcome=outcome,
            gesture=gesture,
            magnitude=magnitude,
            action_spec=spec,
            value=slide_val,
            base=base,
        )

    def _dispatch_structured(
        self,
        *,
        device_id: str,
        action: dict[str, Any],
        gesture: str,
        magnitude: int,
        value: int | None,
        stroke: TouchStroke,
        event_id: int | None,
        region_box: dict[str, Any] | None,
        state: DeviceRotationState,
        now: datetime,
        reconcile: bool = True,
    ) -> TouchHandleResult:
        """Dispatch a structured (dict) touch action. Currently the Home
        Assistant service call: ``{"action": "ha", "domain", "service",
        "data"}``. The call itself is synchronous (this wake's response
        reports dispatched vs failed); the repaint showing the new HA
        state is handed to the debounced background reconcile so the
        wake returns immediately and the digitizer stays live."""
        label = _spec_label(action)
        name = str(action.get("action") or "")
        outcome = "error"
        error: str | None = None
        pushed_page_id: str | None = None
        if name != "ha":
            error = f"unknown structured action {name!r}"
            log.warning("touch structured action unsupported: device=%s %s", device_id, label)
        else:
            domain = str(action.get("domain") or "").strip()
            service = str(action.get("service") or "").strip()
            raw_data = action.get("data")
            data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
            if not domain or not service:
                error = "ha action needs 'domain' and 'service'"
            else:
                try:
                    changed = self._call_ha(domain, service, data)
                    outcome = "ha_dispatched"
                    n_changed = len(changed) if isinstance(changed, list) else None
                    entity = data.get("entity_id")
                    # HA echoes the states that changed DURING the call. An
                    # empty list means either an entity id that matches
                    # nothing, or an integration that reports its new state a
                    # moment later (cloud plugs do), so it is a hint, not a
                    # verdict: one info line either way.
                    log.info(
                        "touch ha call: device=%s %s.%s entity=%s changed=%s%s",
                        device_id,
                        domain,
                        service,
                        entity,
                        "?" if n_changed is None else n_changed,
                        " (no immediate state change: the integration may report it "
                        "later, or the entity id matches nothing)"
                        if n_changed == 0
                        else "",
                    )
                except Exception as exc:
                    outcome = "ha_failed"
                    error = f"{type(exc).__name__}: {exc}"
                    log.warning(
                        "touch ha call failed: device=%s %s.%s: %s",
                        device_id,
                        domain,
                        service,
                        exc,
                    )
        # Record the wake fingerprint for event-id dedup, same as the
        # string path does inside _dispatch_spec.
        self._record_press(device_id, "touch", event_id, now)
        push_result: PushResult | None = None
        if outcome == "ha_dispatched" and reconcile:
            # Catch the panel up with the new HA state OFF this wake: a
            # debounced background reconcile re-renders whatever the
            # device is showing (rotation step, deck page, or the last
            # directly-pushed page) and delivers the change either as
            # partial-refresh patch rects (overlay schema >= 2) or as a
            # normal push. The old synchronous re-push blocked the wake
            # for the full render + download + e-ink flash, locking
            # touch for ~10 s per action on the big panels.
            self._schedule_ha_reconcile(device_id)
        snapshot = self.snapshot(device_id)
        base = ButtonHandleResult(
            device_id=device_id,
            dedup=False,
            unmapped=False,
            action_spec=label,
            action_description=(
                f"ha: {action.get('domain')}.{action.get('service')}" if name == "ha" else label
            ),
            rotation_id=snapshot.rotation_id,
            step_index=snapshot.step_index,
            step_page_id=snapshot.step_page_id,
            step_count=snapshot.step_count,
            manual_override=snapshot.manual_override,
            override_until=snapshot.override_until,
            pushed_page_id=pushed_page_id,
            push_result=push_result,
        )
        result = TouchHandleResult(
            outcome=outcome,
            gesture=gesture,
            magnitude=magnitude,
            action_spec=label,
            value=value,
            base=base,
        )
        self._emit_history_row(
            result=base,
            origin="touch",
            origin_extra={
                "touch": stroke.to_log(),
                "touch_event_id": event_id,
                "gesture": gesture,
                "magnitude": magnitude,
                "value": value,
                "region": region_box,
            },
            status=outcome,
            error=error,
        )
        return result

    def _call_ha(self, domain: str, service: str, data: dict[str, Any]) -> Any:
        """Fire a Home Assistant service call through the ha_core plugin
        (shared base URL / token / TLS policy) and return what it echoes
        back (the changed-state list). Split out so tests can stub the HA
        transport without an app context."""
        from flask import current_app

        registry = current_app.config.get("PLUGIN_REGISTRY")
        plugin = registry.get("ha_core") if registry is not None else None
        mod = getattr(plugin, "server_module", None) if plugin is not None else None
        if mod is None or not hasattr(mod, "call_service"):
            raise RuntimeError("ha_core plugin unavailable")
        # Plain service call (no ``return_response``): an actuator like
        # light.turn_on doesn't support returning a payload, and HA 400s the
        # request if asked to. call_service_with_response is only for the
        # read-style services that do (todo.get_items et al).
        return mod.call_service(domain, service, data=data, timeout=int(self._ha_timeout_seconds()))

    def _ha_timeout_seconds(self) -> float:
        try:
            value = self._settings.get_section("app").get("touch_ha_timeout_s")
        except Exception:
            value = None
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
        return _HA_TIMEOUT_SECONDS

    # ---- post-action reconcile ---------------------------------------

    def _schedule_ha_reconcile(self, device_id: str) -> None:
        """Note an HA action and make sure a reconcile worker is
        draining this device. Every call re-arms the debounce window, so
        a burst of taps produces one render after the burst ends."""
        self._schedule_reconcile(device_id)

    def _schedule_reconcile(self, device_id: str, *, min_delay_s: float = 0.0) -> None:
        """Arm (or re-arm) the debounced reconcile for ``device_id``.

        ``min_delay_s`` raises the floor on how long to wait after the
        last action before rendering, for callers that have to outwait an
        external system rather than just coalesce a tap burst. The floor
        is a max, not a replacement: a burst mixing an HA tap and a
        ``webhook_refresh`` waits for the longer of the two.
        """
        with self._reconcile_lock:
            already_running = device_id in self._reconcile_last
            self._reconcile_last[device_id] = time.monotonic()
            if min_delay_s > 0:
                self._reconcile_min_delay[device_id] = max(
                    self._reconcile_min_delay.get(device_id, 0.0), min_delay_s
                )
        if not already_running:
            self._spawn_reconcile(device_id)

    def _spawn_reconcile(self, device_id: str) -> None:
        """Fire ``_reconcile_worker`` on a daemon thread. Split out so
        tests can run it synchronously (same seam as ``_spawn_prewarm``)."""
        threading.Thread(
            target=self._reconcile_worker,
            args=(device_id,),
            name="tesserae-touch-reconcile",
            daemon=True,
        ).start()

    def _reconcile_worker(self, device_id: str) -> None:
        """Debounce loop: wait until the device has been quiet for the
        debounce window, reconcile once, and re-run if more actions
        arrived while rendering. Exits (dropping the pending key) only
        when a reconcile completes with no newer action recorded."""
        try:
            while True:
                debounce = self._reconcile_debounce_seconds(device_id)
                with self._reconcile_lock:
                    debounce = max(debounce, self._reconcile_min_delay.get(device_id, 0.0))
                while True:
                    with self._reconcile_lock:
                        last = self._reconcile_last.get(device_id, 0.0)
                    remaining = last + debounce - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(remaining)
                self._run_reconcile(device_id)
                with self._reconcile_lock:
                    if self._reconcile_last.get(device_id, last) == last:
                        self._reconcile_last.pop(device_id, None)
                        self._reconcile_min_delay.pop(device_id, None)
                        return
        except Exception:
            log.exception("touch reconcile worker failed: device=%s", device_id)
            with self._reconcile_lock:
                self._reconcile_last.pop(device_id, None)
                self._reconcile_min_delay.pop(device_id, None)

    def _run_reconcile(self, device_id: str) -> None:
        """One reconcile pass: re-render the page the device is showing
        and deliver the difference. Patch-capable devices (overlay
        schema >= 2) get partial-refresh rects staged for their next
        ``/frame/data`` poll; everything else gets a normal async push
        (full frame on the next poll / publish)."""
        pusher = self._push_getter()
        if pusher is None:
            return
        page_id = self._reconcile_page_id(device_id)
        if page_id is None:
            log.info(
                "touch reconcile: no page resolved for device=%s (no rotation, "
                "deck, or last-pushed page); frame left as-is",
                device_id,
            )
            return
        if self._patch_capable(device_id):
            reconcile = getattr(pusher, "reconcile_via_patches", None)
            if callable(reconcile):
                outcome = reconcile(device_id, page_id, panel=self._device_panel(device_id))
                log.info(
                    "touch reconcile: device=%s page=%s outcome=%s",
                    device_id,
                    page_id,
                    outcome,
                )
                if outcome != "failed":
                    return
        try:
            pusher.push(
                page_id,
                device_ids={device_id},
                respect_quiet_hours=False,
                source="touch",
            )
        except Exception:
            log.exception("touch reconcile push failed: device=%s page=%s", device_id, page_id)

    def _reconcile_page_id(self, device_id: str) -> str | None:
        """The page the device is showing right now: the page of its live
        frame first, else its rotation's current step, else its deck's
        current page. None when nothing resolves (image push, no frame
        yet); the periodic schedule catches those up.

        The live frame wins because it is the only record every path
        that changes the panel writes through (scheduler advances, deck
        promotions, ``page:`` shortcuts, device-reported deck paints),
        and because the patch reconcile diffs against exactly that frame.
        The deck nav record can lag it: a touch ``page:`` shortcut or a
        device-local bundle nav moves the panel without moving the
        record, and reconciling from the record then paints the stale
        deck page over whatever the person is actually looking at."""
        pusher = self._push_getter()
        latest_fn = getattr(pusher, "latest_render_for", None) if pusher is not None else None
        latest = latest_fn(device_id) if callable(latest_fn) else None
        candidate = latest.get("page_id") if isinstance(latest, dict) else None
        if isinstance(candidate, str) and candidate:
            return candidate
        rotation = self._resolve_rotation(device_id)
        if rotation is not None and rotation.steps:
            state = self._state.get(device_id)
            step_index, _ = self._effective_step_index(rotation, state)
            page_id = rotation.steps[step_index].page_id
            if page_id:
                return page_id
        deck = self._bound_deck(device_id)
        if deck is not None:
            deck_page = self._deck_current_page(deck, device_id)
            if deck_page:
                return deck_page
        return None

    def _note_deck_position(self, device_id: str, page_id: str) -> None:
        """Record ``page_id`` as the device's deck position when it belongs
        to the device's bound deck. A touch / button ``page:`` shortcut
        that lands on a deck page is a navigation as far as the panel is
        concerned, so the nav record (home-timeout idle clock, the
        Lineups UI, the background refresh's idea of what is on glass)
        has to follow it."""
        if self._deck_nav is None:
            return
        deck = self._bound_deck(device_id)
        if deck is None or page_id not in {p.page_id for p in deck.pages}:
            return
        self._deck_nav.set(device_id, deck.id, page_id)

    def _layout_unchanged(
        self, device_id: str, reported_digest: str, latest: dict[str, Any]
    ) -> bool:
        """True when the frame a region report names renders the same
        interaction layout as the live frame: identical composition, or
        (composition differs, e.g. a value's text width shifted) an
        identical untrimmed region-id set. The digest lineage comes from
        the push manager's last ~10 retired frames; an unresolvable
        digest is genuinely stale."""
        pusher = self._push_getter()
        comp_fn = getattr(pusher, "composition_for_digest", None) if pusher is not None else None
        old_comp = comp_fn(device_id, reported_digest) if callable(comp_fn) else None
        cur_comp = str(latest.get("composition_digest") or "")
        if not old_comp or not cur_comp:
            return False
        if old_comp == cur_comp:
            return True
        regions_fn = getattr(pusher, "touch_regions_for", None)
        if not callable(regions_fn):
            return False
        from app.manifest import region_ids_for

        panel = self._device_panel(device_id)
        old_ids = region_ids_for(regions_fn(old_comp), panel)
        cur_ids = region_ids_for(regions_fn(cur_comp), panel)
        return old_ids is not None and bool(old_ids) and old_ids == cur_ids

    def _device_panel(self, device_id: str) -> dict[str, Any]:
        """The device's panel block (composition + native dims), the
        transform inputs the patch diff needs. Empty when unknown."""
        if self._devices is None:
            return {}
        device = self._devices.get(device_id)
        panel = getattr(device, "panel", None) if device is not None else None
        return dict(panel) if isinstance(panel, dict) else {}

    def _patch_capable(self, device_id: str) -> bool:
        """True when the device's sticky heartbeat capability advertises
        overlay schema >= 2 OR protocol v2 (fb-rect patch application is
        part of both contracts, and a v2 firmware need not keep sending
        the v1 overlay advert)."""
        if self._device_status is None:
            return False
        try:
            status = (self._device_status() or {}).get(device_id)
        except Exception:
            return False
        if not isinstance(status, dict):
            return False
        cap = status.get("overlay")
        schema = cap.get("schema") if isinstance(cap, dict) else None
        if isinstance(schema, int) and not isinstance(schema, bool) and schema >= 2:
            return True
        proto = status.get("proto")
        v = proto.get("v") if isinstance(proto, dict) else None
        return isinstance(v, int) and not isinstance(v, bool) and v >= 2

    def _reconcile_debounce_seconds(self, device_id: str) -> float:
        if self._patch_capable(device_id):
            key, default = "touch_patch_debounce_s", _PATCH_DEBOUNCE_SECONDS
        else:
            key, default = "touch_repush_debounce_s", _REPUSH_DEBOUNCE_SECONDS
        try:
            value = self._settings.get_section("app").get(key)
        except Exception:
            value = None
        if isinstance(value, (int, float)) and value >= 0:
            return float(value)
        return default

    def _book_room(self, device_id: str, room_id: str) -> None:
        """Write the booking, then arm the same delayed reconcile a
        webhook booking uses so the panel shows the room it just took."""
        from flask import current_app

        try:
            from app import rooms as rooms_service

            store = current_app.config.get("ROOM_STORE")
            room = store.get(room_id) if store is not None else None
            if room is None:
                log.warning("room_book: no such room %r (device=%s)", room_id, device_id)
                return
            if not room.books_by_caldav:
                log.warning("room_book: %r does not have calendar booking on", room_id)
                return
            registry = current_app.config.get("PLUGIN_REGISTRY")
            core = registry.get("calendar_core") if registry is not None else None
            if core is None or core.server_module is None:
                log.warning("room_book: calendar_core is not installed")
                return
            url = rooms_service.book_now(room, core=core)
            log.info("room_book: booked %s for device=%s (%s)", room_id, device_id, url)
        except Exception:
            # A failed booking must not break the wake; the panel simply
            # repaints unchanged, which is the truthful outcome.
            log.exception("room_book: booking failed for %r (device=%s)", room_id, device_id)
            return
        self._schedule_reconcile(device_id, min_delay_s=self._webhook_refresh_delay_seconds())

    def _webhook_refresh_delay_seconds(self) -> float:
        """How long ``webhook_refresh`` waits before reconciling, so the
        receiver has time to commit the change the dashboard reads."""
        try:
            value = self._settings.get_section("app").get("button_webhook_refresh_delay_s")
        except Exception:
            value = None
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return float(value)
        return _WEBHOOK_REFRESH_DELAY_SECONDS

    def _dispatch_spec(
        self,
        *,
        device_id: str,
        spec: str,
        ctx: ActionContext,
        rotation: Rotation | None,
        state: DeviceRotationState,
        now: datetime,
        current_step_index: int,
        manual: bool,
        trigger_label: str,
        event_id: int | None,
        origin: str,
        origin_extra: dict[str, object],
        record_press: bool = True,
        commit_on_delivery: bool = False,
        push_deadlines: dict[str, Any] | None = None,
    ) -> ButtonHandleResult:
        """Shared dispatch tail for button presses and touch strokes:
        run the action, persist rotation state, push the resolved page
        so the same wake's frame reflects the new state, fire webhooks
        async, and emit the history row. ``origin`` is the event-log
        source (``button`` / ``touch``, or ``home_assistant`` for a
        remote :meth:`step`); ``origin_extra`` carries the
        origin-specific fields for the history row and webhook payload.
        ``record_press=False`` keeps the panel's dedup fingerprint
        (``last_button*``) as it was, for actions that didn't come from
        the panel. ``commit_on_delivery`` (a remote :meth:`step`) records
        the new rotation position only once its page has reached the
        panel; a press records it up front so the next wake catches up."""
        press_fields: dict[str, Any] = (
            {
                "last_button": trigger_label,
                "last_button_event_id": event_id,
                "last_button_at": now,
            }
            if record_press
            else {}
        )
        try:
            result: ActionResult = dispatch(spec, ctx)
        except ButtonActionError as exc:
            log.warning(
                "%s action error: device=%s trigger=%s spec=%s: %s",
                origin,
                device_id,
                trigger_label,
                spec,
                exc,
            )
            if record_press:
                self._record_press(device_id, trigger_label, event_id, now)
            step_page_id = (
                rotation.steps[current_step_index].page_id if rotation is not None else None
            )
            result_error = ButtonHandleResult(
                device_id=device_id,
                dedup=False,
                unmapped=True,
                action_spec=spec,
                action_description=f"error: {exc}",
                rotation_id=rotation.id if rotation is not None else None,
                step_index=current_step_index,
                step_page_id=step_page_id,
                step_count=len(rotation.steps) if rotation is not None else 0,
                manual_override=manual,
                override_until=state.override_until if manual else None,
                pushed_page_id=None,
                push_result=None,
            )
            self._emit_history_row(
                result=result_error,
                origin=origin,
                origin_extra=origin_extra,
                status="error",
                error=str(exc),
            )
            return result_error

        # Compute override_until only if the action actually changed
        # the rotation position (or was a rotation-manipulating action
        # in general). page:<id> shortcuts don't set an override; the
        # scheduler resumes on the next timer wake.
        # Only Next / Previous skip. An explicit ``step:<n>`` goes where it
        # was told, whatever that step's conditions say.
        action_name = str(spec).split(":", 1)[0].strip()
        direction = {"rotate_next": 1, "rotate_prev": -1}.get(action_name)
        if rotation is not None and result.target_page_id is None and direction is not None:
            landed = self._skip_failing_steps(
                rotation, current_step_index, result.new_step_index, direction
            )
            if landed != result.new_step_index:
                # Say where the press landed, so History doesn't name the
                # step it skipped.
                described = (
                    f"{action_name} no-op (no other step's conditions pass)"
                    if landed == current_step_index
                    else f"{action_name} -> step {landed} "
                    f"(skipped step {result.new_step_index}, conditions fail)"
                )
                result = replace(result, new_step_index=landed, description=described)
        rotation_changed = rotation is not None and result.new_step_index != current_step_index
        wants_hold = (
            rotation is not None
            and result.target_page_id is None
            and (rotation_changed or result.force_refresh)
        )
        override_until = (
            self._compute_hold_until(rotation, now, origin=origin, step_index=result.new_step_index)
            if wants_hold
            else state.override_until
        )

        # Only the fields this press owns are written (position, its own
        # hold when it took one, the dedup fingerprint unless the action
        # didn't come from the panel), patched into the record as stored
        # now, so a Pause set from Home Assistant while the press was
        # rendering survives it. A remote step commits them once its page
        # has reached the panel.
        position_fields: dict[str, Any] = {
            "rotation_id": rotation.id if rotation is not None else None,
            "step_index": result.new_step_index if rotation is not None else state.step_index,
            **press_fields,
        }
        if wants_hold:
            position_fields["override_until"] = override_until
        new_state = state.model_copy(update=position_fields)
        if not commit_on_delivery:
            self._state.patch(device_id, position_fields)

        # Push the resolved page so the returned frame reflects the
        # new state on this same wake. If we can't push (missing
        # PushManager, quiet hours, lock contention), leave the state
        # updated so the next timer wake catches up.
        # Resolve the action name once; the refresh fallback below and the
        # webhook dispatch further down both need it.
        try:
            action_name, action_arg = parse_action_spec(spec)
        except ButtonActionError:
            action_name, action_arg = ("", None)

        pushed_page_id: str | None = None
        push_result: PushResult | None = None
        pusher = self._push_getter()
        if pusher is not None:
            if result.target_page_id is not None:
                pushed_page_id = result.target_page_id
            elif rotation is not None and (rotation_changed or result.force_refresh):
                pushed_page_id = rotation.steps[result.new_step_index].page_id
            elif action_name == "refresh" and result.force_refresh:
                # No rotation, deck, or target page drove this wake. Honour a
                # bare refresh by re-rendering whatever dashboard is currently
                # on the device (issue #146): the authoritative "what's on the
                # glass" is the page whose frame we last pushed here.
                latest_for = getattr(pusher, "latest_render_for", None)
                rec = latest_for(device_id) if callable(latest_for) else None
                candidate = rec.get("page_id") if isinstance(rec, dict) else None
                if isinstance(candidate, str) and candidate:
                    pushed_page_id = candidate
            if pushed_page_id is not None:
                try:
                    push_result = pusher.push(
                        pushed_page_id,
                        device_ids={device_id},
                        respect_quiet_hours=False,
                        source=origin,
                        **(push_deadlines or {}),
                    )
                    if push_result.status in DELIVERED_STATUSES:
                        if commit_on_delivery:
                            self._state.patch(device_id, position_fields)
                        self._note_deck_position(device_id, pushed_page_id)
                except Exception:
                    log.exception(
                        "%s push failed: device=%s page=%s spec=%s",
                        origin,
                        device_id,
                        pushed_page_id,
                        spec,
                    )

        # webhook:<url> action: fire a POST asynchronously so /frame
        # doesn't block on external endpoints. ``dispatch`` has already
        # validated the URL shape (http(s), non-empty), so we just
        # extract the arg and hand it off to the daemon thread.
        if action_name in _WEBHOOK_ACTIONS and action_arg:
            payload: dict[str, object] = {
                "device_id": device_id,
                **origin_extra,
                "action_spec": spec,
                "timestamp": now.isoformat(),
                "rotation_id": rotation.id if rotation is not None else None,
                "step_index": new_state.step_index if rotation is not None else None,
                "step_page_id": (
                    rotation.steps[new_state.step_index].page_id if rotation is not None else None
                ),
            }
            self._fire_webhook_async(action_arg, payload)
            if action_name == "webhook_refresh":
                # #242: catch the panel up with whatever the webhook
                # changed, off this wake. Delayed rather than immediate,
                # because the POST is fire-and-forget and rendering now
                # would likely read pre-action state.
                self._schedule_reconcile(
                    device_id, min_delay_s=self._webhook_refresh_delay_seconds()
                )

        # room_book:<id> books the room in its own calendar (#90). Run
        # inline rather than on a daemon thread: a booking that silently
        # failed would leave someone standing at a panel that said it
        # worked, so the outcome belongs in this wake's history row.
        if action_name == "room_book" and action_arg:
            self._book_room(device_id, action_arg.strip())

        if origin == "button":
            # Resends queue up behind a slow render or booking, so the no-id
            # dedup window starts now, not at the press (#857). Not for touch:
            # a region tap has no time window, but shares its label with
            # deck-zone taps, which do. Skipped when something else was
            # recorded meanwhile.
            self._state.patch(
                device_id,
                {"last_button_at": self._clock()},
                expect={"last_button": trigger_label, "last_button_event_id": event_id},
            )

        # ``fetch_latest`` serves an artefact that already exists, so there is
        # no PushResult carrying the composition thumbnail. Snapshot the
        # current composition digest into the button event instead. The event's
        # top-level ``digest`` deliberately stays None: History treats that as
        # the resend contract, while this value is preview-only.
        preview_composition_digest: str | None = None
        if result.force_download and pusher is not None:
            latest_render_for = getattr(pusher, "latest_render_for", None)
            if callable(latest_render_for):
                latest = latest_render_for(device_id)
                if isinstance(latest, dict):
                    candidate = latest.get("composition_digest")
                    if isinstance(candidate, str) and candidate:
                        preview_composition_digest = candidate

        step_page_id = (
            rotation.steps[result.new_step_index].page_id if rotation is not None else None
        )
        log.info(
            "%s event: device=%s trigger=%s spec=%s -> step=%d page=%s%s",
            origin,
            device_id,
            trigger_label,
            spec,
            result.new_step_index if rotation is not None else -1,
            step_page_id,
            f" (target={result.target_page_id})" if result.target_page_id else "",
        )
        result_ok = ButtonHandleResult(
            device_id=device_id,
            dedup=False,
            unmapped=False,
            action_spec=spec,
            action_description=result.description,
            rotation_id=rotation.id if rotation is not None else None,
            step_index=new_state.step_index,
            step_page_id=step_page_id,
            step_count=len(rotation.steps) if rotation is not None else 0,
            manual_override=override_until is not None and override_until > now,
            override_until=override_until,
            pushed_page_id=pushed_page_id,
            push_result=push_result,
            force_download=result.force_download,
            hold_frame=(
                action_name in _WEBHOOK_ACTIONS
                and pushed_page_id is None
                and not result.force_download
            ),
        )
        # Status distinguishes the outcomes admins care about: an actual
        # push, a fire-and-forget webhook (no push), or a rotate/refresh
        # that resolved to "nothing to do" (rare edge case, but worth
        # showing so the user sees the press wasn't lost).
        if action_name in _WEBHOOK_ACTIONS:
            status = "webhook_dispatched"
        elif result.force_download:
            status = "fetched"
        elif pushed_page_id is not None:
            status = "dispatched"
        else:
            status = "noop"
        self._emit_history_row(
            result=result_ok,
            origin=origin,
            origin_extra=origin_extra,
            status=status,
            composition_digest=preview_composition_digest,
        )
        return result_ok

    # ---- internals ---------------------------------------------------

    def _emit_history_row(
        self,
        *,
        result: ButtonHandleResult,
        origin: str,
        origin_extra: dict[str, object],
        status: str,
        error: str | None = None,
        composition_digest: str | None = None,
    ) -> None:
        """Append a row to the event log so the History page has the
        button / touch feed as a first-class surface. Non-fatal on
        absence: constructed without an event log (tests, offline
        paths) skips silently. The push that some actions trigger
        already logs its own row via ``PushManager``; this row is the
        "user pressed / tapped" event alongside that "server pushed the
        page" event, so a busy device produces two rows per
        state-changing wake. Non-push branches (fetch, dedup, unmapped,
        error, webhook, noop) get one row that captures the whole outcome.

        Button rows use ``type="push"`` so the existing ``/history``
        route (which filters on that type) picks them up. Touch rows use
        ``type="touch"`` (issue #49) so they get their own category +
        chip on the Events page, carrying the full stroke / gesture /
        region / action payload for diagnostics, including the misses
        (no_target / stale / blocked), which are the ones worth seeing.
        ``digest`` is None so the row's Resend button stays disabled.
        ``fetch_latest`` may carry a preview-only ``composition_digest`` in
        ``extra`` so History can render the exact existing frame without
        changing that resend contract. ``origin`` becomes the row's source
        (``button`` / ``touch``); ``origin_extra`` carries the origin-specific
        fields (button name vs stroke + gesture). ``push_event_id`` links the
        press row to the push row its action logged (the push completes before
        this row is written, so the id is already known); the History page
        folds the pair into one display row. None when the press produced no
        push (warm promote, dedup, unmapped, fetch, webhook)."""
        if self._event_log is None:
            return
        try:
            self._event_log.record(
                type="touch" if origin == "touch" else "push",
                source=origin,
                target=result.device_id,
                status=status,
                digest=None,
                error=error,
                duration_s=0.0,
                extra={
                    **origin_extra,
                    "device_ids": [result.device_id],
                    "action_spec": result.action_spec,
                    "action_description": result.action_description,
                    "rotation_id": result.rotation_id,
                    "step_index": result.step_index if result.rotation_id else None,
                    "step_page_id": result.step_page_id,
                    "pushed_page_id": result.pushed_page_id,
                    "manual_override": result.manual_override,
                    "push_event_id": getattr(result.push_result, "event_id", None),
                    **(
                        {"composition_digest": composition_digest}
                        if composition_digest is not None
                        else {}
                    ),
                },
            )
        except Exception:
            log.exception(
                "%s event log write failed: device=%s status=%s",
                origin,
                result.device_id,
                status,
            )

    def _emit_touch_row(
        self,
        result: TouchHandleResult,
        *,
        stroke: TouchStroke,
        event_id: int | None,
    ) -> None:
        """History row for the guard-chain exits (deduped / no_frame /
        stale / no_target / blocked). Dispatched strokes are logged by
        ``_dispatch_spec`` with the full region + action context."""
        extra: dict[str, object] = {
            "touch": stroke.to_log(),
            "touch_event_id": event_id,
            "gesture": result.gesture,
            "magnitude": result.magnitude,
        }
        if result.outcome == "blocked":
            extra["blocked_action_spec"] = result.action_spec
        self._emit_history_row(
            result=result.base,
            origin="touch",
            origin_extra=extra,
            status=result.outcome,
        )

    def _resolve_rotation(self, device_id: str) -> Rotation | None:
        """Pick the highest-priority enabled rotation this device is
        bound to. Ties broken by earliest id lexicographically for
        determinism.

        #167 Phase 4: when no rotation is bound, a TIMED deck the device is
        bound to steps in, adapted through the same mapping the scheduler's
        engine uses. The rotate_next / rotate_prev / step:<n> actions,
        manual holds, and the /frame rotation envelope then work on it
        unchanged (the envelope's rotation_id carries the deck id).
        Arbitration matches the fire pass: highest ``advance_priority``
        wins, ties by id. Manual decks stay graph-only, and a ``both`` deck
        reaches here exactly when the pressed button has no link on the
        current page, which finally gives it a working rotate_next."""
        matches = [
            r
            for r in self._rotations.all()
            if r.enabled and r.steps and self._rotation_targets_device(r, device_id)
        ]
        if matches:
            matches.sort(key=lambda r: (-r.priority, r.id))
            return matches[0]
        if self._decks is None:
            return None
        timed = [
            d
            for d in self._decks.all()
            if d.enabled
            and d.advance != "manual"
            and d.advance_trigger == "cycle"
            and d.pages
            and device_id in d.device_ids
        ]
        timed.sort(key=lambda d: (-d.advance_priority, d.id))
        for deck in timed:
            adapted = _deck_to_rotation(deck)
            if adapted is not None:
                return adapted
        return None

    def _rotation_targets_device(self, rotation: Rotation, device_id: str) -> bool:
        """Whether a rotation drives this device. An explicit ``device_ids``
        wins; an empty one (the default the Rotations UI writes) falls
        through to the step pages' own device bindings, matching how the
        scheduler fires a rotation, it pushes the step page and lets the
        page's bindings route it. Without this, no UI-created rotation ever
        matched here, so physical buttons and touch swipes never advanced
        one."""
        if rotation.device_ids:
            return device_id in rotation.device_ids
        pages_by_id = {p.id: p for p in self._pages.list()}
        for step in rotation.steps:
            page = pages_by_id.get(step.page_id)
            # An unbound page (no device_ids) shows on every device, same
            # rule the timetable / composer use.
            if page is not None and (not page.device_ids or device_id in page.device_ids):
                return True
        return False

    def _effective_step_index(
        self,
        rotation: Rotation | None,
        state: DeviceRotationState | None,
    ) -> tuple[int, bool]:
        """Return ``(step_index, manual_override_active)``.

        The ``/frame`` handler uses this to decide whether the frame
        being served is the manual step or the time-based one. The
        button dispatcher uses it as the input to the action's
        ``current_step_index``.
        """
        if rotation is None or not rotation.steps:
            return 0, False
        live = self._live_index(rotation)
        if state is None:
            return live, False
        if state.rotation_id != rotation.id:
            # Manual state points at a different rotation (rebinding,
            # deletion). Ignore the override; fall through to the step
            # the scheduler shows now.
            return live, False
        if state.override_until is None:
            return live, False
        if self._clock() >= state.override_until:
            return live, False
        # Clamp to the current rotation's step count in case the
        # rotation was edited and shrank since the override.
        idx = max(0, min(state.step_index, len(rotation.steps) - 1))
        return idx, True

    def _live_index(self, rotation: Rotation) -> int:
        """The step the scheduler shows now (conditions and priority order
        applied), else 0. A priority lineup whose printer page is live must
        not answer a press with its first step."""
        if self._live_step is None:
            return 0
        try:
            idx = self._live_step(rotation)
        except Exception:
            log.exception("live step lookup failed: rotation=%s", rotation.id)
            return 0
        if idx is None or not 0 <= idx < len(rotation.steps):
            return 0
        return idx

    def _skip_failing_steps(
        self, rotation: Rotation, start: int, index: int, direction: int
    ) -> int:
        """Next / Previous land on a step whose conditions pass, walking on
        in ``direction`` (1 forward, -1 back); back to ``start`` when none
        does."""
        if self._step_ok is None or index == start:
            return index
        n = len(rotation.steps)
        step = 1 if direction >= 0 else -1
        idx = index
        for _ in range(n):
            try:
                if self._step_ok(rotation, idx):
                    return idx
            except Exception:
                log.exception("step condition check failed: rotation=%s", rotation.id)
                return index
            idx = (idx + step) % n
            if idx == start:
                return start
        return start

    def reset_event_counter(self, device_id: str) -> None:
        """Forget the device's wake-event dedup state (monotonic counter
        high-water mark + the same-button time-window fallback).

        Called on the re-pair lifecycle paths (/register on an existing
        id, /discover MAC claim): those are the moments a firmware's
        counter most obviously restarts (reflash, wipe). Defensive
        hygiene alongside the equality-only dedup rule (which already
        tolerates restarts): it also clears the same-button time-window
        fallback so a re-paired device starts from a clean slate."""
        state = self._state.get(device_id)
        if state is None:
            return
        if (
            state.last_button_event_id is None
            and state.last_button is None
            and state.last_button_at is None
        ):
            return
        self._state.patch(
            device_id,
            {"last_button_event_id": None, "last_button": None, "last_button_at": None},
        )
        log.info("button dedup reset: device=%s (re-pair)", device_id)

    def _is_duplicate(
        self,
        state: DeviceRotationState,
        *,
        button: str,
        event_id: int | None,
        now: datetime,
    ) -> bool:
        # Preferred path: the wake-event id from the firmware. A retry
        # resends the SAME id, so equality is the only duplicate signal.
        # A LOWER id is not a duplicate: the counter is RTC-backed on
        # the ESP32 boards and restarts at 0 on any power cycle (battery
        # pull, crash, reflash) without the device re-pairing, and the
        # offline touch queue can replay older-id strokes after a WiFi
        # outage; both must dispatch. (Pre-v0.187.2 this was ``<=`` and
        # a power-cycled panel had every event swallowed until re-pair.)
        # An id of 0 is a client starting its counter over (a CircuitPython
        # client counts from 0 on every boot): never an id duplicate, so it
        # can't collide with the last id from before the restart, and it is
        # recorded as the new last id. Retries of it fall to the time window.
        if event_id is not None and event_id != 0 and state.last_button_event_id is not None:
            return event_id == state.last_button_event_id
        # Fallback for firmwares that don't send an id, and for id 0: same
        # button within the configured window (default 3s).
        if state.last_button == button and state.last_button_at is not None:
            window = timedelta(seconds=self._debounce_seconds())
            if now - state.last_button_at <= window:
                return True
        return False

    def _debounce_seconds(self) -> float:
        try:
            value = self._settings.get_section("app").get("button_debounce_s")
        except Exception:
            value = None
        if isinstance(value, (int, float)) and value >= 0:
            return float(value)
        return DEFAULT_DEBOUNCE_SECONDS

    def _page_refs(self) -> dict[str, Any]:
        """The ``ActionContext`` fields ``page:`` resolves against."""
        pages = self._pages.list()
        return {
            "known_page_ids": frozenset(p.id for p in pages),
            "page_ids_by_name": page_name_index(pages),
        }

    def _resolve_action_spec(
        self, device_id: str, button: str, button_key: str | None = None
    ) -> str | None:
        """Per-device button_map, then app-global, then hardcoded
        default. Returns None if the button isn't mapped anywhere.

        Within each map the physical ``button_key`` is looked up before the
        ``button`` name, so ``{"a": "page:Calendar"}`` binds one button while
        a map keyed by name (``left`` / ``right`` / ``refresh``) keeps
        working for every client that sends names only. The hardcoded
        defaults are keyed by name alone."""
        names = [n for n in (button_key, button) if n]
        try:
            devices_section = self._settings.get_section("devices") or {}
            device_map = devices_section.get(device_id, {}).get("button_map")
            spec = _first_mapped(device_map, names)
            if spec is not None:
                return spec
        except Exception:
            pass
        try:
            global_map = self._settings.get_section("app").get("button_map")
            spec = _first_mapped(global_map, names)
            if spec is not None:
                return spec
        except Exception:
            pass
        default = DEFAULT_BUTTON_MAP.get(button)
        return default

    def _webhook_timeout_seconds(self) -> float:
        try:
            value = self._settings.get_section("app").get("button_webhook_timeout_s")
        except Exception:
            value = None
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
        return _WEBHOOK_TIMEOUT_SECONDS

    def _fire_webhook_async(self, url: str, payload: dict[str, object]) -> None:
        """Fire the POST in a daemon thread so /frame returns without
        waiting on the external endpoint. Failures are logged and
        dropped; there is no retry (the caller can rebind the button
        to something else if the endpoint is unhealthy)."""
        timeout = self._webhook_timeout_seconds()

        def _fire() -> None:
            try:
                body = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    url,
                    data=body,
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "tesserae-button-webhook/1",
                    },
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    log.info(
                        "button webhook fired: url=%s status=%s device=%s button=%s",
                        url,
                        resp.status,
                        payload.get("device_id"),
                        payload.get("button"),
                    )
            except Exception as exc:
                log.warning(
                    "button webhook failed: url=%s device=%s button=%s error=%s",
                    url,
                    payload.get("device_id"),
                    payload.get("button"),
                    exc,
                )

        thread = threading.Thread(target=_fire, daemon=True, name="button-webhook")
        thread.start()

    def _compute_hold_until(
        self,
        rotation: Rotation | None,
        now: datetime,
        *,
        origin: str = "button",
        step_index: int | None = None,
    ) -> datetime:
        """When should the manual override expire?

        A physical button press holds the display until the rotation's
        next daily anchor: pressing "next" on a kitchen panel shouldn't get
        yanked back by the scheduler a minute later, and a button is a
        deliberate act. The anchor is a local-time "HH:MM", so it is placed
        in the configured timezone (Settings -> App -> Timezone, else the
        host's); computing it in UTC put "midnight" at 8 pm for a US East
        install and turned an evening press into a hold lasting most of
        the next day.

        A touch (``origin="touch"``) is a much lighter gesture, and touch
        panels usually run short-dwell lineups, so a tap that rotates the
        page holds it for one dwell window of the step it landed on, then
        the lineup carries on. Rotations without a usable anchor and
        devices with no rotation bound fall back to a fixed window from
        settings (``app.button_hold_seconds``, default 3600s), and that
        setting overrides every rule above when set.
        """
        try:
            override = self._settings.get_section("app").get("button_hold_seconds")
        except Exception:
            override = None
        if isinstance(override, (int, float)) and override > 0:
            return now + timedelta(seconds=float(override))
        if rotation is None:
            return now + timedelta(seconds=_FALLBACK_HOLD_SECONDS)
        if origin == "touch":
            idx = step_index if step_index is not None else 0
            if 0 <= idx < len(rotation.steps):
                dwell_s = max(60, int(rotation.step_minutes(idx)) * 60)
                return now + timedelta(seconds=dwell_s)
            return now + timedelta(seconds=_FALLBACK_HOLD_SECONDS)
        try:
            hh, mm = (int(x) for x in rotation.anchor.split(":", 1))
        except Exception:
            return now + timedelta(seconds=_FALLBACK_HOLD_SECONDS)
        tz: tzinfo | None = None
        if self._tz_provider is not None:
            try:
                tz = self._tz_provider()
            except Exception:
                tz = None
        local_now = now.astimezone(tz) if tz is not None else now.astimezone()
        anchor_today = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if anchor_today <= local_now:
            anchor_today = anchor_today + timedelta(days=1)
        return anchor_today.astimezone(UTC)
