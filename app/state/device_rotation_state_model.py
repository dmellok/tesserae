"""Pydantic model for per-device rotation state.

The rotation model (`Rotation` in `rotation_model.py`) describes an
ordered cycle of pages tied to wall-clock time. That's enough for
scheduled panels that only ever wake on a timer. Physical button
presses need an extra piece of state: the manually-selected step
index for a specific device, plus a "hold" window that suppresses
the time-based scheduler for a while after the press so the display
doesn't get yanked back a minute later.

This module owns that state and nothing else. It's read by the
button handler (to compute a new step index after a press), by the
`/frame` handler (to decide whether to serve the manual step or the
time-based one), and written by the button dispatcher (to record the
new position + the debounce fingerprint).

One record per device_id. Devices with no manual overrides ever
recorded have no entry, and the reader falls back to the time-based
step. Two failure modes are represented explicitly:

* ``rotation_id is None`` records that a button was seen but the
  device isn't bound to any rotation. Kept so we can log + dedup
  even in the no-op case.
* ``override_until`` is a UTC timestamp; readers compare against
  ``datetime.now(tz=UTC)``. Once past, the manual position stops
  taking precedence and the time-based scheduler resumes.

mypy --strict applies via re-export through ``app.state``.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class SentHold(BaseModel):
    """A hold that a picture sent by hand carries (#663): the Send page's
    "Hold for", or ``hold_minutes`` on a webhook push.

    It is the same hold a button press sets, ``override_until`` on the record
    below; this only remembers that the hold in force came from a send, and
    what the send asked for. ``until`` is a copy of the ``override_until``
    this hold wrote, and the hold counts as a sent one only while the two are
    equal. A button press, Home Assistant's Hold number or Play each write
    ``override_until`` on their own, so they end a sent hold without having
    to know this model exists.
    """

    model_config = ConfigDict(extra="ignore")

    until: datetime
    # The length asked for. Kept so the hold can be counted again from the
    # moment a sleeping display collects the frame.
    minutes: int = Field(ge=1)
    # When the send set the hold; the wait for a display to collect its
    # frame is bounded from here.
    set_at: datetime
    # Digest of the frame the display had not collected yet when the hold
    # was set. ``None`` once it has, or for a display that takes a push
    # right away or does not say what it fetched.
    awaiting_digest: str | None = None
    # The dashboard that was sent, so its own refreshes still reach the
    # display during the hold. ``None`` for a loose image.
    page_id: str | None = None


class DeviceRotationState(BaseModel):
    """One device's manual rotation position + button dedup state."""

    # A record carrying a field this version doesn't know (written by a newer
    # server, then read after a downgrade) still loads, instead of reading as
    # missing and losing the hold / position beside it.
    model_config = ConfigDict(extra="ignore")

    device_id: str = Field(min_length=1)

    # The rotation the manual position points into. ``None`` means the
    # device isn't bound to any rotation (button events are dedup'd +
    # logged, but no state change).
    rotation_id: str | None = None

    # 0-indexed position in the resolved rotation's ``steps`` list.
    # Undefined semantics when ``rotation_id is None``.
    step_index: int = Field(default=0, ge=0)

    # UTC timestamp; while ``datetime.now(UTC) < override_until`` the
    # manual position takes precedence over the time-based scheduler.
    # ``None`` means "never overridden", i.e. always fall through to
    # scheduler.
    override_until: datetime | None = None

    # Set when the hold above came from a picture sent by hand rather than a
    # button press; see :class:`SentHold`. Read it through
    # :meth:`live_sent_hold`, which checks it still describes
    # ``override_until``.
    sent_hold: SentHold | None = None

    # UTC timestamp; while ``datetime.now(UTC) < automation_pause_until``
    # the scheduler delivers nothing automated to this display (lineup
    # steps, daily / interval fires, rotations, schedules, page refreshes,
    # home returns), the per-display counterpart of the global Automation
    # pause. Manual sends still go through. Set by Home Assistant's Pause
    # number; a lapsed value is cleared by the scheduler, which then
    # catches the display up on what it missed. Separate from
    # ``override_until`` (a button's hold, and the Hold number), which
    # it never touches.
    automation_pause_until: datetime | None = None

    # Home Assistant's optional per-display scheduler filter. Bindings,
    # manual navigation and the other displays on each lineup stay intact.
    lineup_override_id: str | None = None

    # Debounce fingerprints for the last processed button event.
    # ``last_button_event_id`` is the monotonic counter the firmware
    # sends; incoming events with an id ``<= last_button_event_id``
    # are treated as retries and no-op'd. When the firmware doesn't
    # send an event id (legacy or bug), the fallback compares the
    # incoming button + timestamp against these fields within a
    # settings-configured window (default 3s).
    last_button: str | None = None
    last_button_event_id: int | None = None
    last_button_at: datetime | None = None

    def live_sent_hold(self) -> SentHold | None:
        """The sent hold, when it is the hold in force: ``override_until``
        is still the value the send wrote. ``None`` once anything else has
        set or cleared the hold since."""
        sent = self.sent_hold
        if sent is None or self.override_until is None or sent.until != self.override_until:
            return None
        return sent
