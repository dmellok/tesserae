"""Device log upload and failure reporting (``notes/device-log-upload-plan.md``,
"Protocol v1").

Native firmware advertises ``{"logs": {"schema": 1, "ring_bytes": N}}`` on
every status beat and, after a latched failure, a ``diag`` object with a
per-failure ``id``; a lit screen restarted from its sheet sends a ``restart``
note with its memory numbers from just before. The server answers a status
with top-level ``{"logs": {"upload": true}}`` while the operator has
collection running or when the beat carried a new ``diag`` or ``restart``,
and the firmware then POSTs its log as ``text/plain`` to
``/api/v1/device/<id>/log``.

This module holds the body parsing and the gating decision; storage lives in
:mod:`app.state.device_logs`.
"""

from __future__ import annotations

import json
from typing import Any

# Values the firmware may send; anything else is kept as sent (capped) so a
# newer firmware's reason still reads in the timeline.
PAINT_ERRORS = ("init_failed", "ready_timeout", "refresh_timeout")
RESET_REASONS = ("brownout", "panic", "watchdog")

_UINT32_MAX = 0xFFFFFFFF
_REASON_CAP = 64


def _body(payload: bytes | str | dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(payload, (bytes, bytearray, str)):
        try:
            body = json.loads(payload)
        except (ValueError, TypeError):
            return None
    else:
        body = payload
    return body if isinstance(body, dict) else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def advertised_logs_schema(payload: bytes | str | dict[str, Any]) -> int | None:
    """The log-upload schema a device advertises in the ``logs`` capability
    object of its heartbeat (``{"logs": {"schema": 1}}``), or None."""
    body = _body(payload)
    if body is None:
        return None
    cap = body.get("logs")
    if not isinstance(cap, dict):
        return None
    return _int(cap.get("schema"))


def parse_diag(payload: bytes | str | dict[str, Any]) -> dict[str, Any] | None:
    """The ``diag`` failure report from a heartbeat body, or None.

    ``id`` is required (a uint32): without it a re-sent report can't be told
    from a new one, so the report is ignored. ``paint_error`` and ``reset``
    are optional strings, ``at`` the epoch of the latch (0 when the device
    clock was unknown)."""
    body = _body(payload)
    if body is None:
        return None
    diag = body.get("diag")
    if not isinstance(diag, dict):
        return None
    diag_id = _int(diag.get("id"))
    if diag_id is None or not 0 <= diag_id <= _UINT32_MAX:
        return None
    out: dict[str, Any] = {"id": diag_id}
    for key in ("paint_error", "reset"):
        val = diag.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()[:_REASON_CAP]
    at = _int(diag.get("at"))
    if at is not None and at >= 0:
        out["at"] = at
    return out


def describe_diag(diag: dict[str, Any]) -> str:
    """One readable line for the Events row and the device page, e.g.
    ``paint failed: refresh_timeout`` or ``reset: brownout``."""
    parts = []
    if diag.get("paint_error"):
        parts.append(f"paint failed: {diag['paint_error']}")
    if diag.get("reset"):
        parts.append(f"reset: {diag['reset']}")
    return "; ".join(parts) or "device reported a failure"


# The memory numbers a restart note may carry, all bytes: the whole heap's
# free and its lowest since boot, then free and largest block for the chip's
# own RAM and for PSRAM (left out on a board without it).
RESTART_MEMORY_FIELDS = (
    "free",
    "least",
    "internal_free",
    "internal_largest",
    "psram_free",
    "psram_largest",
)


def parse_restart(payload: bytes | str | dict[str, Any]) -> dict[str, Any] | None:
    """The ``restart`` note from a heartbeat body, or None.

    A lit screen restarted from its sheet notes its memory just before and
    sends the note on the beats after, until one returns 2xx. ``id`` is
    required (a uint32), as for ``diag``: it is what tells a re-sent note
    from a new restart. ``asked`` is an optional short string naming who
    asked (``sheet``), ``at`` the epoch it was noted (0 when the clock was
    unknown). Each memory field is kept only when it is a non-negative int
    that fits in a uint32."""
    body = _body(payload)
    if body is None:
        return None
    note = body.get("restart")
    if not isinstance(note, dict):
        return None
    note_id = _int(note.get("id"))
    if note_id is None or not 0 <= note_id <= _UINT32_MAX:
        return None
    out: dict[str, Any] = {"id": note_id}
    asked = note.get("asked")
    if isinstance(asked, str) and asked.strip():
        out["asked"] = asked.strip()[:_REASON_CAP]
    at = _int(note.get("at"))
    if at is not None and at >= 0:
        out["at"] = at
    for key in RESTART_MEMORY_FIELDS:
        val = _int(note.get(key))
        if val is not None and 0 <= val <= _UINT32_MAX:
            out[key] = val
    return out


def _size(n: int) -> str:
    """Bytes as a person reads them: ``512 bytes``, ``60 KB``, ``5.8 MB``."""
    if n < 1024:
        return f"{n} byte{'' if n == 1 else 's'}"
    kb = round(n / 1024)
    if kb < 1024:
        return f"{kb} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def _free_and_block(note: dict[str, Any], free_key: str, block_key: str) -> str:
    parts = []
    if free_key in note:
        parts.append(f"{_size(note[free_key])} free")
    if block_key in note:
        parts.append(f"largest block {_size(note[block_key])}")
    return ", ".join(parts)


def restart_memory(note: dict[str, Any]) -> str:
    """The memory part of a restart note in plain words, e.g. ``5.8 MB free
    (least 1.0 MB); the chip's own 60 KB free, largest block 30 KB; PSRAM
    5.7 MB free, largest block 1.8 MB``. Parts the note lacks are left out;
    empty when it carries none."""
    parts = []
    if "free" in note and "least" in note:
        parts.append(f"{_size(note['free'])} free (least {_size(note['least'])})")
    elif "free" in note:
        parts.append(f"{_size(note['free'])} free")
    elif "least" in note:
        parts.append(f"least free {_size(note['least'])}")
    internal = _free_and_block(note, "internal_free", "internal_largest")
    if internal:
        parts.append(f"the chip's own {internal}")
    psram = _free_and_block(note, "psram_free", "psram_largest")
    if psram:
        parts.append(f"PSRAM {psram}")
    return "; ".join(parts)


def describe_restart(note: dict[str, Any]) -> str:
    """One readable line for the Events row, e.g. ``Restarted from the
    screen: 5.8 MB free (least 1.0 MB); the chip's own 60 KB free, largest
    block 30 KB; PSRAM 5.7 MB free, largest block 1.8 MB``."""
    asked = note.get("asked")
    if asked == "sheet":
        lead = "Restarted from the screen"
    elif asked:
        lead = f"Restarted (asked by {asked})"
    else:
        lead = "Restarted"
    memory = restart_memory(note)
    return f"{lead}: {memory}" if memory else lead


def logs_capable(
    device_id: str,
    status_cache: dict[str, dict[str, Any]] | None,
    facts: Any,
) -> bool:
    """Whether this device advertised ``logs.schema >= 1``. The live status
    cache first (sticky across beats), then the persisted device facts, so a
    server restart doesn't forget the capability until the next wake."""
    schema: Any = None
    entry = (status_cache or {}).get(device_id)
    if isinstance(entry, dict):
        schema = entry.get("logs_schema")
    if schema is None and facts is not None:
        fact = facts.get(device_id)
        if isinstance(fact, dict):
            schema = fact.get("logs_schema")
    return isinstance(schema, int) and not isinstance(schema, bool) and schema >= 1
