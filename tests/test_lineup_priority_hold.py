"""Priority and minimum hold between lineups that share a display: a running
higher-priority lineup keeps lower ones off, equal ones take turns, and one
display takes one frame per tick."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.scheduler import Scheduler
from app.state.deck_model import Deck, DeckPage
from app.state.deck_store import DeckStore
from app.state.schedule_store import ScheduleStore

DAY = datetime(2026, 6, 15, tzinfo=UTC)  # a Monday


class Rig:
    def __init__(self, tmp_path: Path, **scheduler: Any) -> None:
        self.decks = DeckStore(tmp_path / "decks.json")
        self.push = MagicMock()
        self.fail: set[str] = set()
        self.sent: list[tuple[str, str, str]] = []
        self.now = DAY
        self.push.push.side_effect = self._push
        self.push.promote_deck_page.return_value = False
        self.push.device_in_quiet_hours.return_value = False
        nav: dict[str, dict[str, str]] = {}
        store = MagicMock()
        store.get.side_effect = nav.get
        store.set.side_effect = lambda dev, deck, page: nav.__setitem__(
            dev, {"deck_id": deck, "page_id": page}
        )
        self.scheduler = Scheduler(
            store=ScheduleStore(tmp_path / "s.json"),
            deck_store=self.decks,
            deck_nav_store=store,
            push_manager=lambda: self.push,
            page_exists=lambda _pid: True,
            timezone_provider=lambda: UTC,
            device_ids_for_page=lambda _pid: ["panel"],
            **scheduler,
        )

    def _push(self, page: str, *, device_ids: Any = None, **_kw: Any) -> MagicMock:
        status = "failed" if page in self.fail else "sent"
        if status == "sent":
            for device in sorted(device_ids or {"panel"}):
                self.sent.append((self.now.strftime("%H:%M"), device, page))
        return MagicMock(status=status, error=None, duration_s=0.01, event_id="e", renderers=[])

    def run(self, start: str, end: str) -> list[tuple[str, str]]:
        """Tick every 30 s from ``start`` to ``end``; what reached "panel"."""
        self.sent.clear()
        h, m = map(int, start.split(":"))
        self.now = DAY + timedelta(hours=h, minutes=m)
        h, m = map(int, end.split(":"))
        while self.now <= DAY + timedelta(hours=h, minutes=m):
            self.scheduler._tick_once(self.now)
            self.now += timedelta(seconds=30)
        return [(at, page) for at, device, page in self.sent if device == "panel"]

    def lineup(self, id_: str, pages: list[str], minutes: int = 30, **kw: Any) -> None:
        kw.setdefault("advance_min_hold_minutes", 0)
        kw.setdefault("device_ids", ["panel"])
        self.decks.upsert(
            Deck(
                id=id_,
                name=id_,
                pages=[DeckPage(page_id=p) for p in pages],
                advance="timer",
                advance_interval_minutes=minutes,
                **kw,
            )
        )


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def test_a_higher_priority_lineup_keeps_the_display(rig: Rig) -> None:
    rig.lineup("news", ["n1", "n2"])
    rig.lineup("art", ["a1", "a2"], 20, advance_anchor="12:30", advance_priority=5)
    assert rig.run("12:30", "13:35") == [
        ("12:30", "a1"),
        ("12:50", "a2"),
        ("13:10", "a1"),
        ("13:30", "a2"),
    ]


def test_the_lower_lineup_comes_back_when_the_higher_one_ends(rig: Rig) -> None:
    # n1 is the 12:00 step for a whole hour: it was up before the art, and
    # is brought back at 12:20 instead of the next step at 13:00.
    rig.lineup("news", ["n1", "n2"], 60)
    rig.lineup(
        "art", ["a1"], 60, advance_anchor="12:10", advance_end_at="12:20", advance_priority=5
    )
    assert rig.run("12:00", "13:00") == [
        ("12:00", "n1"),
        ("12:10", "a1"),
        ("12:20", "n1"),
        ("13:00", "n2"),
    ]


def test_a_higher_lineup_with_nothing_to_show_keeps_nobody_away(tmp_path: Path) -> None:
    evaluator = MagicMock()
    evaluator.all_pass.side_effect = lambda conditions, when=None: not conditions
    evaluator.evaluate.return_value = []
    rig = Rig(tmp_path, condition_evaluator=evaluator)
    rig.lineup("news", ["n1", "n2"])
    rig.lineup("guests", ["g1"], advance_priority=5)
    deck = rig.decks.get("guests")
    assert deck is not None
    page = DeckPage.model_validate(
        {
            "page_id": "g1",
            "conditions": [
                {"source_kind": "ha_entity", "source_id": "a.b", "operator": "==", "value": "on"}
            ],
        }
    )
    rig.decks.upsert(deck.model_copy(update={"pages": [page]}))
    assert rig.run("12:00", "12:30") == [("12:00", "n1"), ("12:30", "n2")]


def test_a_disabled_higher_lineup_keeps_nobody_away(rig: Rig) -> None:
    rig.lineup("news", ["n1"])
    rig.lineup("art", ["a1"], advance_priority=5, enabled=False)
    assert rig.run("12:00", "12:00") == [("12:00", "n1")]


def test_priority_counts_per_display(rig: Rig) -> None:
    rig.lineup("news", ["n1"], device_ids=["panel", "hall"])
    rig.lineup("art", ["a1"], advance_priority=5)
    rig.run("12:00", "12:00")
    assert sorted(rig.sent) == [("12:00", "hall", "n1"), ("12:00", "panel", "a1")]


def test_a_daily_push_waits_for_a_higher_lineup_only(rig: Rig) -> None:
    rig.lineup("art", ["a1"], 60, advance_priority=5)
    rig.lineup("dinner", ["d1"], advance_trigger="daily", advance_fires_at="18:10")
    rig.lineup(
        "alarm", ["x1"], advance_trigger="daily", advance_fires_at="18:20", advance_priority=9
    )
    assert rig.run("18:00", "18:30") == [("18:00", "a1"), ("18:20", "x1")]


def test_a_tie_sends_one_frame(rig: Rig) -> None:
    for id_ in ("one", "two", "three"):
        rig.lineup(id_, [id_])
    assert rig.run("12:00", "12:30") == [("12:00", "two"), ("12:30", "two")]


def test_when_the_tie_winner_fails_the_next_lineup_is_sent(rig: Rig) -> None:
    rig.lineup("one", ["one"])
    rig.lineup("two", ["two"])
    rig.fail = {"two"}
    assert rig.run("12:00", "12:00") == [("12:00", "one")]


def test_equal_lineups_take_turns_and_respect_the_minimum_hold(rig: Rig) -> None:
    rig.lineup("a", ["a1"], 60, advance_min_hold_minutes=10)
    rig.lineup("b", ["b1", "b2"], 60, advance_anchor="00:05")
    # b is due at 00:05, five minutes into a's ten.
    assert rig.run("00:00", "01:12") == [
        ("00:00", "a1"),
        ("00:10", "b1"),
        ("01:00", "a1"),
        ("01:10", "b2"),
    ]


def test_a_minimum_hold_as_long_as_the_step_still_lets_others_in(rig: Rig) -> None:
    rig.lineup("a", ["a1", "a2"], 5, advance_min_hold_minutes=5)
    rig.lineup("b", ["b1", "b2"], 5, advance_anchor="00:02", advance_min_hold_minutes=5)
    sent = rig.run("00:00", "00:30")
    # When the display went from one lineup to the other.
    turns = [
        (at, page[0]) for i, (at, page) in enumerate(sent) if i == 0 or sent[i - 1][1][0] != page[0]
    ]
    assert turns == [
        ("00:00", "a"),
        ("00:05", "b"),
        ("00:10", "a"),
        ("00:15", "b"),
        ("00:20", "a"),
        ("00:25", "b"),
        ("00:30", "a"),
    ]


def test_a_higher_priority_does_not_wait_for_the_minimum_hold(rig: Rig) -> None:
    rig.lineup("news", ["n1"], 60, advance_min_hold_minutes=30)
    rig.lineup("art", ["a1"], 60, advance_anchor="12:05", advance_priority=5)
    assert rig.run("12:00", "12:06") == [("12:00", "n1"), ("12:05", "a1")]


def test_the_minimum_hold_ends_with_its_lineup(rig: Rig) -> None:
    rig.lineup("day", ["d1"], 60, advance_end_at="12:05", advance_min_hold_minutes=30)
    rig.lineup("night", ["n1"], 60, advance_anchor="12:05")
    assert rig.run("12:00", "12:06") == [("12:00", "d1"), ("12:05", "n1")]


def test_an_interval_lineup_waits_for_the_minimum_hold(rig: Rig) -> None:
    rig.lineup("a", ["a1"], 60, advance_min_hold_minutes=10)
    rig.lineup(
        "fresh",
        ["f1"],
        60,
        advance_trigger="interval",
        advance_window_start="12:05",
        advance_window_end="13:00",
    )
    assert rig.run("12:00", "12:20") == [("12:00", "a1"), ("12:10", "f1")]


def test_the_status_says_why_a_lineup_waits(rig: Rig) -> None:
    rig.lineup("news", ["n1"])
    rig.lineup("art", ["a1"], advance_priority=5)
    rig.run("12:00", "12:00")
    status = rig.scheduler.rotation_status()["news"]
    assert status["last_status"] == "held"
    assert status["last_reason"] == "a higher-priority lineup is running"


def test_an_interval_lineup_goes_out_when_the_higher_one_ends(rig: Rig) -> None:
    rig.lineup("clock", ["c1"], 60, advance_trigger="interval")
    rig.lineup(
        "art", ["a1"], 60, advance_anchor="12:10", advance_end_at="13:20", advance_priority=5
    )
    assert rig.run("12:00", "14:20") == [
        ("12:00", "c1"),
        ("12:10", "a1"),
        ("13:10", "a1"),
        ("13:20", "c1"),
        ("14:20", "c1"),
    ]
