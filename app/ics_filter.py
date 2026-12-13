"""Byte-level ICS VEVENT pre-filter before ``icalendar.Calendar.from_ical()``.

Large multi-year calendar feeds accumulate thousands of historical one-off
events and expired recurring series. Passing the entire raw blob through
``icalendar`` allocates tens of megabytes of short-lived Python objects that
fragment and pin CPython pymalloc arenas on low-RAM hosts. Stripping past
``VEVENT`` blocks at the byte level before parsing keeps peak heap usage low
while producing identical expanded occurrences inside the requested window.

The filter keeps anything it cannot read, and anything whose series it
cannot judge on its own: a guess the wrong way silently drops an event,
which nobody looking at a panel could diagnose. It is on by default;
``TESSERAE_ICS_PREFILTER=0`` turns it off.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta

PREFILTER_MIN_BYTES: int = 64 * 1024

_FALSY = frozenset({"0", "false", "no", "off"})


def enabled() -> bool:
    """Whether large feeds are pre-filtered: yes, unless the environment's
    ``TESSERAE_ICS_PREFILTER`` says ``0`` / ``false`` / ``no`` / ``off``."""
    return os.environ.get("TESSERAE_ICS_PREFILTER", "").strip().lower() not in _FALSY


# A property's parameters, up to the colon before its value. A quoted
# parameter value may hold a colon of its own, as Outlook's
# ``TZID="(UTC+01:00) Amsterdam, Berlin"`` does, so quotes are read whole.
_PARAMS = rb'(?:;(?:[^:\r\n"]|"[^"\r\n]*")*)?'

_VEVENT_RE = re.compile(rb"(?mis)^BEGIN:VEVENT\r?\n.*?^END:VEVENT\r?\n?")
_VALARM_RE = re.compile(rb"(?mis)^BEGIN:VALARM\r?\n.*?^END:VALARM\r?\n?")
_UNFOLD_RE = re.compile(rb"\r?\n[ \t]")
_UID_RE = re.compile(rb"(?mi)^UID" + _PARAMS + rb":[ \t]*([^\r\n]*)")
_RDATE_RE = re.compile(rb"(?mi)^RDATE[;:]")
_RECID_RE = re.compile(rb"(?mi)^RECURRENCE-ID[;:]")
_THISANDFUTURE_RE = re.compile(rb"(?mi)^RECURRENCE-ID[^\r\n]*THISANDFUTURE")
_RRULE_LINE_RE = re.compile(rb"(?mi)^RRULE" + _PARAMS + rb":([^\r\n]+)")
_UNTIL_RE = re.compile(rb"(?i)(?:^|;)UNTIL=(\d{8})")
_DATE_LINE_RE = re.compile(rb"(?mi)^(?:DTSTART|DTEND|DUE|RECURRENCE-ID)[;:]")
_DATE_PROP_RE = re.compile(rb"(?mi)^(?:DTSTART|DTEND|DUE|RECURRENCE-ID)" + _PARAMS + rb":(\d{8})")
_DTSTART_DATE_RE = re.compile(rb"(?mi)^DTSTART" + _PARAMS + rb":(\d{8})")
_DTEND_DATE_RE = re.compile(rb"(?mi)^DTEND" + _PARAMS + rb":(\d{8})")
_DURATION_RE = re.compile(rb"(?mi)^DURATION[;:]")


def _parse_yyyymmdd(raw: bytes) -> date | None:
    try:
        s = raw.decode("ascii")
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except (UnicodeDecodeError, ValueError):
        return None


def _is_past(unfolded: bytes, cutoff: bytes, rrule_cutoff: bytes) -> bool:
    """Whether one VEVENT, read on its own, lies wholly before the window.
    False for anything that cannot be read with certainty."""
    if (
        _DURATION_RE.search(unfolded)
        or _RDATE_RE.search(unfolded)
        or _THISANDFUTURE_RE.search(unfolded)
    ):
        return False
    dates = _DATE_PROP_RE.findall(unfolded)
    # A date line whose date could not be read (a parameter this filter does
    # not understand, a value in another form): the event is not judged.
    if not dates or len(dates) != len(_DATE_LINE_RE.findall(unfolded)):
        return False
    rrules = _RRULE_LINE_RE.findall(unfolded)
    if rrules:
        ms_start = _DTSTART_DATE_RE.search(unfolded)
        ms_end = _DTEND_DATE_RE.search(unfolded)
        if ms_start and ms_end:
            d_start = _parse_yyyymmdd(ms_start.group(1))
            d_end = _parse_yyyymmdd(ms_end.group(1))
            if d_start is None or d_end is None or (d_end - d_start).days > 28:
                return False
        # A rule with no UNTIL (open-ended, or ended by COUNT) is never judged.
        untils = [_UNTIL_RE.search(r) for r in rrules]
        return all(u is not None and u.group(1) < rrule_cutoff for u in untils)
    limit = rrule_cutoff if _RECID_RE.search(unfolded) else cutoff
    return bool(max(dates) < limit)


def prefilter_ics(
    blob: bytes,
    start: datetime,
    *,
    min_bytes: int | None = None,
) -> bytes:
    """Drop historical non-recurring VEVENTs and expired RRULE series before
    ``icalendar.Calendar.from_ical(blob)`` builds an object tree for them.

    Preserves VCALENDAR headers, VTIMEZONE, VTODO, any VEVENT with DURATION /
    RDATE / THISANDFUTURE, any RRULE without an expired UNTIL (or with a >28d
    multi-day span), any VEVENT whose dates reach within safety margins of
    ``start``, and any VEVENT with a date line it cannot read.

    A series and its moved occurrences (the VEVENTs sharing its UID, one with
    the RRULE and the others with a RECURRENCE-ID) stay or go together. An
    expired series is what hides an occurrence that was moved and then
    excluded; dropped on its own, it would leave that occurrence showing.
    """
    threshold = PREFILTER_MIN_BYTES if min_bytes is None else min_bytes
    if len(blob) < threshold:
        return blob
    # 2-day margin covers timezone/UTC shifts on single-day events;
    # 31-day margin covers multi-week occurrences whose UNTIL precedes start.
    cutoff = (start - timedelta(days=2)).strftime("%Y%m%d").encode("ascii")
    rrule_cutoff = (start - timedelta(days=31)).strftime("%Y%m%d").encode("ascii")

    # (text before the block, the block, past?, its series' UID or None)
    blocks: list[tuple[bytes, bytes, bool, bytes | None]] = []
    kept_series: set[bytes] = set()
    pos = 0
    for m in _VEVENT_RE.finditer(blob):
        block = m.group(0)
        unfolded = _UNFOLD_RE.sub(b"", _VALARM_RE.sub(b"", block))
        past = _is_past(unfolded, cutoff, rrule_cutoff)
        series: bytes | None = None
        if _RRULE_LINE_RE.search(unfolded) or _RECID_RE.search(unfolded):
            uid = _UID_RE.search(unfolded)
            if uid is None or not uid.group(1).strip():
                past = False  # Part of a series that cannot be named: kept.
            else:
                series = uid.group(1).strip()
                if not past:
                    kept_series.add(series)
        blocks.append((blob[pos : m.start()], block, past, series))
        pos = m.end()

    out: list[bytes] = []
    for before, block, past, series in blocks:
        out.append(before)
        if not past or (series is not None and series in kept_series):
            out.append(block)
    out.append(blob[pos:])
    return b"".join(out)
