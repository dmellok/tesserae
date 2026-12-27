"""A control panel as a file somebody else can use (app/native_share.py):
no thing in Home Assistant is named in what goes out, and what comes in is
connected to the receiver's own things."""

from __future__ import annotations

import json
from typing import Any

from flask import Flask

from app import native_routes, native_share
from tests.test_native_routes import _register
from tests.test_native_routes import app as app

SCENE: dict[str, Any] = {
    "scene": 0,
    "pages": [
        {
            "id": "home",
            "root": {
                "type": "col",
                "children": [
                    {
                        "type": "tile",
                        "label": "Desk lamp",
                        "entity": "light.office_desk",
                        "bind": "lamp",
                    },
                    {"type": "toggle", "bind": "lamp", "action": "lamp.toggle"},
                    {"type": "image", "bind": "cam"},
                    {"type": "image", "bind": "logo"},
                ],
            },
        }
    ],
    "data": {"lamp": False},
    "sources": {
        "lamp": {"ha": "light.office_desk"},
        "warm": {"ha": "light.office_desk", "attribute": "color_temp"},
        "hall": {"ha": "light.hall"},
        "cam": {"picture": {"ha": "camera.front_door"}, "every": 30},
        "logo": {"picture": {"file": "logo.png"}},
    },
    "actions": {
        "lamp.toggle": {
            "ha": "light.toggle",
            "on": "light.turn_on",
            "off": "light.turn_off",
            "entity_id": "light.office_desk",
        }
    },
}


def _shared(with_pictures: bool = False) -> dict[str, Any]:
    return native_share.export_panel(
        SCENE,
        name="Office",
        glass=(480, 480, 0),
        version="0.529.0",
        assets={"logo.png": b"png-bytes", "unused.png": b"x"},
        with_pictures=with_pictures,
    )


def test_what_goes_out_names_nothing_of_the_home() -> None:
    doc = _shared()
    text = json.dumps(doc)
    for name in ("office_desk", "front_door", "light.hall"):
        assert name not in text
    # The services an action calls are not things, and stay.
    assert doc["scene"]["actions"]["lamp.toggle"]["ha"] == "light.toggle"
    assert doc["scene"]["actions"]["lamp.toggle"]["entity_id"] == "light.shared_1"
    assert doc["scene"]["sources"]["warm"]["ha"] == "light.shared_1"
    assert [t["id"] for t in doc["things"]] == [
        "camera.shared_1",
        "light.shared_1",
        "light.shared_2",
    ]
    lamp = next(t for t in doc["things"] if t["id"] == "light.shared_1")
    assert {"Desk lamp", "lamp", "warm", "lamp.toggle"} <= set(lamp["used_for"])
    # Pictures stay behind unless they are asked for, and are said to have.
    assert doc["pictures"] == {} and doc["left_out"] == ["logo.png"]
    assert set(_shared(with_pictures=True)["pictures"]) == {"logo.png"}


def test_what_comes_in_is_connected_to_the_receivers_things() -> None:
    doc = native_share.read_shared(json.dumps(_shared()).encode())
    scene = native_share.connect(
        doc,
        {"light.shared_1": "light.kitchen", "camera.shared_1": "not an entity", "x.y": "light.z"},
    )
    assert scene["sources"]["lamp"]["ha"] == "light.kitchen"
    assert scene["actions"]["lamp.toggle"]["entity_id"] == "light.kitchen"
    assert scene["pages"][0]["root"]["children"][0]["entity"] == "light.kitchen"
    # One left unanswered stays a stand-in.
    assert scene["sources"]["hall"]["ha"] == "light.shared_2"
    assert scene["sources"]["cam"]["picture"]["ha"] == "camera.shared_1"
    told = native_share.describe(doc, glass=(800, 480, 1))
    assert told["fits"] is False and told["made_for"] == "480 × 480 lit screen"
    assert told["left_out"] == 1 and len(told["things"]) == 3


def test_a_file_that_is_something_else_is_refused_in_words() -> None:
    for raw, said in (
        (b"\xff\xfe", "not a shared control panel"),
        (b'{"tesserae_bundle": 1}', "holds dashboards"),
        (json.dumps({"tesserae_control_panel": 9, "scene": {}}).encode(), "newer Tesserae"),
        (json.dumps({"tesserae_control_panel": 1}).encode(), "no control panel"),
    ):
        try:
            native_share.read_shared(raw)
        except native_share.ShareError as exc:
            assert said in str(exc)
        else:
            raise AssertionError(raw)


def test_a_panel_is_shared_from_one_screen_and_added_to_it_again(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    saved = client.put("/devices/native/sticky/scene.json", json=SCENE)
    assert saved.status_code == 200, saved.get_data(as_text=True)

    out = client.get("/devices/native/sticky/share.json")
    assert out.status_code == 200
    assert out.headers["Content-Disposition"].endswith('.tesserae-panel.json"')
    shared = out.get_json()
    assert "office_desk" not in out.get_data(as_text=True)

    read = client.post("/devices/native/sticky/share/read", data=out.get_data())
    told = read.get_json()
    assert read.status_code == 200 and told["ok"] and told["fits"] is True
    assert {t["domain"] for t in told["things"]} == {"light", "camera"}
    assert client.post("/devices/native/sticky/share/read", data=b"{}").status_code == 400

    before = {p["id"] for p in native_routes.panels(device)}
    added = client.post(
        "/devices/native/sticky/share/add",
        json={"shared": shared, "things": {"light.shared_1": "light.kitchen"}},
    )
    got = added.get_json()
    assert added.status_code == 200 and got["ok"], added.get_data(as_text=True)
    assert got["id"] not in before and got["url"].endswith("panel=" + got["id"])
    scene = native_routes.load_scene(device, got["id"])
    assert scene["sources"]["lamp"]["ha"] == "light.kitchen"
    # The panel it was shared from is as it was.
    assert native_routes.load_scene(device, "main")["sources"]["lamp"]["ha"] == "light.office_desk"


def test_a_link_to_scan_serves_the_file_for_an_hour_without_a_login(
    app: Flask,
    monkeypatch: Any,
) -> None:
    client = app.test_client()
    _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    made = client.post("/devices/native/sticky/share/link").get_json()
    assert made["ok"] and made["minutes"] == 60 and "/api/v1/shared-panel/" in made["url"]
    path = "/api/v1/shared-panel/" + made["url"].rsplit("/", 1)[1]

    stranger = app.test_client()  # no session
    got = stranger.get(path)
    assert got.status_code == 200
    assert got.headers["Content-Disposition"].endswith('.tesserae-panel.json"')
    assert native_share.read_shared(got.get_data())["things"]
    assert "office_desk" not in got.get_data(as_text=True)
    assert stranger.get("/api/v1/shared-panel/not-a-token").status_code == 404
    # The editor itself stays behind the login.
    assert stranger.get("/devices/native/sticky/share.json").status_code in (302, 401, 403)

    import time as clock

    real = clock.time
    monkeypatch.setattr(native_routes.time, "time", lambda: real() + 3700)
    assert stranger.get(path).status_code == 404


def test_special_sources_and_actions_follow_the_same_replacement() -> None:
    sources = {
        "now": {"ha": "sensor.desk"},
        "past": {"history": "sensor.desk"},
        "tasks": {"todo": "todo.family"},
        "events": {"calendar": "calendar.private"},
        "weather": {"forecast": "weather.garden"},
    }
    shared = native_share.export_panel(
        {
            **SCENE,
            "sources": sources,
            "actions": {"tick": {"todo": "todo.family"}},
            "data": {"history": "chart.local", "todo": "list.local"},
        },
        name="Home",
        glass=(800, 480, 0),
        version="test",
        assets={},
        with_pictures=False,
    )
    for source in sources.values():
        assert next(iter(source.values())) not in json.dumps(shared)
    scene = native_share.connect(
        shared,
        {
            "sensor.shared_1": "sensor.local",
            "todo.shared_1": "todo.local",
            "calendar.shared_1": "light.invalid",
        },
    )
    assert scene["sources"]["past"]["history"] == scene["sources"]["now"]["ha"] == "sensor.local"
    assert scene["sources"]["tasks"]["todo"] == scene["actions"]["tick"]["todo"] == "todo.local"
    assert scene["sources"]["events"]["calendar"] == "calendar.shared_1"
    assert scene["data"] == {"history": "chart.local", "todo": "list.local"}
