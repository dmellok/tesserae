"""Standalone tests for app.ics_filter (byte-level ICS VEVENT pre-filter)."""

from __future__ import annotations

import tracemalloc
from datetime import UTC, datetime, timedelta
from typing import Any

import icalendar
import pytest
import recurring_ical_events

from app import ics_filter
from app.ics_filter import PREFILTER_MIN_BYTES, prefilter_ics


def _expand_raw(blob: bytes, start: datetime, end: datetime) -> list[tuple[str, str, str]]:
    cal = icalendar.Calendar.from_ical(blob)
    evs = recurring_ical_events.of(cal).between(start, end)
    out: list[tuple[str, str, str]] = []
    for ev in evs:
        summary = str(ev.get("SUMMARY") or "").strip()
        dtstart = ev.get("DTSTART")
        dtend = ev.get("DTEND") or dtstart
        out.append(
            (
                summary,
                str(dtstart.dt) if dtstart is not None else "",
                str(dtend.dt) if dtend is not None else "",
            )
        )
    return sorted(out)


def test_prefilter_ics_drops_past_and_expired_rrule_preserves_active() -> None:
    """Historical plain VEVENTs and expired RRULEs are stripped before
    icalendar parses the blob, while active/future events, open RRULEs,
    RDATE/DURATION/THISANDFUTURE/RECURRENCE-ID overrides, folded lines,
    VTIMEZONE, and VTODO remain intact and expand identically."""
    start = datetime(2026, 9, 1, tzinfo=UTC)
    end = datetime(2026, 10, 1, tzinfo=UTC)
    ics = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VTIMEZONE
TZID:America/Los_Angeles
BEGIN:STANDARD
DTSTART:19701101T020000
TZOFFSETFROM:-0700
TZOFFSETTO:-0800
END:STANDARD
END:VTIMEZONE
BEGIN:VTODO
UID:todo-1@test
SUMMARY:Still a todo
END:VTODO
BEGIN:VEVENT
UID:old-plain@test
DTSTART:20200105T100000Z
DTEND:20200105T110000Z
SUMMARY:Old Plain Event
END:VEVENT
BEGIN:VEVENT
UID:old-rrule@test
DTSTART:20200105T100000Z
DTEND:20200105T110000Z
RRULE:FREQ=WEEKLY;UNTIL=20240101T000000Z
SUMMARY:Expired Weekly Series
END:VEVENT
BEGIN:VEVENT
UID:active-plain@test
DTSTART:20260910T100000Z
DTEND:20260910T110000Z
SUMMARY:Active Plain Event
END:VEVENT
BEGIN:VEVENT
UID:folded-active@test
DTSTART;TZID=America/Los_Angeles:
 20260912T090000
DTEND;TZID=America/Los_Angeles:20260912T100000
SUMMARY:Folded Date Event
END:VEVENT
BEGIN:VEVENT
UID:open-rrule@test
DTSTART:20210101T100000Z
DTEND:20210101T110000Z
RRULE:FREQ=MONTHLY;BYMONTH=9;BYMONTHDAY=15
SUMMARY:Open Monthly Series
END:VEVENT
BEGIN:VEVENT
UID:future-until@test
DTSTART:20250901T100000Z
DTEND:20250901T110000Z
RRULE:FREQ=YEARLY;UNTIL=20270901T000000Z
SUMMARY:Future Until Series
END:VEVENT
BEGIN:VEVENT
UID:rdate-old-start@test
DTSTART:20200101T100000Z
DTEND:20200101T110000Z
RDATE:20260918T100000Z
SUMMARY:RDATE Event
END:VEVENT
BEGIN:VEVENT
UID:duration-old-start@test
DTSTART:20260920T100000Z
DURATION:PT1H
SUMMARY:Duration Event
END:VEVENT
BEGIN:VEVENT
UID:moved-recid@test
RECURRENCE-ID:20200101T100000Z
DTSTART:20260922T100000Z
DTEND:20260922T110000Z
SUMMARY:Moved Occurrence
END:VEVENT
BEGIN:VEVENT
UID:thisandfuture@test
DTSTART:20200101T100000Z
DTEND:20200101T110000Z
RRULE:FREQ=MONTHLY;BYMONTH=9;BYMONTHDAY=25
SUMMARY:Original Series
END:VEVENT
BEGIN:VEVENT
UID:thisandfuture@test
DTSTART:20240925T120000Z
DTEND:20240925T130000Z
RECURRENCE-ID;RANGE=THISANDFUTURE:20240925T100000Z
SUMMARY:This And Future
END:VEVENT
END:VCALENDAR
"""
    trimmed = prefilter_ics(ics, start, min_bytes=0)
    assert b"Old Plain Event" not in trimmed
    assert b"Expired Weekly Series" not in trimmed
    assert b"BEGIN:VTIMEZONE" in trimmed
    assert b"BEGIN:VTODO" in trimmed
    for expected in (
        b"Active Plain Event",
        b"Folded Date Event",
        b"Open Monthly Series",
        b"Future Until Series",
        b"RDATE Event",
        b"Duration Event",
        b"Moved Occurrence",
        b"This And Future",
    ):
        assert expected in trimmed

    filtered_events = _expand_raw(trimmed, start, end)
    unfiltered_events = _expand_raw(ics, start, end)
    assert filtered_events == unfiltered_events
    summaries = {summary for summary, _, _ in filtered_events}
    assert {
        "Active Plain Event",
        "Folded Date Event",
        "Open Monthly Series",
        "Future Until Series",
        "RDATE Event",
        "Duration Event",
        "Moved Occurrence",
        "This And Future",
    } <= summaries


def test_prefilter_ics_skips_small_blobs_by_default() -> None:
    """Blobs below PREFILTER_MIN_BYTES are returned untouched by default."""
    ics = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:old-small@test
DTSTART:20200101T100000Z
DTEND:20200101T110000Z
SUMMARY:Old Small Event
END:VEVENT
END:VCALENDAR
"""
    assert len(ics) < PREFILTER_MIN_BYTES
    assert prefilter_ics(ics, datetime(2026, 9, 1, tzinfo=UTC)) == ics


def test_prefilter_ics_ignores_valarm_duration() -> None:
    """VALARM subcomponents often carry ``DURATION:PT15M``; that must not
    fool the outer VEVENT DURATION guard into retaining ancient events."""
    ics = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:old-with-alarm@test
DTSTART:20200101T100000Z
DTEND:20200101T110000Z
SUMMARY:Old Alarm Event
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
DURATION:PT15M
REPEAT:1
END:VALARM
END:VEVENT
END:VCALENDAR
"""
    trimmed = prefilter_ics(ics, datetime(2026, 9, 1, tzinfo=UTC), min_bytes=0)
    assert b"Old Alarm Event" not in trimmed


def test_prefilter_ics_keeps_long_multiday_expired_rrule() -> None:
    """An RRULE whose UNTIL is >31 days before ``start`` but whose last
    occurrence spans >28 days into the window is still kept."""
    ics = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:long-span@test
DTSTART;VALUE=DATE:20260725
DTEND;VALUE=DATE:20260923
RRULE:FREQ=YEARLY;UNTIL=20260726
SUMMARY:Long Summer Camp
END:VEVENT
END:VCALENDAR
"""
    trimmed = prefilter_ics(ics, datetime(2026, 9, 1, tzinfo=UTC), min_bytes=0)
    assert b"Long Summer Camp" in trimmed


def test_prefilter_ics_cuts_peak_memory_on_large_history() -> None:
    """Regression test: pre-filtering a large multi-year ICS cuts peak Python
    heap allocations by >5x while returning identical expanded events."""
    start = datetime(2026, 9, 1, tzinfo=UTC)
    end = datetime(2026, 12, 1, tzinfo=UTC)
    parts = [b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//bench//EN\r\n"]
    base = datetime(2016, 1, 1, 9, 0, tzinfo=UTC)
    for i in range(1500):
        dt = base + timedelta(days=i * 2)
        s = dt.strftime("%Y%m%dT%H%M%SZ").encode("ascii")
        e = (dt + timedelta(hours=1)).strftime("%Y%m%dT%H%M%SZ").encode("ascii")
        parts.append(
            f"BEGIN:VEVENT\r\nUID:hist-{i}@test\r\nSUMMARY:History {i}\r\n"
            f"DESCRIPTION:Historical event payload padding for allocation test {i}\r\n".encode(
                "ascii"
            )
            + b"DTSTART:"
            + s
            + b"\r\nDTEND:"
            + e
            + b"\r\nEND:VEVENT\r\n"
        )
    for i in range(150):
        parts.append(
            f"BEGIN:VEVENT\r\nUID:exp-{i}@test\r\nSUMMARY:Expired Series {i}\r\n"
            f"DTSTART:20180101T100000Z\r\nDTEND:20180101T110000Z\r\n"
            f"RRULE:FREQ=WEEKLY;UNTIL=20230101T000000Z\r\nEND:VEVENT\r\n".encode("ascii")
        )
    parts.append(
        b"BEGIN:VEVENT\r\nUID:upcoming-1@test\r\nSUMMARY:Upcoming Meeting\r\n"
        b"DTSTART:20260915T140000Z\r\nDTEND:20260915T150000Z\r\nEND:VEVENT\r\n"
        b"BEGIN:VEVENT\r\nUID:active-series@test\r\nSUMMARY:Weekly Sync\r\n"
        b"DTSTART:20240101T160000Z\r\nDTEND:20240101T170000Z\r\n"
        b"RRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    blob = b"".join(parts)
    assert len(blob) > 300_000

    was_tracing = tracemalloc.is_tracing()
    raw_evs: list[Any]
    filtered_evs: list[Any]
    try:
        if was_tracing:
            tracemalloc.stop()
        tracemalloc.start()
        raw_evs = _expand_raw(blob, start, end)
        _, peak_unfiltered = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        tracemalloc.start()
        filtered_evs = _expand_raw(prefilter_ics(blob, start), start, end)
        _, peak_filtered = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    finally:
        if was_tracing and not tracemalloc.is_tracing():
            tracemalloc.start()

    assert filtered_evs == raw_evs
    assert any(summary == "Upcoming Meeting" for summary, _, _ in filtered_evs)
    assert peak_filtered < peak_unfiltered / 5


def test_the_filter_is_on_unless_the_environment_turns_it_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TESSERAE_ICS_PREFILTER", raising=False)
    assert ics_filter.enabled() is True

    for val in ("0", "false", "no", "off", " FALSE "):
        monkeypatch.setenv("TESSERAE_ICS_PREFILTER", val)
        assert ics_filter.enabled() is False

    for val in ("1", "true", "yes", "on", "maybe", ""):
        monkeypatch.setenv("TESSERAE_ICS_PREFILTER", val)
        assert ics_filter.enabled() is True


_START = datetime(2026, 9, 1, tzinfo=UTC)
_END = datetime(2026, 10, 1, tzinfo=UTC)


def _cal(*events: str) -> bytes:
    body = "".join(f"BEGIN:VEVENT\n{e.strip()}\nEND:VEVENT\n" for e in events)
    return f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n{body}END:VCALENDAR\n".encode()


def _same_events(ics: bytes) -> bytes:
    """The filtered feed, having checked it expands to exactly what the whole
    feed does inside the window."""
    trimmed = prefilter_ics(ics, _START, min_bytes=0)
    assert _expand_raw(trimmed, _START, _END) == _expand_raw(ics, _START, _END)
    return trimmed


def test_a_rule_ended_by_count_is_never_judged() -> None:
    """COUNT says how many, not until when: working out the last one is the
    parser's job, so the series is kept however old its start."""
    ics = _cal(
        """
UID:count@test
DTSTART:20200107T090000Z
DTEND:20200107T100000Z
RRULE:FREQ=WEEKLY;COUNT=400
SUMMARY:Counted Weekly
""",
        """
UID:count-done@test
DTSTART:20200107T090000Z
DTEND:20200107T100000Z
RRULE:FREQ=WEEKLY;COUNT=3
SUMMARY:Counted And Over
""",
    )
    trimmed = _same_events(ics)
    assert b"Counted Weekly" in trimmed
    assert b"Counted And Over" in trimmed
    assert any(e[0] == "Counted Weekly" for e in _expand_raw(trimmed, _START, _END))


def test_lines_folded_with_a_tab_are_read_whole() -> None:
    ics = _cal(
        "UID:tab-old@test\nDTSTART:2020\n\t0105T100000Z\nDTEND:20200105T110000Z\nSUMMARY:Tab Old",
        "UID:tab-new@test\nDTSTART:2026\n\t0910T100000Z\nDTEND:20260910T110000Z\nSUMMARY:Tab New",
        "UID:tab-rule@test\nDTSTART:20200105T100000Z\nDTEND:20200105T110000Z\n"
        "RRULE:FREQ=DAILY;UN\n\tTIL=20200110T000000Z\nSUMMARY:Tab Rule Over",
    )
    trimmed = _same_events(ics)
    assert b"Tab Old" not in trimmed
    assert b"Tab New" in trimmed
    assert b"Tab Rule Over" not in trimmed


def test_a_quoted_time_zone_with_a_colon_in_it_is_read() -> None:
    """Outlook writes ``TZID="(UTC+01:00) Amsterdam, Berlin"``. Stopping at
    the colon inside the quotes found no date, so a long recurring event's
    span could not be measured and it could be dropped while still running."""
    tz = 'TZID="(UTC+01:00) Amsterdam, Berlin"'
    ics = _cal(
        f"UID:q-old@test\nDTSTART;{tz}:20200105T100000\nDTEND;{tz}:20200105T110000\nSUMMARY:Quoted Old",
        f"UID:q-new@test\nDTSTART;{tz}:20260910T100000\nDTEND;{tz}:20260910T110000\nSUMMARY:Quoted New",
        f"UID:q-long@test\nDTSTART;{tz}:20260725T000000\nDTEND;{tz}:20260923T000000\n"
        "RRULE:FREQ=YEARLY;UNTIL=20260726T000000Z\nSUMMARY:Quoted Long Running",
    )
    trimmed = prefilter_ics(ics, _START, min_bytes=0)
    assert b"Quoted Old" not in trimmed
    assert b"Quoted New" in trimmed
    assert b"Quoted Long Running" in trimmed


def test_an_event_with_a_date_it_cannot_read_is_kept() -> None:
    ics = _cal(
        "UID:odd@test\nDTSTART;X-ODD=a:b:2020-01-05\nDTEND:20200105T110000Z\nSUMMARY:Odd Start",
        "UID:odd-rule@test\nDTSTART:not-a-date\nDTEND:20200105T110000Z\n"
        "RRULE:FREQ=DAILY;UNTIL=20200110T000000Z\nSUMMARY:Odd Rule",
    )
    trimmed = prefilter_ics(ics, _START, min_bytes=0)
    assert b"Odd Start" in trimmed
    assert b"Odd Rule" in trimmed


def test_a_moved_occurrence_stays_with_its_expired_series() -> None:
    """A series that ended long ago had one occurrence moved into the window,
    and that occurrence was then excluded (EXDATE). The series is what hides
    it. Dropping the expired series on its own left the moved occurrence
    showing; the two now stay or go together."""
    ics = _cal(
        """
UID:moved@test
DTSTART:20200107T090000Z
DTEND:20200107T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20200301T000000Z
EXDATE:20200114T090000Z
SUMMARY:Old Weekly
""",
        """
UID:moved@test
RECURRENCE-ID:20200114T090000Z
DTSTART:20260910T090000Z
DTEND:20260910T100000Z
SUMMARY:Old Weekly (moved)
""",
        """
UID:gone@test
DTSTART:20200107T090000Z
DTEND:20200107T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20200301T000000Z
SUMMARY:Gone Weekly
""",
        """
UID:gone@test
RECURRENCE-ID:20200114T090000Z
DTSTART:20200115T090000Z
DTEND:20200115T100000Z
SUMMARY:Gone Weekly (moved)
""",
    )
    trimmed = _same_events(ics)
    assert b"SUMMARY:Old Weekly\n" in trimmed, "the series stays with its moved occurrence"
    assert b"Old Weekly (moved)" in trimmed
    assert b"Gone Weekly" not in trimmed, "a series wholly in the past still goes"


def test_a_series_part_with_no_uid_is_kept() -> None:
    ics = _cal(
        "RECURRENCE-ID:20200114T090000Z\nDTSTART:20200115T090000Z\n"
        "DTEND:20200115T100000Z\nSUMMARY:Nameless Override"
    )
    assert b"Nameless Override" in prefilter_ics(ics, _START, min_bytes=0)
