"""Touches played to a native screen, for filming it (app/native_demo.py):
the script, the hour it is allowed for, and what reaches the screen."""

from __future__ import annotations

import json

import pytest
from flask import Flask

from app import native_demo, native_routes
from tests.test_native_routes import SCENE, _parse, _register
from tests.test_native_routes import app as app


def test_a_script_becomes_touches() -> None:
    got = native_demo.parse(
        """
        # a comment, and a blank line above
        0.5 tap 240 120
        2 hold 240,120 0.8
        4.0 swipe 400 240 80 240
        """,
        w=480,
        h=480,
    )
    assert got == [
        {"at": 500, "ms": 90, "x": 240, "y": 120, "x2": 240, "y2": 120},
        {"at": 2000, "ms": 800, "x": 240, "y": 120, "x2": 240, "y2": 120},
        {"at": 4000, "ms": 300, "x": 400, "y": 240, "x2": 80, "y2": 240},
    ]
    assert native_demo.parse("", w=480, h=480) == []


@pytest.mark.parametrize(
    ("script", "said"),
    [
        ("soon tap 1 1", "Line 1: the time should be a number"),
        ("1 poke 1 1", "write tap X Y"),
        ("1 tap 500 10", "off the screen, which is 480 by 480"),
        ("1 hold 10 10 30", "between 0.03 and 10 seconds"),
        ("1 hold 10 10 2\n2 tap 10 10", "A screen has one finger"),
        ("119.95 tap 1 1", "120 seconds at most"),
    ],
)
def test_a_script_that_cannot_be_played_says_why(script: str, said: str) -> None:
    with pytest.raises(native_demo.ScriptError, match=said):
        native_demo.parse(script, w=480, h=480)


def test_it_is_allowed_for_an_hour() -> None:
    native_demo.allow("frame", True, now=1000.0)
    assert native_demo.minutes_left("frame", now=1000.0) == 60
    assert native_demo.minutes_left("frame", now=1000.0 + 3590) == 1
    assert native_demo.minutes_left("frame", now=1000.0 + 3601) == 0
    native_demo.allow("frame", True, now=1000.0)
    native_demo.allow("frame", False)
    assert native_demo.minutes_left("frame", now=1000.0) == 0


def test_touches_reach_the_screen_only_while_demo_is_on(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    play = "/devices/native/sticky/demo/play"
    assert client.post(play, json={"script": "0 tap 10 10"}).status_code == 403

    state = client.post("/devices/native/sticky/demo", json={"on": True}).get_json()
    assert state["minutes"] == 60 and (state["w"], state["h"]) == (800, 480)
    # Allowed, and nothing listening: said, not sent into the air.
    assert client.post(play, json={"script": "0 tap 10 10"}).status_code == 409

    device = app.config["DEVICE_REGISTRY"].get("sticky")
    chunks = native_routes._events(app, device)
    assert next(chunks) == ":ok\n\n"
    while _parse(next(chunks))[0] != "ready":
        pass

    bad = client.post(play, json={"script": "0 tap 9000 10"})
    assert bad.status_code == 400 and "off the screen" in bad.get_json()["error"]
    good = client.post(
        play, json={"script": "0.5 tap 100 200\n1 swipe 700 240 100 240 0.4", "mark": False}
    )
    assert good.get_json() == {"ok": True, "touches": 2, "seconds": 1.4}
    event, data = _parse(next(chunks))
    assert event == "touch" and data["mark"] is False
    assert data["touches"][1] == {"at": 1000, "ms": 400, "x": 700, "y": 240, "x2": 100, "y2": 240}

    # A click in the preview comes as a list; turning Demo off lifts the finger.
    client.post(play, json={"touches": [{"x": 5, "y": 6, "ms": 120}]})
    assert _parse(next(chunks))[1]["touches"][0]["x"] == 5
    assert client.post("/devices/native/sticky/demo", json={"on": False}).get_json()["minutes"] == 0
    assert _parse(next(chunks)) == ("touch", {"touches": []})
    assert client.post(play, json={"script": "0 tap 10 10"}).status_code == 403
    assert json.dumps(client.get("/devices/native/sticky/demo.json").get_json())


def test_demo_shows_where_the_screen_is_touched_until_it_is_turned_off(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    hub = app.config["NATIVE_HUB"]
    client.post("/devices/native/sticky/demo", json={"on": True})
    # Held, so a screen that connects later is told it with the other values.
    assert hub.local("sticky")["_touch_mark"] is True
    client.post("/devices/native/sticky/demo", json={"on": False})
    assert hub.local("sticky")["_touch_mark"] is False
