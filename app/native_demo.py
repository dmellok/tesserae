"""Touches played to a native screen, for filming it (experimental).

A demonstration filmed with a hand in the picture needs the hand, a second
pair of eyes on the camera, and a take for every slip. This lets the control
panel editor press the screen itself: a short script of taps, holds and swipes
at set times, sent to the screen over the stream it already listens on
(event ``touch``) and played there as if a finger had made them. The screen
shows a ring where each lands unless asked not to, so a page that answers is
seen to have been touched.

The presses are real. A tap on a light's tile turns the light on. So it is
off until it is turned on for a screen, from that screen's editor, and it
turns itself off an hour later; nothing is kept, and a restart is off.

A script is lines, a touch each, times and lengths in seconds::

    0.5 tap 240 120
    2.0 hold 240 120 0.8
    4.0 swipe 400 240 80 240 0.3

and what goes to the screen is the same for all three: a finger down ``at``
milliseconds after the list arrives, for ``ms``, moving in a straight line
from ``x, y`` to ``x2, y2``.
"""

from __future__ import annotations

import itertools
import threading
import time
from typing import Any

ALLOWED_S: float = 3600.0
MAX_TOUCHES = 48
MAX_SCRIPT_S = 120.0
_TAP_MS = 90
_HOLD_MS = 800
_SWIPE_MS = 300

_lock = threading.Lock()
_until: dict[str, float] = {}


class ScriptError(ValueError):
    """The script cannot be played. The message is for the person who wrote it."""


def allow(device_id: str, on: bool, *, now: float | None = None) -> None:
    at = time.time() if now is None else now
    with _lock:
        if on:
            _until[device_id] = at + ALLOWED_S
        else:
            _until.pop(device_id, None)


def minutes_left(device_id: str, *, now: float | None = None) -> int:
    """How long the screen may still be pressed, in whole minutes; 0 is off."""
    at = time.time() if now is None else now
    with _lock:
        until = _until.get(device_id, 0.0)
        if until <= at:
            _until.pop(device_id, None)
            return 0
    return max(1, int((until - at + 59) // 60))


def _number(word: str, line: int, what: str) -> float:
    try:
        return float(word)
    except ValueError:
        raise ScriptError(f"Line {line}: {what} should be a number, not {word!r}.") from None


def parse(script: str, *, w: int, h: int) -> list[dict[str, int]]:
    """A script as the touches a screen plays. ``w`` and ``h`` are the
    screen's own size: a touch off its edge is a slip of the hand, and said."""
    touches: list[dict[str, int]] = []
    for number, raw in enumerate(script.splitlines(), 1):
        text = raw.split("#", 1)[0].strip()
        if not text:
            continue
        words = text.replace(",", " ").split()
        if len(words) < 2:
            raise ScriptError(f"Line {number}: a line is a time, then tap, hold or swipe.")
        at = _number(words[0], number, "the time")
        kind = words[1].lower()
        rest = [_number(word, number, "each number") for word in words[2:]]
        if kind == "tap" and len(rest) == 2:
            x, y, x2, y2, seconds = rest[0], rest[1], rest[0], rest[1], _TAP_MS / 1000
        elif kind == "hold" and len(rest) in (2, 3):
            x, y, x2, y2 = rest[0], rest[1], rest[0], rest[1]
            seconds = rest[2] if len(rest) == 3 else _HOLD_MS / 1000
        elif kind == "swipe" and len(rest) in (4, 5):
            x, y, x2, y2 = rest[:4]
            seconds = rest[4] if len(rest) == 5 else _SWIPE_MS / 1000
        else:
            raise ScriptError(
                f"Line {number}: write tap X Y, hold X Y [seconds] or swipe X Y X2 Y2 [seconds]."
            )
        touches.append(
            _touch(at * 1000, seconds * 1000, x, y, x2, y2, w=w, h=h, where=f"Line {number}")
        )
    return _checked(touches)


def from_list(listed: Any, *, w: int, h: int) -> list[dict[str, int]]:
    """Touches given as a list (the editor's own clicks), checked the same way."""
    if not isinstance(listed, list):
        raise ScriptError("The touches should be a list.")
    touches = []
    for number, one in enumerate(listed, 1):
        if not isinstance(one, dict):
            raise ScriptError(f"Touch {number} is not a touch.")
        try:
            x, y = float(one["x"]), float(one["y"])
            touches.append(
                _touch(
                    float(one.get("at", 0)),
                    float(one.get("ms", _TAP_MS)),
                    x,
                    y,
                    float(one.get("x2", x)),
                    float(one.get("y2", y)),
                    w=w,
                    h=h,
                    where=f"Touch {number}",
                )
            )
        except (KeyError, TypeError, ValueError):
            raise ScriptError(f"Touch {number} needs x and y, as numbers.") from None
    return _checked(touches)


def _touch(
    at: float, ms: float, x: float, y: float, x2: float, y2: float, *, w: int, h: int, where: str
) -> dict[str, int]:
    if at < 0:
        raise ScriptError(f"{where}: the time cannot be before the start.")
    if not 30 <= ms <= 10000:
        raise ScriptError(f"{where}: a touch lasts between 0.03 and 10 seconds.")
    for px, py in ((x, y), (x2, y2)):
        if not (0 <= px < w and 0 <= py < h):
            raise ScriptError(f"{where}: {px:g}, {py:g} is off the screen, which is {w} by {h}.")
    return {
        "at": round(at),
        "ms": round(ms),
        "x": round(x),
        "y": round(y),
        "x2": round(x2),
        "y2": round(y2),
    }


def _checked(touches: list[dict[str, int]]) -> list[dict[str, int]]:
    if len(touches) > MAX_TOUCHES:
        raise ScriptError(
            f"A script holds {MAX_TOUCHES} touches at most; this one has {len(touches)}."
        )
    touches.sort(key=lambda t: t["at"])
    for before, after in itertools.pairwise(touches):
        if after["at"] < before["at"] + before["ms"]:
            raise ScriptError(
                f"The touch at {after['at'] / 1000:g} s starts before the one at "
                f"{before['at'] / 1000:g} s has lifted. A screen has one finger."
            )
    if touches and touches[-1]["at"] + touches[-1]["ms"] > MAX_SCRIPT_S * 1000:
        raise ScriptError(f"A script runs {MAX_SCRIPT_S:g} seconds at most.")
    return touches
