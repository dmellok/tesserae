"""A source's "convert" (app/native_convert.py): each step, chains, rows,
lists of departures, nulls, and times either side of a change of clocks."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app import native_convert, native_guide, native_pictures
from app.native_convert import convert, problems
from app.native_lint import scene_warnings

MEL = ZoneInfo("Australia/Melbourne")
UTC_Z = ZoneInfo("UTC")


def _at(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


NOW = _at("2026-12-09T00:10:00Z")  # 11:10 in Melbourne (AEDT, +11)

DEPARTURES: dict[str, Any] = {
    "departures": [
        {
            "scheduled": "2026-12-09T00:44:00Z",
            "estimated": None,
            "platform": "1",
            "at_platform": False,
            "direction_name": "Mernda",
            "route_name": "Mernda",
            "route_number": "",
        },
        {
            "scheduled": "2026-12-09T00:24:00Z",
            "estimated": "2026-12-09T00:25:00Z",
            "platform": "2",
            "at_platform": False,
            "direction_name": "City",
            "route_name": "Mernda",
            "route_number": "",
        },
        {
            "scheduled": "2026-12-09T00:14:00Z",
            "estimated": "2026-12-09T00:17:30Z",
            "platform": "1",
            "at_platform": True,
            "direction_name": "Mernda",
            "route_name": "Mernda",
            "route_number": "",
        },
        {
            "scheduled": "2026-12-09T00:34:00Z",
            "estimated": "2026-12-09T00:34:00Z",
            "platform": "2",
            "at_platform": False,
            "direction_name": "City",
            "route_name": "Mernda",
            "route_number": "",
        },
    ],
    "stop_id": 1226,
    "stop_name": "Example Station",
}


def c(value: Any, steps: Any, zone: Any = MEL) -> Any:
    return convert(value, steps, zone=zone, now=NOW)


# -- time ------------------------------------------------------------------------


def test_time_in_the_zone_and_in_tz() -> None:
    iso = "2026-12-09T00:24:00Z"
    assert c(iso, {"time": "H:mm"}) == "11:24"
    assert c(iso, "H:mm") == "11:24"  # a string is short for a time step
    assert c(iso, {"time": "H:mm", "tz": "Europe/London"}) == "0:24"
    assert c(iso, {"time": "HH:mm", "tz": "Europe/London"}) == "00:24"
    assert c(iso, {"time": "H:mm"}, zone=UTC_Z) == "0:24"
    assert c(iso, {"time": "H:mm", "tz": "Nowhere/Atlantis"}) is None


def test_every_time_token_and_literals() -> None:
    iso = "2026-03-07T21:05:09+11:00"  # a Saturday
    got = c(iso, "YYYY YY M MM MMM MMMM D DD ddd dddd H HH h hh m mm s ss a A")
    assert got == "2026 26 3 03 Mar March 7 07 Sat Saturday 21 21 9 09 5 05 9 09 pm PM"
    assert c(iso, "[at] h:mma [on] dddd") == "at 9:05pm on Saturday"
    assert c("2026-03-07T00:30:00+11:00", "h:mm A") == "12:30 AM"
    assert c("2026-03-07T12:30:00+11:00", "h:mm A") == "12:30 PM"


def test_epoch_seconds_and_milliseconds_are_one_time() -> None:
    seconds = int(_at("2026-12-09T00:24:00Z"))
    assert c(seconds, "H:mm") == "11:24"
    assert c(seconds * 1000, "H:mm") == "11:24"
    assert c(float(seconds) + 0.5, "H:mm") == "11:24"
    assert c(str(seconds), "H:mm") == "11:24"
    assert c(seconds * 1000, {"minutes_until": True}) == 14


def test_a_time_with_no_offset_is_in_the_zone() -> None:
    assert c("2026-12-09T11:24:00", "H:mm") == "11:24"
    assert c("2026-12-09T11:24:00", {"time": "H:mm", "tz": "UTC"}) == "11:24"


@pytest.mark.parametrize(
    ("utc", "said"),
    [
        # 5 April 2026: 03:00 AEDT goes back to 02:00 AEST (16:00 UTC on the 4th).
        ("2026-04-04T15:00:00Z", "Sun 2:00 +11"),
        ("2026-04-04T15:59:00Z", "Sun 2:59 +11"),
        ("2026-04-04T16:00:00Z", "Sun 2:00 +10"),
        ("2026-04-04T16:30:00Z", "Sun 2:30 +10"),
        ("2026-04-04T17:00:00Z", "Sun 3:00 +10"),
        # 4 October 2026: 02:00 AEST goes forward to 03:00 AEDT (16:00 UTC on the 3rd).
        ("2026-10-03T15:30:00Z", "Sun 1:30 +10"),
        ("2026-10-03T15:59:00Z", "Sun 1:59 +10"),
        ("2026-10-03T16:00:00Z", "Sun 3:00 +11"),
        ("2026-10-03T16:30:00Z", "Sun 3:30 +11"),
    ],
)
def test_melbourne_either_side_of_a_change_of_clocks(utc: str, said: str) -> None:
    clock = c(utc, "ddd H:mm")
    offset = datetime.fromtimestamp(_at(utc), MEL).utcoffset()
    assert offset is not None
    assert f"{clock} +{int(offset.total_seconds() // 3600)}" == said
    # Epoch seconds and milliseconds land on the same side.
    assert c(_at(utc), "ddd H:mm") == clock
    assert c(_at(utc) * 1000, "ddd H:mm") == clock


def test_minutes_across_a_change_of_clocks_are_real_minutes() -> None:
    before = "2026-04-04T15:50:00Z"  # 02:50 AEDT
    after = "2026-04-04T16:10:00Z"  # 02:10 AEST, twenty minutes later
    assert convert(after, {"minutes_until": True}, zone=MEL, now=_at(before)) == 20


def test_minutes_until_since_and_relative() -> None:
    assert c("2026-12-09T00:24:00Z", {"minutes_until": True}) == 14
    assert c("2026-12-09T00:24:59Z", {"minutes_until": True}) == 14  # rounded down
    assert c("2026-12-09T00:09:30Z", {"minutes_until": True}) == -1
    assert c("2026-12-09T00:07:00Z", {"minutes_since": True}) == 3
    assert c("2026-12-09T00:15:00Z", {"relative": True}) == "in 5 min"
    assert c("2026-12-08T21:10:00Z", {"relative": True}) == "3 h ago"
    assert c("2026-12-09T00:10:40Z", {"relative": True}) == "now"
    assert c("2026-12-11T00:10:00Z", {"relative": True}) == "in 2 d"


# -- durations and numbers ------------------------------------------------------------


def test_durations() -> None:
    assert c(4800, {"duration": "words"}) == "1 h 20 min"
    assert c(7200, {"duration": "words"}) == "2 h"
    assert c(45, {"duration": "words"}) == "45 s"
    assert c(125, {"duration": "m:ss"}) == "2:05"
    assert c(3725, {"duration": "m:ss"}) == "62:05"
    assert c(3725, {"duration": "h:mm:ss"}) == "1:02:05"
    assert c(3725, {"duration": "h:mm"}) == "1:02"
    assert c(-90, {"duration": "m:ss"}) == "-1:30"
    assert c("125", {"duration": "m:ss"}) == "2:05"
    assert c(125, {"duration": "fortnights"}) is None


def test_numbers() -> None:
    assert c(10, {"scale": 0.5}) == 5
    assert c(3, {"scale": 0.5}) == 1.5
    assert c(10, {"offset": -2.5}) == 7.5
    assert c(3.14159, {"round": 2}) == 3.14
    assert c(3.6, {"round": 0}) == 4
    assert isinstance(c(3.6, {"round": 0}), int)
    assert c(120, {"clamp": [0, 100]}) == 100
    assert c(-5, {"clamp": [0, None]}) == 0
    assert c(5, {"clamp": [None, 3]}) == 3
    assert c(150, {"minutes": True}) == 2
    assert c(-30, {"minutes": True}) == 0  # toward nought
    assert c("12.5", {"scale": 2}) == 25


@pytest.mark.parametrize(
    ("value", "pair", "want"),
    [
        (10, "lb>kg", 4.536),
        (10, "kg>lb", 22.046),
        (212, "F>C", 100),
        (100, "C>F", 212),
        (1500, "W>kW", 1.5),
        (1.5, "kW>W", 1500),
        (2048, "B>KiB", 2),
        (1500, "B>KB", 1.5),
        (2_500_000, "B>MB", 2.5),
        (3_000_000_000, "B>GB", 3),
        (10, "mi>km", 16.093),
        (10, "km>mi", 6.214),
        (36, "km/h>m/s", 10),
    ],
)
def test_units(value: float, pair: str, want: float) -> None:
    assert c(value, [{"unit": pair}, {"round": 3}]) == pytest.approx(want)


def test_numbers_on_a_list_and_on_a_detailed_history() -> None:
    assert c([1000, 2000, None], {"unit": "W>kW"}) == [1, 2, None]
    history = {"from": 0, "to": 3600, "points": [68, None, 86], "min": [50], "max": [104]}
    got = c(history, [{"unit": "F>C"}, {"round": 0}])
    assert got == {"from": 0, "to": 3600, "points": [20, None, 30], "min": [10], "max": [40]}
    assert history["points"] == [68, None, 86]  # what was read is left as it was


# -- text ------------------------------------------------------------------------------


def test_text() -> None:
    assert c("hello there", {"case": "upper"}) == "HELLO THERE"
    assert c("HELLO", {"case": "lower"}) == "hello"
    assert c("not home", {"case": "title"}) == "Not Home"
    assert c("Flinders Street", {"truncate": 8}) == "Flinder…"
    assert c("Short", {"truncate": 8}) == "Short"
    assert c("not_home", {"replace": ["_", " "]}) == "not home"
    assert c("Platform 12", {"regex": [r"\D+", ""]}) == "12"
    assert c("2026-12-09", {"regex": [r"(\d+)-(\d+)-(\d+)", r"\3/\2"]}) == "09/12"
    assert c("on", {"map": {"on": "Open", "off": "Shut"}}) == "Open"
    assert c("ajar", {"map": {"on": "Open"}}) == "ajar"  # no else: as it was
    assert c("ajar", {"map": {"on": "Open"}, "else": "? {}"}) == "? ajar"
    assert c(True, {"map": {"true": "Yes"}}) == "Yes"
    assert c(3, {"map": {"3": "three"}}) == "three"
    assert c(3, {"case": "upper"}) == "3"


# -- lists -----------------------------------------------------------------------------


def _deps() -> list[dict[str, Any]]:
    return copy.deepcopy(DEPARTURES["departures"])


def test_filter_sort_and_limit_on_departures() -> None:
    deps = _deps()
    city = c(deps, {"filter": {"field": "direction_name", "equals": "City"}})
    assert [d["scheduled"][11:16] for d in city] == ["00:24", "00:34"]
    not_city = c(deps, {"filter": {"field": "direction_name", "not": "City"}})
    assert len(not_city) == 2
    assert len(c(deps, {"filter": {"field": "direction_name", "matches": "^Mern"}})) == 2
    assert len(c(deps, {"filter": {"field": "platform", "equals": 2}})) == 2  # as text
    assert c(deps, {"filter": {"field": "at_platform", "equals": True}})[0]["platform"] == "1"
    ordered = c(deps, {"sort": "scheduled"})
    assert [d["scheduled"][11:16] for d in ordered] == ["00:14", "00:24", "00:34", "00:44"]
    backward = c(deps, {"sort": "scheduled", "desc": True})
    assert [d["scheduled"][11:16] for d in backward] == ["00:44", "00:34", "00:24", "00:14"]
    # Nulls last, either way round.
    by_estimate = c(deps, {"sort": "estimated"})
    assert by_estimate[-1]["estimated"] is None
    assert c(deps, {"sort": "estimated", "desc": True})[-1]["estimated"] is None
    assert len(c(deps, [{"sort": "scheduled"}, {"limit": 2}])) == 2
    assert deps == DEPARTURES["departures"]  # nothing changed in place


def test_iso_times_sort_as_times_not_as_text() -> None:
    # 09:00 at +11 is 22:00 UTC on the 8th: before 22:30 UTC, though after it as text.
    items = [{"t": "2026-12-08T22:30:00Z"}, {"t": "2026-12-09T09:00:00+11:00"}]
    assert [i["t"] for i in c(items, {"sort": "t"})] == [
        "2026-12-09T09:00:00+11:00",
        "2026-12-08T22:30:00Z",
    ]


def test_sort_on_a_list_of_plain_values() -> None:
    assert c([3, None, 1, 2], {"sort": ""}) == [1, 2, 3, None]
    assert c(["b", "A", "c"], {"sort": "$"}) == ["A", "b", "c"]


def test_fields_with_minus_and_a_convert() -> None:
    got = c(
        _deps(),
        [
            {"sort": "scheduled"},
            {
                "fields": {
                    "due": {"field": "scheduled", "convert": "H:mm"},
                    "leaves": {"field": ["estimated", "scheduled"]},
                    "late": {"minus": ["estimated", "scheduled"], "convert": [{"minutes": True}]},
                    "late_s": {"minus": ["estimated", "scheduled"]},
                    "where": "direction_name",
                }
            },
        ],
    )
    assert [d["due"] for d in got] == ["11:14", "11:24", "11:34", "11:44"]
    assert [d["late"] for d in got] == [3, 1, 0, None]
    assert [d["late_s"] for d in got] == [210, 60, 0, None]
    assert got[3]["leaves"] == "2026-12-09T00:44:00Z"  # no estimate: the timetable
    assert got[0]["where"] == "Mernda"
    # Numbers are a plain difference.
    assert c({"a": 10, "b": 4}, {"fields": {"d": {"minus": ["a", "b"]}}}) == {
        "a": 10,
        "b": 4,
        "d": 6,
    }
    # A replaced field.
    assert c([{"x": 1}], {"fields": {"x": {"field": "x", "convert": {"scale": 10}}}}) == [{"x": 10}]


def test_a_chain_goes_in_order() -> None:
    steps = [
        {"filter": {"field": "direction_name", "equals": "City"}},
        {"sort": "scheduled"},
        {"limit": 1},
        {"fields": {"in": {"field": "estimated", "convert": {"minutes_until": True}}}},
    ]
    assert c(_deps(), steps)[0]["in"] == 15
    assert (
        c(1500, [{"unit": "W>kW"}, {"scale": 2}, {"round": 0}, {"map": {"3": "three"}}]) == "three"
    )
    assert c(300, [{"offset": 5}, {"duration": "words"}, {"case": "upper"}]) == "5 MIN"


# -- nothing there, and the wrong kind of thing ----------------------------------------


def test_null_and_missing_give_null() -> None:
    for step in (
        "H:mm",
        {"minutes_until": True},
        {"relative": True},
        {"duration": "words"},
        {"scale": 2},
        {"unit": "F>C"},
        {"case": "upper"},
        {"truncate": 3},
        {"map": {"a": "b"}, "else": "x"},
        {"filter": {"field": "a", "equals": 1}},
        {"sort": "a"},
        {"limit": 2},
        {"fields": {"a": "b"}},
    ):
        assert c(None, step) is None
    # A missing field in an item is null in that item only.
    assert c([{"t": None}, {}], {"fields": {"due": {"field": "t", "convert": "H:mm"}}}) == [
        {"t": None, "due": None},
        {"due": None},
    ]


def test_a_value_of_the_wrong_kind_is_null() -> None:
    assert c("soon", "H:mm") is None
    assert c("2026-13-45T99:00:00Z", "H:mm") is None
    assert c(True, "H:mm") is None
    assert c("abc", {"scale": 2}) is None
    assert c({"a": 1}, {"scale": 2}) is None
    assert c([1, "x"], {"scale": 2}) == [2, None]
    assert c("abc", {"limit": 2}) is None
    assert c(5, {"sort": ""}) is None
    assert c(5, {"filter": {"field": "a", "equals": 1}}) is None
    assert c({"a": 1}, {"case": "upper"}) is None
    assert c("x", {"regex": ["(", ""]}) is None
    # A bad step is passed over (and warned of); the rest still run.
    assert c(10, [{"scaal": 2}, {"offset": 1}]) == 11


# -- rows ------------------------------------------------------------------------------


def test_rows_of_plain_paths_are_as_they_were() -> None:
    data = {"items": [{"t": "Line one\nLine two", "n": 3, "z": 0}, {"t": None, "n": 4.5}, "bare"]}
    rows = {"text": "t", "detail": "n", "zero": "z", "skip": ""}
    got = native_pictures.widget_value(data, {"field": "items", "rows": rows})
    assert json.dumps(got) == json.dumps(
        [
            {"text": "Line one", "detail": "3", "zero": ""},
            {"text": "", "detail": "4.5", "zero": ""},
            {"text": "bare"},
        ]
    )


def test_rows_with_a_convert_keep_their_type() -> None:
    source = {
        "field": "departures",
        "convert": [{"sort": "scheduled"}, {"limit": 2}],
        "rows": {
            "text": "direction_name",
            "detail": {"field": "scheduled", "convert": "H:mm"},
            "in": {"field": "scheduled", "convert": {"minutes_until": True}},
            "platform": "platform",
        },
    }
    got = native_pictures.widget_value(DEPARTURES, source, zone=MEL, now=NOW)
    assert got == [
        {"text": "Mernda", "detail": "11:14", "in": 4, "platform": "1"},
        {"text": "City", "detail": "11:24", "in": 14, "platform": "2"},
    ]


def test_convert_comes_before_count() -> None:
    source = {
        "field": "departures",
        "convert": {"filter": {"field": "direction_name", "equals": "City"}},
        "count": True,
    }
    assert native_pictures.widget_value(DEPARTURES, source) == 2


# -- warnings ---------------------------------------------------------------------------


def test_problems_name_the_step() -> None:
    said = dict(
        problems(
            [
                "H:mm",
                {"minuts_until": True},
                {"time": "[at"},
                {"time": "H:mm", "tz": "Mars/Olympus"},
                {"unit": "lb>kgs"},
                {"filter": {"field": "x"}},
                {"fields": {"late": {"minus": "estimated"}}},
                {"fields": {"ok": {"field": "a", "convert": [{"scael": 2}]}}},
                {"regex": ["(", ""]},
                {"duration": "weeks"},
            ]
        )
    )
    assert said["[1]"] == 'unknown conversion "minuts_until" (did you mean "minutes_until"?)'
    assert "a [ without its ]" in said["[2]"]
    assert "Mars/Olympus" in said["[3]"]
    assert said["[4]"] == 'unknown unit pair "lb>kgs" (did you mean "lb>kg"?)'
    assert "no test" in said["[5]"]
    assert "minus" in said["[6].fields.late"]
    assert 'unknown conversion "scael"' in said["[7].fields.ok > convert[0]"]
    assert "bad regular expression" in said["[8]"]
    assert "weeks" in said["[9]"]
    assert "[0]" not in said
    assert problems("H:mm") == []
    assert problems({"time": "[Today]"})  # no token in it, only a literal


def test_the_scene_warnings_carry_the_convert_problems() -> None:
    scene = {
        "scene": 0,
        "pages": [{"id": "p", "root": {"type": "text", "bind": "trains"}}],
        "sources": {
            "trains": {
                "widget": "public_transport_times",
                "convert": [{"sort": "scheduled"}, {"limit": 3}, {"minuts_until": True}],
                "rows": {"in": {"field": "x", "convert": {"unit": "F>Q"}}, "bad": {"path": "x"}},
            }
        },
    }
    got = scene_warnings(scene, frozenset())
    assert (
        'sources.trains > convert[2]: unknown conversion "minuts_until" '
        '(did you mean "minutes_until"?)'
    ) in got
    assert any(
        w.startswith("sources.trains > rows.in > convert[0]: unknown unit pair") for w in got
    )
    assert any(w.startswith("sources.trains > rows.bad: ") for w in got)
    # "convert" itself is no unknown key, and a good one says nothing.
    scene["sources"]["trains"] = {"widget": "x", "convert": "H:mm"}
    assert scene_warnings(scene, frozenset()) == []


def test_the_text_keys_that_count_on_the_glass() -> None:
    scene = {
        "scene": 0,
        "data": {"t": "2026-12-09T00:24:00Z"},
        "pages": [
            {
                "id": "p",
                "root": {
                    "type": "col",
                    "children": [
                        {"type": "text", "until": "t", "now": "Due"},
                        {"type": "text", "since": "t"},
                        {"type": "text", "clock_of": "t", "format": "h:mm a"},
                        {"type": "text", "until": "nothing"},
                    ],
                },
            }
        ],
    }
    got = scene_warnings(scene, frozenset())
    assert len(got) == 1 and 'until "nothing" names no value' in got[0]
    # A word in a format is read as tokens on the glass.
    children = scene["pages"][0]["root"]["children"]
    children[2]["format"] = "[Due] H:mm"
    children[3] = {"type": "text", "clock_of": "t", "format": "ddd D MMM, h:mm a"}
    got = scene_warnings(scene, frozenset())
    assert len(got) == 1
    assert 'format "[Due] H:mm" has letters that are no token (e, u)' in got[0]


# -- the guide's example ---------------------------------------------------------------


def _guide_example() -> dict[str, Any]:
    text = native_guide.GUIDE
    start = text.index('\n{\n  "sources"') + 1
    end = text.index("\n}\n", start) + 2
    scene: dict[str, Any] = json.loads(text[start:end])
    return scene


def test_the_guide_has_every_step_and_its_example_works() -> None:
    guide = native_guide.GUIDE
    assert "CONVERTING A SOURCE'S VALUE" in guide
    for step in native_convert.STEPS:
        assert f'"{step}"' in guide, step
    for key in ('"until"', '"since"', '"clock_of"'):
        assert key in guide
    scene = {"scene": 0, **_guide_example()}
    assert scene_warnings(scene, frozenset()) == []
    trains, city = scene["sources"]["trains"], scene["sources"]["city"]
    got = native_pictures.widget_value(DEPARTURES, trains, zone=MEL, now=NOW)
    assert [(t["due"], t["direction_name"]) for t in got] == [
        ("11:14", "Mernda"),
        ("11:24", "City"),
        ("11:34", "City"),
        ("11:44", "Mernda"),
    ]
    assert got[3]["leaves"] == "2026-12-09T00:44:00Z"  # raw, with its zone, for "until"
    assert got[1]["leaves"] == "2026-12-09T00:25:00Z"
    hero = native_pictures.widget_value(DEPARTURES, city, zone=MEL, now=NOW)
    assert len(hero) == 1
    assert hero[0]["leaves"] == "2026-12-09T00:25:00Z" and hero[0]["late"] == 1


def test_a_utc_zone_object_is_taken_too() -> None:
    assert convert("2026-12-09T00:24:00Z", "H:mm", zone=UTC) == "0:24"
