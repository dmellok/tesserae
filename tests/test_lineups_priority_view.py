"""The Lineups page under the scheduler's rules for lineups that share a
display: a higher priority keeps it, one goes out at a time, the flag counts
down to the display's next update, and a dashboard whose turn never comes says
so. The page's own preview (static/lineups_render.js) follows the same rules."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.lineup_reach import out_of_time
from app.lineups_view import (
    SAMPLE_NOW,
    DisplayInput,
    DisplayView,
    LineupInput,
    StepInput,
    UpcomingInput,
    build_view,
    sample_inputs,
)
from app.next_update import MODE_SLEEPS, Reach

HERE = Path(__file__).parent
NOW = SAMPLE_NOW  # a Wednesday, 18:12


def _cycle(id_: str, *steps: StepInput, **kw: Any) -> LineupInput:
    return LineupInput(id_, id_.title(), "cycle", steps, **{"start": "00:00", **kw})


def _show(*lineups: LineupInput, at: tuple[int, int] = (18, 12), **kw: Any) -> DisplayView:
    displays, dashboards = sample_inputs()
    d: DisplayInput = replace(
        displays[0], lineups=lineups, pause=None, on_screen=None, published=None, **kw
    )
    now = NOW.replace(hour=at[0], minute=at[1])
    return build_view([d], dashboards, now=now).displays[0]


def _points(d: DisplayView, lineup_id: str) -> list[tuple[int, int]]:
    return [
        (p.minute, p.step_index)
        for s in d.day.segments
        if s.kind != "hold" and s.lineup_id == lineup_id
        for p in s.points
    ]


NEWS = _cycle("news", StepInput("a", 360), StepInput("b", 360))
ART = _cycle("art", StepInput("c", 60), start="17:00", end="20:00", priority=5)


def test_a_higher_priority_takes_the_lower_ones_updates_while_it_runs() -> None:
    d = _show(NEWS, ART)
    # News is due at 18:00, inside Art's window: it comes back at 20:00 instead.
    assert _points(d, "news") == [(0, 0), (360, 1), (720, 0), (1200, 1)]
    assert _points(d, "art") == [(1020, 0), (1080, 0), (1140, 0)]
    rows = {lu.id: lu for lu in d.lineups}
    assert rows["art"].status == "live"
    assert (rows["news"].status, rows["news"].status_reason) == ("queued", "behind Art")
    assert "It comes back at 20:00." in rows["news"].status_title
    news = next(s for s in d.day.segments if s.lineup_id == "news")
    assert "Art has the display 17:00–20:00" in news.title


def test_the_lower_one_is_live_again_after_the_higher_ends() -> None:
    d = _show(NEWS, ART, at=(20, 30))
    assert d.scheduled is not None
    assert (d.scheduled.lineup_id, d.scheduled.step_index, d.scheduled.since) == (
        "news",
        1,
        "20:00",
    )


def test_a_lineup_whose_conditions_may_fail_counts_only_while_it_runs() -> None:
    maybe = replace(ART, steps=(StepInput("c", 60, conditional=True, cond_ok=True),))
    d = _show(NEWS, maybe)
    assert (1080, 1) not in _points(d, "news")
    tomorrow = next(s for s in d.week[3].segments if s.lineup_id == "news")
    assert (1080, 1) in [(p.minute, p.step_index) for p in tomorrow.points]
    waiting = _show(NEWS, replace(maybe, ready=False))
    assert (1080, 1) in _points(waiting, "news")


def test_a_push_during_a_higher_priority_lineup_is_marked_skipped() -> None:
    push = LineupInput("dinner", "Dinner", "daily", (StepInput("d"),), start="18:30")
    d = _show(ART, push)
    assert _points(d, "dinner") == []
    seg = next(s for s in d.day.segments if s.lineup_id == "dinner")
    assert "Skipped: Art has the display then" in seg.title
    same = _show(ART, replace(push, priority=5))
    assert _points(same, "dinner") == [(1110, 0)]


def test_of_two_due_together_one_goes_out() -> None:
    twin = replace(NEWS, id="weather", name="Weather", steps=(StepInput("d", 720),))
    d = _show(NEWS, twin)
    assert _points(d, "weather") == [(0, 0), (720, 0)]  # the higher id of a tie
    assert _points(d, "news") == [(360, 1), (1080, 1)]


def test_the_flag_counts_down_to_the_displays_next_update() -> None:
    other = _cycle("other", StepInput("d", 600), start="18:30", end="19:00")
    d = _show(NEWS, other)
    flag = next(t for s in d.day.segments for t in s.ticks if t.next)
    assert (flag.label, flag.in_min) == ("18:30", 18)
    at = NOW.replace(hour=18, minute=20).timestamp()
    projected = _show(NEWS, other, upcoming=(UpcomingInput(at, "other", "d", "cycle"),))
    flag = next(t for s in projected.day.segments for t in s.ticks if t.next)
    assert (flag.label, flag.in_min) == ("18:20", 8)


def test_a_dashboard_whose_turn_comes_after_the_end_never_shows() -> None:
    steps = tuple(StepInput(x, 30) for x in ("a", "b", "c"))
    d = _show(_cycle("breakfast", *steps, start="09:00", end="10:00"))
    got = d.lineups[0].steps
    assert [s.never for s in got] == [False, False, True]
    assert got[2].never_title == "The lineup ends at 10:00, before its turn."
    d = _show(_cycle("breakfast", *steps, start="09:00", end="10:01"))
    assert not any(s.never for s in d.lineups[0].steps)
    assert d.lineups[0].late is None


def test_a_short_lineup_offers_the_time_that_fits_every_dashboard() -> None:
    steps = tuple(StepInput(x, 30) for x in ("a", "b", "c"))
    short = _cycle("breakfast", *steps, start="09:00", end="10:00")
    late = _show(short).lineups[0].late
    assert late is not None
    assert late.note == "Too short to show 1 dashboard."
    assert (late.fit_minutes, late.fit_label) == (20, "Show each for 20 min")
    fitted = replace(short, steps=tuple(replace(s, dwell_minutes=20) for s in steps))
    assert _show(fitted).lineups[0].late is None
    # No room for a minute each, or a display that wakes less often: only the note.
    tiny = _show(replace(short, end="09:02")).lineups[0].late
    assert tiny is not None and (tiny.fit_minutes, tiny.fit_label) == (0, "")
    asleep = Reach(MODE_SLEEPS, next_checkin_at=None, gap_s=1800, cadence_stable=True)
    slow = _show(short, reach=asleep).lineups[0].late
    assert slow is not None and slow.fit_minutes == 0


@pytest.mark.parametrize(
    "minutes, window, conditions, want",
    [
        ([45, 45, 45], 15, ["", "", ""], [False, True, True]),
        ([30, 30, 30], 60, ["", "", ""], [False, False, True]),
        # The second one's conditions can fail: its turn then goes to the third.
        ([30, 30, 30, 30], 60, ["", "a", "", ""], [False, False, False, True]),
        # All need the same, so when the first can't show neither can the rest.
        ([45, 45, 45], 15, ["a", "a", "ab"], [False, True, True]),
        ([45, 45, 45], 15, ["ab", "a", "c"], [False, False, False]),
    ],
)
def test_out_of_time(
    minutes: list[int], window: int, conditions: list[str], want: list[bool]
) -> None:
    assert out_of_time(minutes, window, conditions) == want


def test_dashboards_that_share_a_condition_are_marked_too() -> None:
    home = {"conditional": True, "conditions": ('["ha_entity", "person.x", "==", "home"]',)}
    steps = tuple(StepInput(x, 45, **home) for x in ("a", "b", "c"))  # type: ignore[arg-type]
    d = _show(_cycle("short", *steps, start="09:30", end="09:45"))
    assert [s.never for s in d.lineups[0].steps] == [False, True, True]


def test_a_frame_is_only_kept_while_nothing_else_runs() -> None:
    """Art ends inside News: News comes back, so nothing holds Art's picture.
    The hold starts where the last of the two ends."""
    news = replace(NEWS, start="06:00", end="22:00")
    d = _show(news, ART)
    holds = [(s.lineup_id, s.start_min, s.end_min) for s in d.day.segments if s.kind == "hold"]
    assert holds == [("news", 0, 360), ("news", 1320, 1440)]


def test_the_queued_note_names_the_lineup_on_the_display() -> None:
    late = _cycle("late", StepInput("d", 60), start="18:00", end="21:00", priority=5)
    d = _show(NEWS, ART, late)
    rows = {lu.id: lu for lu in d.lineups}
    assert rows["late"].status == "live"
    assert rows["news"].status_reason == "behind Late"
    news = next(s for s in d.day.segments if s.lineup_id == "news")
    assert "Art and Late have the display 17:00–21:00" in news.title


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_the_pages_own_preview_follows_the_same_rules() -> None:
    clock_ = LineupInput(
        "clock", "Clock", "interval", (StepInput("e"),), interval_minutes=45, start="16:00"
    )
    push = LineupInput("dinner", "Dinner", "daily", (StepInput("d"),), start="18:30")
    twin = replace(NEWS, id="weather", name="Weather", steps=(StepInput("d", 720),))
    maybe = _cycle(
        "maybe",
        StepInput("c", 60, conditional=True, cond_ok=True),
        start="18:00",
        end="19:30",
        priority=9,
    )
    d = _show(NEWS, ART, clock_, push, twin, maybe)
    minutes, window = [45, 45, 45, 45], 60
    conditions = [["a"], ["b"], ["a", "b"], ["c"]]
    out = subprocess.run(
        ["node", str(HERE / "lineups_priority_check.mjs"), "static/lineups_render.js"],
        input=json.dumps(
            {
                "display": d.to_dict(),
                "weekday": NOW.weekday(),
                "minute": NOW.hour * 60 + NOW.minute,
                "late": {"minutes": minutes, "window": window, "conditions": conditions},
            }
        ),
        capture_output=True,
        text=True,
        cwd=HERE.parent,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    want = [
        sorted(
            (s.lineup_id, [[p.minute, p.step_index] for p in s.points])
            for s in day.segments
            if s.kind != "hold"
        )
        for day in d.week
    ]
    assert [sorted((a, b) for a, b in day) for day in got["points"]] == want
    assert [sorted(map(tuple, day)) for day in got["holds"]] == [
        sorted((s.lineup_id, s.start_min, s.end_min) for s in day.segments if s.kind == "hold")
        for day in d.week
    ]
    assert got["late"] == out_of_time(minutes, window, conditions)
