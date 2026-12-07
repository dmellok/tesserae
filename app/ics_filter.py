"""Byte-level ICS VEVENT pre-filter before ``icalendar.Calendar.from_ical()``.

Large multi-year calendar feeds accumulate thousands of historical one-off
events and expired recurring series. Passing the entire raw blob through
``icalendar`` allocates tens of megabytes of short-lived Python objects that
fragment and pin CPython pymalloc arenas on low-RAM hosts. Stripping past
``VEVENT`` blocks at the byte level before parsing keeps peak heap usage low
while producing identical expanded occurrences inside the requested window.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta

PREFILTER_MIN_BYTES: int = 64 * 1024

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def ics_prefilter_env_override() -> bool | None:
    """Return True/False when ``TESSERAE_ICS_PREFILTER`` is explicitly set,
    else None so the caller falls back to the App setting (default False)."""
    raw = os.environ.get("TESSERAE_ICS_PREFILTER")
    if raw is None:
        return None
    norm = raw.strip().lower()
    if norm in _TRUTHY:
        return True
    if norm in _FALSY:
        return False
    return None


_VEVENT_RE = re.compile(rb"(?mis)^BEGIN:VEVENT\r?\n.*?^END:VEVENT\r?\n?")
_VALARM_RE = re.compile(rb"(?mis)^BEGIN:VALARM\r?\n.*?^END:VALARM\r?\n?")
_UNFOLD_RE = re.compile(rb"\r?\n[ \t]")
_RDATE_RE = re.compile(rb"(?mi)^RDATE[;:]")
_RECID_LINE_RE = re.compile(rb"(?mi)^RECURRENCE-ID(?:;[^:\r\n]*)?:([^\r\n]+)")
_THISANDFUTURE_RE = re.compile(rb"(?mi)^RECURRENCE-ID[^\r\n]*THISANDFUTURE")
_RRULE_LINE_RE = re.compile(rb"(?mi)^RRULE(?:;[^:\r\n]*)?:([^\r\n]+)")
_UNTIL_RE = re.compile(rb"(?i)(?:^|;)UNTIL=(\d{8})")
_DATE_PROP_RE = re.compile(rb"(?mi)^(?:DTSTART|DTEND|DUE|RECURRENCE-ID)(?:;[^:\r\n]*)?:(\d{8})")
_DTSTART_DATE_RE = re.compile(rb"(?mi)^DTSTART(?:;[^:\r\n]*)?:(\d{8})")
_DTEND_DATE_RE = re.compile(rb"(?mi)^DTEND(?:;[^:\r\n]*)?:(\d{8})")
_DURATION_RE = re.compile(rb"(?mi)^DURATION[;:]")


def _parse_yyyymmdd(raw: bytes) -> date | None:
    try:
        s = raw.decode("ascii")
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except (UnicodeDecodeError, ValueError):
        return None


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
    multi-day span), and any VEVENT whose dates reach within safety margins of
    ``start``.
    """
    threshold = PREFILTER_MIN_BYTES if min_bytes is None else min_bytes
    if len(blob) < threshold:
        return blob
    # 2-day margin covers timezone/UTC shifts on single-day events;
    # 31-day margin covers multi-week occurrences whose UNTIL precedes start.
    cutoff = (start - timedelta(days=2)).strftime("%Y%m%d").encode("ascii")
    rrule_cutoff = (start - timedelta(days=31)).strftime("%Y%m%d").encode("ascii")
    out: list[bytes] = []
    pos = 0
    for m in _VEVENT_RE.finditer(blob):
        out.append(blob[pos : m.start()])
        pos = m.end()
        block = m.group(0)
        unfolded = _UNFOLD_RE.sub(b"", _VALARM_RE.sub(b"", block))
        if (
            _DURATION_RE.search(unfolded)
            or _RDATE_RE.search(unfolded)
            or _THISANDFUTURE_RE.search(unfolded)
        ):
            out.append(block)
            continue
        rrules = _RRULE_LINE_RE.findall(unfolded)
        if rrules:
            ms_start = _DTSTART_DATE_RE.search(unfolded)
            ms_end = _DTEND_DATE_RE.search(unfolded)
            if ms_start and ms_end:
                d_start = _parse_yyyymmdd(ms_start.group(1))
                d_end = _parse_yyyymmdd(ms_end.group(1))
                if d_start is not None and d_end is not None and (d_end - d_start).days > 28:
                    out.append(block)
                    continue
            untils = [_UNTIL_RE.search(r) for r in rrules]
            if not all(u is not None and u.group(1) < rrule_cutoff for u in untils):
                out.append(block)
            continue
        dates = _DATE_PROP_RE.findall(unfolded)
        limit = rrule_cutoff if _RECID_LINE_RE.search(unfolded) else cutoff
        if not dates or max(dates) >= limit:
            out.append(block)
    out.append(blob[pos:])
    return b"".join(out)
