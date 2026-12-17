"""A slider bound to a bare light (or fan, cover, media player) reads the
entity's level scaled to the slider's own range (#781). The rule lives in
``app.overlay_sync`` (``slider_key`` / ``slider_level`` and the ``level``
path of ``resolve_slot_value``); these cover the rule and each place that
goes through it: the frame spec, the values slots and the painted value."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import overlay_sync
from app.main import REPO_ROOT, create_app
from app.state.panel_store import Element
from app.touch_regions import substitute_value
from app.touch_spec import build_frame_spec

_STATES: dict[str, dict[str, Any]] = {
    "light.desk": {"state": "on", "attributes": {"brightness": 128}},
    "light.full": {"state": "on", "attributes": {"brightness": 255}},
    "light.hall": {"state": "off", "attributes": {"brightness": None}},
    "light.stale": {"state": "off", "attributes": {"brightness": 200}},
    "light.plug": {"state": "on", "attributes": {"supported_color_modes": ["onoff"]}},
    "light.gone": {"state": "unavailable", "attributes": {}},
    "fan.study": {"state": "on", "attributes": {"percentage": 66}},
    "cover.blind": {"state": "open", "attributes": {"current_position": 40}},
    "media_player.lounge": {"state": "playing", "attributes": {"volume_level": 0.35}},
    "media_player.tv": {"state": "off", "attributes": {}},
    "sensor.temp": {"state": "21.4", "attributes": {"unit_of_measurement": "°C"}},
}


def _get_state(entity_id: str) -> dict[str, Any] | None:
    return _STATES.get(entity_id)


def _read(value_key: str, lo: float = 0, hi: float = 100) -> str | None:
    key = overlay_sync.slider_key(value_key, lo, hi)
    return overlay_sync.resolve_slot_value(key, _get_state)


# -- the rule ---------------------------------------------------------------


def test_light_that_is_on_reads_brightness_in_the_sliders_range() -> None:
    assert overlay_sync.slider_key("ha:light.desk", 0, 100) == "ha:light.desk:level:0:100"
    assert _read("ha:light.desk") == "50.2"  # 128 of 255
    assert _read("ha:light.full") == "100"
    assert _read("ha:light.desk", 0, 255) == "128"
    assert _read("ha:light.desk", 10, 20) == "15.02"
    assert _read("ha:light.desk", -50, 50) == "0.2"


def test_light_that_is_off_reads_the_minimum() -> None:
    assert _read("ha:light.hall") == "0"
    assert _read("ha:light.hall", 10, 20) == "10"
    # Off wins over a brightness the integration left behind.
    assert _read("ha:light.stale") == "0"


def test_light_with_no_brightness_attribute_reads_the_minimum() -> None:
    assert _read("ha:light.plug") == "0"
    assert _read("ha:light.plug", 5, 50) == "5"


def test_unavailable_or_missing_light_has_no_value() -> None:
    assert _read("ha:light.gone") is None
    assert _read("ha:light.nowhere") is None


def test_entity_that_is_not_a_level_domain_keeps_its_key_and_reads_its_state() -> None:
    assert overlay_sync.slider_key("ha:sensor.temp", 0, 100) == "ha:sensor.temp"
    assert _read("ha:sensor.temp") == "21.4"
    assert overlay_sync.slider_key("ha:input_number.target", 0, 30) == "ha:input_number.target"
    assert overlay_sync.slider_level("ha:sensor.temp", 0, 100, _get_state) is None


def test_explicit_attribute_path_is_untouched() -> None:
    key = "ha:light.desk:attributes.brightness"
    assert overlay_sync.slider_key(key, 0, 100) == key
    assert _read(key) == "128"  # raw, unscaled, as before
    assert overlay_sync.slider_key("ha:light.desk:state", 0, 100) == "ha:light.desk:state"
    assert overlay_sync.slider_level(key, 0, 100, _get_state) is None


def test_fan_cover_and_media_player_read_their_own_number() -> None:
    assert _read("ha:fan.study") == "66"
    assert _read("ha:cover.blind") == "40"
    assert _read("ha:media_player.lounge") == "35"
    assert _read("ha:media_player.lounge", 0, 1) == "0.35"
    assert _read("ha:media_player.tv") == "0"  # off, no volume attribute


def test_keys_that_cannot_be_a_level_key_are_left_alone() -> None:
    assert overlay_sync.slider_key("", 0, 100) == ""
    assert overlay_sync.slider_key("ha:light", 0, 100) == "ha:light"
    assert overlay_sync.slider_key("ha:light.desk", 100, 100) == "ha:light.desk"
    assert overlay_sync.slider_key("ha:light.desk", 100, 0) == "ha:light.desk"
    assert overlay_sync.slider_key("ha:light.desk", 0, float("inf")) == "ha:light.desk"
    # Firmware holds 63 characters of key; a longer one would match nothing.
    long_key = "ha:light." + "a" * 45
    assert overlay_sync.slider_key(long_key, 0, 100) == long_key


def test_malformed_level_paths_resolve_to_nothing() -> None:
    for path in ("level", "level:0", "level:a:b", "level:5:5", "level:0:100:1"):
        assert overlay_sync.resolve_slot_value(f"ha:light.desk:{path}", _get_state) is None
    # A domain with no level never resolves one, however the key was made.
    assert overlay_sync.resolve_slot_value("ha:sensor.temp:level:0:100", _get_state) is None


def test_slider_level_is_the_number_to_paint() -> None:
    assert overlay_sync.slider_level("ha:light.desk", 0, 100, _get_state) == pytest.approx(50.2)
    assert overlay_sync.slider_level("ha:light.hall", 0, 100, _get_state) == 0
    assert overlay_sync.slider_level("ha:light.gone", 0, 100, _get_state) is None

    def _boom(_entity_id: str) -> dict[str, Any]:
        raise OSError("no route")

    assert overlay_sync.slider_level("ha:light.desk", 0, 100, _boom) is None


def test_switch_and_slider_on_one_light_each_get_their_own_value() -> None:
    """One values document holds one string per key, so the slider's number
    must not replace the on/off a switch on the same light reads."""
    slots = [
        {"key": "ha:light.desk"},
        {"key": overlay_sync.slider_key("ha:light.desk", 0, 100)},
        {"key": overlay_sync.slider_key("ha:light.desk", 0, 255)},
    ]
    doc = overlay_sync.values_document(slots, ha_get_state=_get_state, now=1.0)
    assert doc["values"] == {
        "ha:light.desk": "on",
        "ha:light.desk:level:0:100": "50.2",
        "ha:light.desk:level:0:255": "128",
    }


# -- the frame spec ---------------------------------------------------------


def _slider(el_id: str, value_key: str, **kw: Any) -> Element:
    return Element(
        id=el_id, kind="slider", x=0, y=0, w=300, h=64, axis="x", value_key=value_key, **kw
    )


def test_frame_spec_gives_a_light_slider_its_level_key() -> None:
    spec = build_frame_spec(
        [
            _slider("light", "ha:light.desk"),
            _slider("wide", "ha:light.desk", value_max=255),
            _slider("path", "ha:light.desk:attributes.brightness"),
            _slider("other", "ha:input_number.target"),
            Element(id="sw", kind="switch", x=0, y=100, w=160, h=80, value_key="ha:light.desk"),
            Element(id="st", kind="stepper", x=0, y=200, w=160, h=80, value_key="ha:light.desk"),
        ]
    )
    keys = {p["id"]: p["value_key"] for p in spec["primitives"]}
    assert keys == {
        "light": "ha:light.desk:level:0:100",
        "wide": "ha:light.desk:level:0:255",
        "path": "ha:light.desk:attributes.brightness",
        "other": "ha:input_number.target",
        "sw": "ha:light.desk",
        "st": "ha:light.desk",
    }


# -- the values slots and the painted value ---------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    a.config["TESTING"] = True
    return a


def test_values_slots_use_the_key_the_spec_gave_the_slider(app: Flask) -> None:
    from app.rest_api import _touch_value_key_slots
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout

    els = [
        Element(id="sw", kind="switch", value_key="ha:light.desk"),
        _slider("sl", "ha:light.desk"),
        _slider("dup", "ha:light.desk"),
        _slider("path", "ha:light.desk:attributes.brightness"),
        _slider("num", "ha:input_number.target"),
    ]
    app.config["PAGE_STORE"].save(
        Page(id="p1", name="T", layout_kind="canvas", canvas=CanvasLayout(els=els))
    )
    slot_keys = [s["key"] for s in _touch_value_key_slots(app, "p1")]
    assert slot_keys == [
        "ha:light.desk",
        "ha:light.desk:level:0:100",
        "ha:light.desk:attributes.brightness",
        "ha:input_number.target",
    ]
    spec_keys = {p["value_key"] for p in build_frame_spec(els)["primitives"]}
    assert spec_keys == set(slot_keys)


def _compose_payloads(app: Flask, els: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    cid = str(client.post("/pages/canvas/new").location.rsplit("/", 1)[1])
    resp = client.post(f"/pages/canvas/c/{cid}/save", json={"els": els})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = client.get(f"/compose/{cid}").get_data(as_text=True)
    return {p["id"]: p for p in (json.loads(m) for m in re.findall(r"data-el='([^']+)'", body))}


def _slider_el(el_id: str, value_key: str, y: int, value_now: float = 65) -> dict[str, Any]:
    return {
        "id": el_id,
        "kind": "slider",
        "x": 0,
        "y": y,
        "w": 300,
        "h": 64,
        "axis": "x",
        "value_min": 0,
        "value_max": 100,
        "value_now": value_now,
        "value_key": value_key,
    }


_COMPOSE_ELS = [
    _slider_el("on", "ha:light.desk", 0),
    _slider_el("off", "ha:light.hall", 80),
    _slider_el("gone", "ha:light.gone", 160),
    _slider_el("path", "ha:light.desk:attributes.brightness", 240),
    _slider_el("num", "ha:sensor.temp", 320),
]


def test_painted_slider_sits_at_the_lights_brightness(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    asked: list[str] = []

    def _get(entity_id: str) -> dict[str, Any]:
        asked.append(entity_id)
        return _STATES[entity_id]

    monkeypatch.setattr(mod, "is_configured", lambda: True)
    monkeypatch.setattr(mod, "get_state", _get)
    by_id = _compose_payloads(app, _COMPOSE_ELS)
    assert by_id["on"]["value_now"] == pytest.approx(50.2)
    assert by_id["off"]["value_now"] == 0
    assert by_id["gone"]["value_now"] == 65  # unavailable: the saved value stays
    assert by_id["path"]["value_now"] == 65  # explicit path: as before
    assert by_id["num"]["value_now"] == 65  # not a level entity: as before
    # Only the bare level entities cost a Home Assistant read.
    assert sorted(asked) == ["light.desk", "light.gone", "light.hall"]
    # The saved binding is what the editor typed, not the wire key.
    assert by_id["on"]["value_key"] == "ha:light.desk"


def test_painted_slider_keeps_its_saved_value_without_home_assistant(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    monkeypatch.setattr(mod, "is_configured", lambda: False)
    by_id = _compose_payloads(app, _COMPOSE_ELS)
    assert {k: v["value_now"] for k, v in by_id.items()} == dict.fromkeys(
        ("on", "off", "gone", "path", "num"), 65
    )


# -- the action "Make this a slider" fills in -------------------------------


def test_brightness_action_gets_the_slide_value_as_a_number() -> None:
    """The action the editor fills in for a light, once ``{value}`` is put in:
    ``brightness_pct`` is the number itself, which Home Assistant requires."""
    action = {
        "action": "ha",
        "domain": "light",
        "service": "turn_on",
        "data": {"brightness_pct": "{value}", "entity_id": "light.desk"},
    }
    filled = substitute_value(action, 50)
    assert filled == {
        "action": "ha",
        "domain": "light",
        "service": "turn_on",
        "data": {"brightness_pct": 50, "entity_id": "light.desk"},
    }
    assert action["data"]["brightness_pct"] == "{value}"  # the saved action is not changed
