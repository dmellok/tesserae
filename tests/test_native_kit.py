"""Native screens: hold pages worked out per entity, and the map of touches (app/native_kit.py)."""

from __future__ import annotations

import copy
from typing import Any

from app import native_kit

LAMP = {
    "entity_id": "light.sofa",
    "state": "on",
    "attributes": {
        "friendly_name": "Sofa",
        "supported_color_modes": ["color_temp", "hs"],
        "hs_color": [210, 60],
        "min_color_temp_kelvin": 2200,
        "max_color_temp_kelvin": 6500,
        "brightness": 128,
    },
}
PLUG = {
    "entity_id": "light.plug",
    "state": "off",
    "attributes": {"friendly_name": "Plug", "supported_color_modes": ["onoff"]},
}


def _types(made: dict[str, Any]) -> list[str]:
    return [
        (card.get("children") or [card])[0]["type"] if card["type"] == "card" else card["type"]
        for card in made["page"]["root"]["children"]
    ]


def test_a_lamp_s_page_follows_what_the_lamp_can_do() -> None:
    made = native_kit.sheet(LAMP, "n1")
    assert made is not None
    assert made["hold"] == {"opens": "n1_more", "mark": True}
    assert made["page"]["id"] == "n1_more" and made["page"]["detail"] is True
    assert _types(made) == ["light", "hue", "hue"]
    assert made["says"] == "Brightness, colour and warmth"
    assert made["actions"]["n1_more.hue"] == {
        "ha": "light.turn_on",
        "entity_id": "light.sofa",
        "value_key": "hs_color",
    }
    assert made["sources"]["n1_more_hue"] == {"ha": "light.sofa", "attribute": "hs_color"}
    warmth = made["page"]["root"]["children"][2]["children"][0]
    assert (warmth["kind"], warmth["min"], warmth["max"]) == ("warmth", 2200, 6500)
    # Three cards on a wide glass: the first takes the top row, no cell is empty.
    assert [c.get("at") for c in made["page"]["root"]["children"]] == [[0, 0], [0, 1], [1, 1]]
    assert made["page"]["root"]["children"][0]["span"] == [2, 1]


def test_paper_names_its_colours_since_it_cannot_show_them() -> None:
    made = native_kit.sheet(LAMP, "n1", ink=True)
    assert made is not None
    assert _types(made) == ["light", "segments", "segments"]
    colours = made["page"]["root"]["children"][1]["children"][0]["options"]
    assert colours[0] == {"label": "Red", "value": [0, 100]} and len(colours) == 3
    warmth = made["page"]["root"]["children"][2]["children"][0]["options"]
    assert [o["value"] for o in warmth] == [2700, 4000, 6000]


def test_simple_controls_and_read_only_devices_get_a_window() -> None:
    made = native_kit.sheet(PLUG, "n1")
    assert made and made["page"]["modal"] and "n1_more.level" not in made["actions"]
    made = native_kit.sheet({"entity_id": "switch.kettle", "state": "on"}, "n1")
    assert made and made["actions"]["n1_more.tap"]["off"] == "switch.turn_off"
    for entity in ("sensor.mode", "lock.door", "alarm_control_panel.home", "binary_sensor.latch"):
        made = native_kit.sheet(
            {
                "entity_id": entity,
                "state": "unavailable",
                "last_changed": "2026-01-01T00:00:00+00:00",
            },
            "n1",
        )
        assert made and made["page"]["modal"] and not made["actions"]
        assert made["sources"]["n1_more_changed"]["elapsed"]
        assert made["sources"]["n1_more_status"]["ha"] == entity


def test_a_player_s_volume_is_scaled_for_home_assistant() -> None:
    made = native_kit.sheet(
        {
            "entity_id": "media_player.kitchen",
            "state": "playing",
            "attributes": {"volume_level": 0.4, "source_list": ["Radio", "Line in"]},
        },
        "m",
        landscape=False,
    )
    assert made is not None
    assert made["data"]["m_more_volume"] == 40
    assert made["actions"]["m_more.volume"]["scale"] == 0.01
    assert made["page"]["root"]["cols"] == 1 and made["page"]["root"]["rows"] == 3


def _scene() -> dict[str, Any]:
    return {
        "scene": 0,
        "touches": "auto",
        "pages": [
            {
                "id": "home",
                "title": "Home",
                "root": {
                    "type": "grid",
                    "cols": 2,
                    "rows": 2,
                    "children": [
                        {
                            "type": "light",
                            "id": "n1",
                            "label": "Sofa",
                            "entity": "light.sofa",
                            "bind": "n1",
                            "action": "n1.tap",
                        },
                        {
                            "type": "light",
                            "id": "n2",
                            "label": "Plug",
                            "entity": "light.plug",
                            "bind": "n2",
                            "action": "n2.tap",
                        },
                        {
                            "type": "toggle",
                            "id": "n3",
                            "label": "Desk",
                            "entity": "light.sofa",
                            "hold": {"action": "n3.scene"},
                        },
                        {
                            "type": "light",
                            "id": "n4",
                            "label": "Hall",
                            "entity": "light.sofa",
                            "hold": False,
                        },
                    ],
                },
            }
        ],
        "sources": {"n1": {"ha": "light.sofa"}},
        "actions": {
            "n1.tap": {
                "ha": "light.toggle",
                "on": "light.turn_on",
                "off": "light.turn_off",
                "entity_id": "light.sofa",
            },
            "n3.scene": {"ha": "scene.turn_on", "entity_id": "scene.reading"},
        },
        "data": {},
    }


def test_tiles_are_given_their_holds_and_a_chosen_one_is_left_alone() -> None:
    scene = _scene()
    states = {"light.sofa": LAMP, "light.plug": PLUG}
    assert native_kit.auto_map(scene, states) == ["n1", "n2"]
    tiles = scene["pages"][0]["root"]["children"]
    assert tiles[0]["hold"] == {"opens": "n1_more", "mark": True} and tiles[0]["hold_auto"] is True
    assert tiles[1]["hold"]["opens"] == "n2_more"
    assert tiles[2]["hold"] == {"action": "n3.scene"}
    assert tiles[3]["hold"] is False
    assert [p["id"] for p in scene["pages"]] == ["home", "n1_more", "n2_more"]
    # Doing it again changes nothing: the page is rebuilt, not added twice.
    once = copy.deepcopy(scene)
    assert native_kit.auto_map(scene, states) == ["n1", "n2"]
    assert scene == once
    # A lamp that loses its colours keeps its power controls only.
    native_kit.auto_map(scene, {"light.sofa": {**PLUG, "entity_id": "light.sofa"}})
    assert {p["id"] for p in scene["pages"]} == {"home", "n1_more", "n2_more"}
    assert {k for k in scene["actions"] if k.startswith("n1_more.")} == {"n1_more.tap"}
    assert "n1_more_hue" not in scene["data"] and "n1_more_hue" not in scene["sources"]


def test_a_tile_keeps_what_it_has_while_home_assistant_is_away() -> None:
    scene = _scene()
    native_kit.auto_map(scene, {"light.sofa": LAMP})
    # The missing plug still has a read-only status window.
    assert scene["sources"]["n2_more_status"]["ha"] == "light.plug"
    assert not any(key.startswith("n2_more.") for key in scene["actions"])
    before = copy.deepcopy(scene)
    assert native_kit.auto_map(scene, {}) == []
    assert scene == before


def test_the_map_says_each_touch_in_words() -> None:
    scene = _scene()
    native_kit.auto_map(scene, {"light.sofa": LAMP})
    rows = {row["id"]: row for row in native_kit.touch_map(scene)}
    assert rows["n1"]["tap"] == "Switches it on or off"
    assert rows["n1"]["hold"] == "Opens its controls: brightness, colour and warmth"
    assert rows["n3"]["hold"] == "Turn on: scene.reading"
    # The pages a hold opens are not listed as tiles of their own.
    assert all(row["page"] == "home" for row in rows.values())


def test_a_hold_page_is_in_its_tile_s_colour() -> None:
    scene = _scene()
    scene["pages"][0]["root"]["children"][0]["accent"] = "@sofa_colour"
    native_kit.auto_map(scene, {"light.sofa": LAMP})
    page = next(p for p in scene["pages"] if p["id"] == "n1_more")
    assert page["root"]["accent"] == "@sofa_colour"


def test_the_map_says_what_is_done_on_the_glass() -> None:
    scene = _scene()
    scene["pages"][0]["root"]["children"] += [
        {"type": "box", "id": "up", "do": {"set": "level", "by": 5, "max": 100}},
        {"type": "icon", "id": "src", "icon": "plus", "do": {"set": "source", "cycle": ["a", "b"]}},
        {"type": "dial", "id": "heat", "bind": "target", "action": "n3.scene"},
    ]
    rows = {row["id"]: row for row in native_kit.touch_map(scene)}
    assert rows["up"]["tap"] == "Steps level by 5"
    assert rows["src"]["tap"] == "Turns source to the next of 2"
    assert rows["heat"]["tap"] == "Turn to set"
