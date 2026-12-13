"""A priority lineup's order: which dashboards can never show (an earlier one
always passes), why a step is not on screen while it runs, and Fallback."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.lineup_reach import always_passes, blockers
from app.lineups_view import SAMPLE_NOW, StepInput, build_view, sample_inputs

ALL = list(range(7))


def window(start: str, end: str, days: list[int] | None = None) -> dict[str, Any]:
    return {
        "source_kind": "time_window",
        "operator": "in",
        "value": {"start_local": start, "end_local": end, "days_of_week": days or []},
    }


HA = {"source_kind": "ha_entity", "source_id": "sensor.p", "operator": "==", "value": "on"}
SUN = {"source_kind": "sun", "operator": "is_day", "value": {}}


# Shared with the JS copy's parity test (tests/test_lineup_editor_browser.py).
CASES: list[tuple[list[dict[str, Any]], str, str | None, list[int], bool]] = [
    # No conditions: always.
    ([], "06:00", "22:00", ALL, True),
    # A time window that covers the lineup's whole window, on every day.
    ([window("05:00", "23:00")], "06:00", "22:00", ALL, True),
    ([window("06:00", "22:00")], "06:00", "22:00", [0, 1, 2], True),
    # One that leaves a part of it out does not.
    ([window("07:00", "23:00")], "06:00", "22:00", ALL, False),
    ([window("23:00", "03:00")], "06:00", "22:00", ALL, False),
    # Days: the window's days must include every day the lineup runs.
    ([window("00:00", "23:59", [0, 1, 2])], "06:00", "22:00", [0, 1, 2], True),
    ([window("00:00", "23:59", [0, 1])], "06:00", "22:00", [0, 1, 2], False),
    # Until midnight (no end) needs the window to reach 23:59.
    ([window("06:00", "23:59")], "06:00", None, ALL, True),
    ([window("06:00", "23:00")], "06:00", None, ALL, False),
    # Overnight lineup 22:00-02:00: an overnight window covers it, a daytime one does not.
    ([window("21:00", "03:00")], "22:00", "02:00", ALL, True),
    ([window("22:00", "23:59")], "22:00", "02:00", ALL, False),
    # The part after midnight falls on the next day, so that day must be in the window's.
    ([window("21:00", "03:00", [4])], "22:00", "02:00", [4], False),
    ([window("21:00", "03:00", [4, 5])], "22:00", "02:00", [4], True),
    # Home Assistant and sun conditions never count, even beside a covering window.
    ([HA], "06:00", "22:00", ALL, False),
    ([SUN], "06:00", "22:00", ALL, False),
    ([window("00:00", "23:59"), HA], "06:00", "22:00", ALL, False),
    # Garbage reads as "can fail".
    (
        [{"source_kind": "time_window", "value": {"start_local": "x"}}],
        "06:00",
        "22:00",
        ALL,
        False,
    ),
]


@pytest.mark.parametrize("conds, start, end, days, want", CASES)
def test_always_passes(
    conds: list[dict[str, Any]], start: str, end: str | None, days: list[int], want: bool
) -> None:
    assert always_passes(conds, start, end, days) is want


def test_blockers_name_the_first_that_always_wins() -> None:
    assert blockers([False, False, True, False]) == [-1, -1, -1, 2]
    assert blockers([False, True, True, False]) == [-1, -1, 1, 1]
    assert blockers([False, False]) == [-1, -1]
    assert blockers([False, False, True]) == [-1, -1, -1]


def _door_frame(steps: tuple[StepInput, ...]) -> Any:
    """The sample's live Dinner lineup as a priority one with ``steps``."""
    displays, dashboards = sample_inputs()
    d = displays[0]
    dinner = next(lu for lu in d.lineups if lu.id == "dinner")
    dinner = replace(dinner, priority_mode=True, steps=steps)
    view = build_view([replace(d, lineups=(dinner,))], dashboards, now=SAMPLE_NOW)
    return view.displays[0].lineups[0]


def test_an_unconditional_step_hides_the_ones_after_it() -> None:
    """A "Door Frame" lineup: two printers while printing, photos with no
    conditions, then a night window that can never show."""
    lu = _door_frame(
        (
            StepInput("newspaper", conditional=True, cond_label="Only while A", cond_ok=False),
            StepInput("art", conditional=True, cond_label="Only while B", cond_ok=False),
            StepInput("family"),
            StepInput("quotes", conditional=True, cond_label="Only while night", cond_ok=False),
        )
    )
    s = lu.steps
    assert [x.never for x in s] == [False, False, False, True]
    assert [x.fallback for x in s] == [False, False, True, False]
    assert s[3].blocked_by == 2 and s[3].blocked_by_name == "Family"
    assert s[3].never_title == "Family (3rd) has no conditions, so it always wins first."


def test_a_step_that_always_passes_hides_the_rest_and_says_why() -> None:
    lu = _door_frame(
        (
            StepInput("newspaper", conditional=True, cond_label="Only while A", always=True),
            StepInput("family"),
            StepInput("art"),
        )
    )
    s = lu.steps
    assert [x.never for x in s] == [False, True, True]
    assert all(x.blocked_by == 0 for x in s[1:])
    assert s[1].never_title == (
        "Newspaper (1st) always passes while this lineup runs, so it always wins first."
    )
    # Every step with no conditions is a fallback, wherever it sits.
    assert [x.fallback for x in s] == [False, True, True]


def test_no_flags_outside_a_priority_lineup() -> None:
    displays, dashboards = sample_inputs()
    d = displays[0]
    dinner = next(lu for lu in d.lineups if lu.id == "dinner")
    dinner = replace(dinner, steps=(StepInput("family"), StepInput("art")))
    view = build_view([replace(d, lineups=(dinner,))], dashboards, now=SAMPLE_NOW)
    steps = view.displays[0].lineups[0].steps
    assert not any(x.never or x.fallback or x.reason for x in steps)


def test_a_running_priority_lineup_says_why_each_step_is_not_on_screen() -> None:
    lu = _door_frame(
        (
            StepInput(
                "newspaper",
                conditional=True,
                cond_label="Only while A",
                cond_ok=False,
                cond_fail="Printer is not printing",
            ),
            StepInput("family"),
            StepInput("art", conditional=True, cond_label="Only while B", cond_ok=True),
            StepInput(
                "quotes",
                conditional=True,
                cond_label="Only while night",
                cond_ok=False,
                cond_fail_window=(23 * 60, 3 * 60),
            ),
        )
    )
    assert lu.status == "live"
    s = lu.steps
    # Newspaper's conditions fail, so Family (no conditions) is the one shown.
    assert (s[0].reason, s[0].reason_kind) == ("Skipped: Printer is not printing", "skipped")
    assert s[1].reason == ""
    assert (s[2].reason, s[2].reason_kind) == ("Waiting: Family is ahead of it", "waiting")
    assert s[3].reason in ("Skipped: outside 23:00–03:00", "Skipped: outside 11 PM–3 AM")
