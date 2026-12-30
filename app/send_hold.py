"""A hold on something sent by hand (#663).

A picture or dashboard sent to a display stays only until the display's
lineup takes its next step, which can be a minute away. The sender can ask
for longer at the moment of sending: ``hold_minutes`` on the webhook push
routes, "Hold for" on the Send page. For that long, lineup steps and home
returns leave the display alone.

Nothing new holds the display. This is the hold a button press or a touch
already sets (``override_until`` in the per-display rotation state): the
scheduler skips the display while it lasts and its rejoin pass brings the
display back to its lineup when it lapses, and Play releases it early. The
scheduler owns it (``Scheduler.hold_sent`` / ``clear_sent_hold`` /
``release_hold``); this module is what the routes share: reading the value a
caller sent, and applying it to the displays a send reached.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from flask import current_app

logger = logging.getLogger(__name__)

# A week. Long enough for "keep this up over the holiday", short enough that
# a typo (minutes meant as seconds, a stray zero) cannot freeze a display for
# a month.
HOLD_MAX_MINUTES = 10080

HOLD_RULE = (
    f"hold_minutes must be a whole number of minutes from 1 to {HOLD_MAX_MINUTES} (seven days)"
)

# What the Send page offers. "" is "until the lineup's next step": no hold,
# which is what a send has always done.
SEND_HOLD_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "Until the lineup's next step"),
    ("15", "15 minutes"),
    ("30", "30 minutes"),
    ("60", "1 hour"),
    ("120", "2 hours"),
    ("240", "4 hours"),
    ("480", "8 hours"),
    ("1440", "1 day"),
    ("10080", "7 days"),
)


class HoldError(ValueError):
    """``hold_minutes`` was sent but is not a length this server takes."""


def parse_hold_minutes(raw: Any) -> int | None:
    """The hold a caller asked for, in minutes, or ``None`` when it asked
    for none (the field is absent or empty, as a form encoder sends it).

    Raises :class:`HoldError` for anything else that is not a whole number
    from 1 to :data:`HOLD_MAX_MINUTES`. A value out of range is refused
    rather than clamped: the caller should learn that the display will not
    do what was asked."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise HoldError(HOLD_RULE)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if not text.isascii() or not text.isdigit():
            raise HoldError(HOLD_RULE)
        minutes = int(text)
    elif isinstance(raw, int):
        minutes = raw
    elif isinstance(raw, float) and raw.is_integer():
        # JSON written by a template often carries 30 as 30.0.
        minutes = int(raw)
    else:
        raise HoldError(HOLD_RULE)
    if not 1 <= minutes <= HOLD_MAX_MINUTES:
        raise HoldError(HOLD_RULE)
    return minutes


def _awaiting_digest(device_id: str) -> str | None:
    """The digest of the frame just sent, when the display has not collected
    it yet and is a kind that says when it does. ``None`` for a display that
    took the push right away, or whose fetches the server cannot see: its
    hold is counted from the push."""
    from app.next_update import _queued_render

    registry = current_app.config.get("DEVICE_REGISTRY")
    device = registry.get(device_id) if registry is not None else None
    if device is None:
        return None
    try:
        from app import native_routes

        # A native panel collects a scene rather than the retained frame.
        # Its own picture timer starts when it fetches that scene.
        if native_routes.is_on() and native_routes.device_enabled(device):
            return None
        queued = _queued_render(device)
    except Exception:
        return None
    digest = queued.get("digest") if isinstance(queued, dict) else None
    return digest if isinstance(digest, str) and digest else None


def apply_hold(
    device_ids: Iterable[str], minutes: int | None, *, page_id: str | None = None
) -> dict[str, datetime]:
    """Record what a send asked for on each display it reached, after the
    send. Call it only for displays the frame actually went to: a display
    skipped for quiet hours got no picture, so it gets no hold.

    With ``minutes`` the displays are held that long. Without, a hold an
    earlier send left is dropped, so the newest send always decides (a
    button's hold is left alone, as a send has always left it). ``page_id``
    is the dashboard sent, ``None`` for a loose image.

    Returns when each hold ends, by display id; empty when none was set.
    For a display that has not collected the frame yet this is the time
    counted from the push, and it moves once the display does collect it."""
    scheduler = current_app.config.get("SCHEDULER")
    held: dict[str, datetime] = {}
    for device_id in dict.fromkeys(device_ids):
        try:
            if minutes is None:
                clear = getattr(scheduler, "clear_sent_hold", None)
                if callable(clear):
                    clear(device_id)
                continue
            hold = getattr(scheduler, "hold_sent", None)
            until = (
                hold(
                    device_id,
                    minutes,
                    page_id=page_id,
                    awaiting_digest=_awaiting_digest(device_id),
                )
                if callable(hold)
                else None
            )
        except Exception:
            # The picture is already on its way; a hold that could not be
            # recorded must not turn the send into an error.
            logger.exception("send hold: could not set the hold on %s", device_id)
            continue
        if isinstance(until, datetime):
            held[device_id] = until
    return held


def lineup_device_ids() -> set[str]:
    """Displays some enabled lineup steps on: the ones a hold means
    something for."""
    scheduler = current_app.config.get("SCHEDULER")
    fn = getattr(scheduler, "lineup_device_ids", None)
    if not callable(fn):
        return set()
    try:
        found = fn()
    except Exception:
        logger.exception("send hold: lineup lookup failed")
        return set()
    return {str(d) for d in found} if isinstance(found, (set, frozenset, list, tuple)) else set()
