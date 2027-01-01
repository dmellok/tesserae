"""Native devices: the scene, the value stream and actions (app/native_routes.py)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import native_credits, native_routes
from app.main import REPO_ROOT, create_app

SCENE: dict[str, Any] = {
    "scene": 0,
    "pages": [{"id": "home", "root": {"type": "toggle", "bind": "lamp", "action": "lamp.toggle"}}],
    "data": {"lamp": False, "note": "hello"},
    "actions": {"lamp.toggle": {"set": "lamp"}},
}


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    a.config["TESTING"] = True
    a.config["SETTINGS_STORE"].patch_section("experiments", {"native_screens": True})
    return a


def _register(app: Flask, client: FlaskClient) -> dict[str, str]:
    """An admin session on `client`, a registered device, and its auth header."""
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": "sticky", "kind": "esp32_client", "panel_w": 800, "panel_h": 480}
        ),
    )
    assert resp.status_code == 201
    token = app.config["DEVICE_REGISTRY"].get("sticky").manifest["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _quiet_now(app: Flask, *, sleep: bool, touch_off: bool, inside: bool = True) -> None:
    """A quiet window for every device: one it is inside now (began an hour
    ago, ends in two), or one that opens in two hours."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    start = now - timedelta(hours=1) if inside else now + timedelta(hours=2)
    end = now + timedelta(hours=2) if inside else now + timedelta(hours=3)
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "timezone": "UTC",
            "quiet_hours_enabled": True,
            "quiet_hours_start": start.strftime("%H:%M"),
            "quiet_hours_end": end.strftime("%H:%M"),
            "quiet_hours_sleep": sleep,
            "quiet_hours_touch_off": touch_off,
        },
    )


def _native_heartbeat_config(app: Flask) -> dict[str, Any]:
    client = app.test_client()
    auth = _register(app, client)
    assert (
        client.post("/devices/native/sticky/enabled.json", json={"enabled": True}).status_code
        == 200
    )
    resp = client.post("/api/v1/device/sticky/status", headers=auth, json={})
    assert resp.status_code == 200
    config = resp.get_json()["config"]
    assert isinstance(config, dict)
    return config


def test_a_scene_sleeps_through_quiet_hours_and_is_told_touch_is_off(app: Flask) -> None:
    """A screen drawing a scene takes its sleep from the config block, which
    carried the scene's own pace and nothing of quiet hours, and it wakes to a
    tap whatever touch_enabled says: it checked in and answered a finger all
    night (firmware #157)."""
    _quiet_now(app, sleep=True, touch_off=True)
    config = _native_heartbeat_config(app)
    scene_pace = native_routes.wake_every_s(native_routes.DEFAULT_SCENE)
    # To the end of the window, two hours off, and not the scene's pace.
    assert config["sleep_interval_s"] > scene_pace
    assert 2 * 3600 - 120 <= config["sleep_interval_s"] <= 2 * 3600 + 120
    assert config["touch_quiet"] is True


@pytest.mark.parametrize("touch_off", [False, True])
def test_a_scene_does_not_wake_in_quiet_hours_that_start_first(
    app: Flask, monkeypatch: pytest.MonkeyPatch, touch_off: bool
) -> None:
    """The window opens in two hours and the scene wakes in two and a half:
    it sleeps to the end, an hour later (#797). To turn touch off the screen
    has to be told inside the window, so then it keeps that wake."""
    pace = 9000
    monkeypatch.setattr(native_routes, "wake_every_s", lambda _scene: pace)
    _quiet_now(app, sleep=True, touch_off=touch_off, inside=False)
    asleep = _native_heartbeat_config(app)["sleep_interval_s"]
    if touch_off:
        assert asleep == pace
    else:
        assert 3 * 3600 - 120 <= asleep <= 3 * 3600 + 120


def test_a_scene_keeps_its_pace_and_its_touch_when_quiet_hours_do_not_ask(app: Flask) -> None:
    _quiet_now(app, sleep=False, touch_off=False)
    config = _native_heartbeat_config(app)
    assert config["sleep_interval_s"] == native_routes.wake_every_s(native_routes.DEFAULT_SCENE)
    assert "touch_quiet" not in config


def test_a_scene_keeps_its_pace_outside_the_quiet_window(app: Flask) -> None:
    _quiet_now(app, sleep=True, touch_off=True, inside=False)
    config = _native_heartbeat_config(app)
    assert config["sleep_interval_s"] == native_routes.wake_every_s(native_routes.DEFAULT_SCENE)
    assert "touch_quiet" not in config


def _parse(chunk: str) -> tuple[str, Any]:
    name, _, rest = chunk.partition("\n")
    return name[7:], json.loads(rest.partition("data: ")[2].strip())


def test_scene_needs_the_device_token(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    assert client.get("/api/v1/device/sticky/native/scene").status_code == 401
    resp = client.get("/api/v1/device/sticky/native/scene", headers=auth)
    assert resp.status_code == 200
    # The scene, and which of the screen's panels it is.
    assert resp.get_json() == {
        **native_routes.DEFAULT_SCENE,
        "_panel": "main",
        "_name": "ESP32 client (sticky)",
        "_credits": native_credits.shown(),
    }


def test_editor_saves_a_scene_and_refuses_one_without_pages(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    bad = client.put("/devices/native/sticky/scene.json", json={"pages": []})
    assert bad.status_code == 400
    assert "no pages" in bad.get_json()["error"]
    ok = client.put("/devices/native/sticky/scene.json", json=SCENE)
    assert ok.status_code == 200
    assert ok.get_json()["ok"] is True and ok.get_json()["connected"] is False
    handed = client.get("/api/v1/device/sticky/native/scene", headers=auth).get_json()
    assert handed == {
        **SCENE,
        "_panel": "main",
        "_name": "ESP32 client (sticky)",
        "_credits": native_credits.shown(),
    }
    assert client.get("/devices/native/sticky").status_code == 200


def test_stream_says_held_values_then_what_changes(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    hub = app.config["NATIVE_HUB"]
    hub.set_local("sticky", "note", "first")

    stream = native_routes._events(app, device)
    assert next(stream) == ":ok\n\n"  # at once, so the response's headers go out
    assert _parse(next(stream)) == ("value", {"key": "note", "value": "first"})
    assert _parse(next(stream)) == ("ready", {})  # every value said: a waking device may sleep
    assert hub.connected("sticky")

    hub.set_local("sticky", "note", "second")
    assert _parse(next(stream)) == ("value", {"key": "note", "value": "second"})

    hub.publish("sticky", "scene", {})
    assert _parse(next(stream))[0] == "scene"
    # After a new scene every value is said again.
    assert _parse(next(stream)) == ("value", {"key": "note", "value": "second"})
    assert _parse(next(stream))[0] == "ready"
    stream.close()
    assert not hub.connected("sticky")


def test_a_new_stream_ends_the_one_before(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    hub = app.config["NATIVE_HUB"]
    hub.set_local("sticky", "a", 1)
    first = native_routes._events(app, device)
    assert [next(first), _parse(next(first))[0]] == [":ok\n\n", "value"]
    second = native_routes._events(app, device)
    next(second)
    assert [_parse(chunk)[0] for chunk in first] == [
        "ready"
    ]  # what it had left to say, then it ends
    assert hub.connected("sticky")
    second.close()


def test_action_sets_a_held_value_and_an_unknown_one_is_refused(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    ok = client.post(
        "/api/v1/device/sticky/native/action",
        headers=auth,
        json={"id": "lamp.toggle", "value": True},
    )
    assert ok.status_code == 200
    assert app.config["NATIVE_HUB"].local("sticky") == {"lamp": True}
    values = client.get("/devices/native/sticky/values.json").get_json()
    assert values["values"] == {"lamp": True}

    unknown = client.post(
        "/api/v1/device/sticky/native/action", headers=auth, json={"id": "nope", "value": None}
    )
    assert unknown.status_code == 422
    assert client.post("/api/v1/device/sticky/native/action", json={"id": "x"}).status_code == 401


def test_home_assistant_states_become_scene_values() -> None:
    f = native_routes._from_ha
    assert f({"state": "21.5"}, None) == 21.5
    assert f({"state": "46"}, None) == 46
    assert f({"state": "on"}, None) == "on"
    assert f({"state": "unavailable"}, None) is None
    assert f({"state": "on", "attributes": {"brightness": 128}}, "brightness") == 128
    assert f(None, None) is None


def test_entities_are_empty_without_home_assistant(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    got = client.get("/devices/native/sticky/entities.json").get_json()
    assert got == {"configured": False, "entities": []}


def test_off_by_default_and_each_device_is_turned_on_by_itself(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)

    def heartbeat_config() -> dict[str, Any]:
        resp = client.post("/api/v1/device/sticky/status", headers=auth, json={})
        assert resp.status_code == 200
        config = resp.get_json()["config"]
        assert isinstance(config, dict)
        return config

    # Never turned on: the heartbeat says nothing of it.
    assert "native" not in heartbeat_config()
    assert (
        client.post("/devices/native/sticky/enabled.json", json={"enabled": "yes"}).status_code
        == 400
    )
    assert (
        client.post("/devices/native/sticky/enabled.json", json={"enabled": True}).status_code
        == 200
    )
    on = heartbeat_config()
    assert on["native"] is True
    # Drawing a scene, it is told how long that scene lets it sleep.
    assert on["sleep_interval_s"] == native_routes.wake_every_s(native_routes.DEFAULT_SCENE)
    client.post("/devices/native/sticky/enabled.json", json={"enabled": False})
    off = heartbeat_config()
    assert off["native"] is False
    assert off.get("sleep_interval_s") != native_routes.WAKE_DEFAULT_S

    # The experiment off: the routes are gone, and a device that was on is told to stop.
    client.post("/devices/native/sticky/enabled.json", json={"enabled": True})
    app.config["SETTINGS_STORE"].patch_section("experiments", {"native_screens": False})
    assert client.get("/api/v1/device/sticky/native/scene", headers=auth).status_code == 404
    assert client.get("/devices/native/sticky").status_code == 404
    assert heartbeat_config()["native"] is False


def test_editor_hears_what_the_firmware_can_do(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)

    def firmware() -> Any:
        return client.get("/devices/native/sticky/values.json").get_json()["firmware"]

    assert firmware() is None  # no heartbeat yet
    client.post("/api/v1/device/sticky/status", headers=auth, json={})
    assert firmware() == {"native": False, "store": None}  # a build without the native screen
    client.post(
        "/api/v1/device/sticky/status", headers=auth, json={"native": 0, "native_store": False}
    )
    assert firmware() == {"native": True, "store": False}  # it can draw, but cannot keep its page


def test_pictures_come_out_in_the_glass_s_own_form() -> None:
    import io

    from PIL import Image

    from app import native_pictures

    shade = Image.linear_gradient("L").resize((40, 20)).convert("RGB")
    png = io.BytesIO()
    shade.save(png, "PNG")

    four = native_pictures.to_glass(png.getvalue(), 40, 20, 4, cover=False)
    assert four == shade.convert("L").tobytes()
    two = native_pictures.to_glass(png.getvalue(), 40, 20, 2, cover=False)
    assert set(two) == {0, 255}
    # Both grayscale targets composite the full source precision before quantising.
    sixteen = native_pictures.to_glass(png.getvalue(), 40, 20, 16, cover=False)
    assert sixteen == four
    lit = native_pictures.to_glass(png.getvalue(), 16, 16, 0, cover=True)  # cropped to fill
    assert len(lit) == 16 * 16 * 2


def test_a_picture_needs_a_source_and_a_size(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    scene = {**SCENE, "sources": {"week": {"picture": {"page": "nope"}}}}
    client.put("/devices/native/sticky/scene.json", json=scene)
    assert client.get("/api/v1/device/sticky/native/image/week", headers=auth).status_code == 400
    missing = client.get("/api/v1/device/sticky/native/image/lamp?w=64&h=64", headers=auth)
    assert missing.status_code == 404
    # The word a device is sent for a rendered picture changes with the clock.
    values = client.get("/devices/native/sticky/values.json").get_json()["values"]
    assert str(values["week"]).startswith("t")
    listing = client.get("/devices/native/sticky/tesserae.json").get_json()
    assert isinstance(listing["pages"], list) and len(listing["widgets"]) > 0


def test_a_key_can_say_what_it_sets(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    scene = {**SCENE, "actions": {"blind.up": {"set": "blind", "to": "open"}}}
    client.put("/devices/native/sticky/scene.json", json=scene)
    ok = client.post(
        "/api/v1/device/sticky/native/action", headers=auth, json={"id": "blind.up", "value": None}
    )
    assert ok.status_code == 200
    assert app.config["NATIVE_HUB"].local("sticky") == {"blind": "open"}


def test_preview_reads_the_sources_it_is_given(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    # No Home Assistant here: a source cannot be read, and is left out.
    got = client.post(
        "/devices/native/sticky/preview.json", json={"sources": {"t": {"ha": "sensor.t"}}}
    )
    assert got.status_code == 200
    assert got.get_json()["values"] == {}
    bad = client.post("/devices/native/sticky/picture", json={"source": {"ha": "x"}, "w": 8})
    assert bad.status_code == 400


def test_a_lit_screen_can_be_turned(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """How a lit screen hangs is the screen's own setting: the scene it is
    handed says it, and the glass the editor and the pictures go by stands up
    for a quarter turn. Paper is not turned."""
    client = app.test_client()
    auth = _register(app, client)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    # The test's screen is paper: it cannot be turned here.
    assert client.post("/devices/native/sticky/turn", json={"turn": 90}).status_code == 400
    assert native_routes.device_turn(device) == 0

    lit = native_routes._glass
    monkeypatch.setattr(
        native_routes,
        "_glass",
        lambda d: (
            lambda w, h, _k: (
                (h, w, 0) if native_routes._state(d).get("turn") in (90, 270) else (w, h, 0)
            )
        )(*lit(d)),
    )
    assert client.post("/devices/native/sticky/turn", json={"turn": 45}).status_code == 400
    got = client.post("/devices/native/sticky/turn", json={"turn": 90}).get_json()
    assert got == {"ok": True, "turn": 90, "w": 480, "h": 800}
    handed = client.get("/api/v1/device/sticky/native/scene", headers=auth).get_json()
    assert handed["_turn"] == 90
    page = client.get("/devices/native/sticky").get_data(as_text=True)
    assert 'data-glass-w="480"' in page and 'value="90" selected' in page
    # Back as it is made: nothing is said of it.
    assert client.post("/devices/native/sticky/turn", json={"turn": 0}).get_json()["w"] == 800
    assert "_turn" not in client.get("/api/v1/device/sticky/native/scene", headers=auth).get_json()


def test_an_agent_building_a_control_panel_can_be_followed(app: Flask) -> None:
    """Each MCP call about a control panel says which one, with the address
    of its editor, so the follow toast can go there and an open editor knows
    the save was its own panel's. A call that names no panel means the one
    the screen draws; one that makes a new panel is told its id."""
    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    client.put("/api/mcp/native/sticky/scene", json={"scene": SCENE})
    made = client.put("/api/mcp/native/sticky/scene", json={"scene": SCENE, "new_panel": "Hall"})
    new_id = made.get_json()["panel"]
    client.get("/api/mcp/native/nobody/scene")
    steps = client.get("/agent/activity.json").get_json()["steps"]
    first, second, lost = steps[-3], steps[-2], steps[-1]
    assert first["label"] == "Write control panel" and first["device_id"] == "sticky"
    assert first["panel"] == "main"
    assert first["open_url"] == "/devices/native/sticky?panel=main"
    assert first["page_name"].startswith("Control panel on ")
    assert second["panel"] == new_id and second["open_url"].endswith("?panel=" + new_id)
    assert second["page_name"].startswith("Hall on ")
    # A screen that is not there is narrated and leads nowhere.
    assert lost["status"] == "error" and lost["device_id"] is None and "open_url" not in lost
    # The editor carries the toast, and says which panel it has open.
    page = client.get("/devices/native/sticky?panel=" + new_id).get_data(as_text=True)
    assert 'id="agent-follow"' in page
    assert f'data-device-id="sticky" data-panel-id="{new_id}"' in page


def test_an_agent_reads_and_writes_a_scene(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    guide = client.get("/api/mcp/native/guide")
    assert guide.status_code == 200
    assert "PARTS" in guide.get_json()["guide"]
    saved = client.put("/api/mcp/native/sticky/scene", json={"scene": SCENE})
    assert saved.status_code == 200
    assert client.get("/api/mcp/native/sticky/scene").get_json()["scene"] == SCENE
    assert saved.get_json()["enabled"] is False  # saving alone leaves it on dashboards
    on = client.put("/api/mcp/native/sticky/scene", json={"scene": SCENE, "enabled": True})
    assert on.get_json()["enabled"] is True
    # An open editor sees the save: the mark it watches has moved.
    before = client.get("/devices/native/sticky/values.json").get_json()["scene_mark"]
    changed = {**SCENE, "data": {"lamp": True}}
    client.put("/api/mcp/native/sticky/scene", json={"scene": changed})
    assert client.get("/devices/native/sticky/values.json").get_json()["scene_mark"] != before
    assert client.put("/api/mcp/native/sticky/scene", json={"scene": {}}).status_code == 422
    assert client.get("/api/mcp/native/nobody/scene").status_code == 404


def test_the_daily_heartbeat_says_how_far_native_screens_are_taken_up(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    settings = app.config["SETTINGS_STORE"]
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    assert native_routes.usage(settings, [device]) == {
        "native_on": True,
        "native": False,
        "native_custom": False,
        "native_face": False,
    }
    grid = {"scene": 0, "pages": [{"id": "p", "root": {"type": "grid", "children": []}}]}
    client.put("/devices/native/sticky/scene.json", json=grid)
    client.post("/devices/native/sticky/enabled.json", json={"enabled": True})
    assert native_routes.usage(settings, [device])["native"] is True
    assert native_routes.usage(settings, [device])["native_custom"] is False
    drawn = {"scene": 0, "pages": [{"id": "p", "root": {"type": "box", "children": []}}]}
    client.put("/devices/native/sticky/scene.json", json=drawn)
    assert native_routes.usage(settings, [device])["native_custom"] is True
    assert not native_routes.usage(settings, [device])["native_face"]
    client.put(
        "/devices/native/sticky/scene.json",
        json={**drawn, "sources": {"n2_nw_pic": {"picture": {"widget": "demo", "field": "img"}}}},
    )
    assert native_routes.usage(settings, [device])["native_face"]
    settings.patch_section("experiments", {"native_screens": False})
    assert native_routes.usage(settings, [device]) == {
        "native_on": False,
        "native": False,
        "native_custom": False,
        "native_face": False,
    }


def test_a_change_home_assistant_announces_reaches_only_the_devices_that_read_it() -> None:
    hub = native_routes.NativeHub()
    kitchen, hall = hub.subscribe("kitchen"), hub.subscribe("hall")
    hub.watch("kitchen", {"light.kitchen"})
    hub.watch("hall", {"light.hall"})
    assert hub.live_state("light.kitchen") == (False, None)  # no session yet: ask instead
    hub.live_snapshot([{"entity_id": "light.kitchen", "state": "off"}])
    assert kitchen.get_nowait() == ("poll", None) and hall.get_nowait() == ("poll", None)
    hub.live_change("light.kitchen", {"entity_id": "light.kitchen", "state": "on"})
    assert kitchen.get_nowait() == ("poll", None)
    assert hall.empty()
    assert hub.live_state("light.kitchen") == (True, {"entity_id": "light.kitchen", "state": "on"})
    hub.live_lost()
    assert hub.live_state("light.kitchen") == (False, None)


def test_a_scene_names_the_entities_it_reads() -> None:
    scene = {
        "sources": {
            "a": {"ha": "sensor.a", "attribute": "x"},
            "b": {"todo": "todo.b"},
            "c": {"picture": {"ha": "media_player.c"}},
            "d": {"picture": {"page": "abc"}},
        }
    }
    assert native_routes.scene_entities(scene) == {"sensor.a", "todo.b", "media_player.c"}


def test_history_is_evenly_spaced_and_holds_the_last_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta

    from app import native_pictures

    now = datetime.now(UTC)
    rows = [
        {"state": "10", "last_changed": (now - timedelta(hours=30)).isoformat()},
        {"state": "unavailable", "last_changed": (now - timedelta(hours=20)).isoformat()},
        {"state": "20", "last_changed": (now - timedelta(hours=12)).isoformat()},
        {"state": "30.5", "last_changed": (now - timedelta(hours=1)).isoformat()},
    ]

    class Core:
        def history(self, entity_id: str, hours: int = 24) -> list[dict[str, str]]:
            return rows

    monkeypatch.setattr(native_pictures, "_ha", lambda app: Core())
    points = native_pictures.history_points(Flask(__name__), "sensor.t", hours=24, points=5)
    assert points == [10.0, 10.0, 20.0, 20.0, 30.5]
    assert native_routes.scene_entities({"sources": {"h": {"history": "sensor.t"}}}) == {"sensor.t"}
    # Without "detail" a source still gives that very list, for older firmware.
    source = {"history": "sensor.t", "hours": 24, "points": 5}
    assert native_pictures.history_value(Flask(__name__), "sensor.t", source) == points


def _ago(hours: float) -> str:
    from datetime import UTC, datetime, timedelta

    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


class _HistoryCore:
    """Home Assistant's history and statistics, as a graph source reads them."""

    def __init__(self, rows: list[dict[str, Any]], stats: Any = None) -> None:
        self.rows, self.stats = rows, stats
        self.asked: list[tuple[str, int]] = []

    def history(self, entity_id: str, hours: int = 24) -> list[dict[str, Any]]:
        self.asked.append(("history", hours))
        return self.rows

    def statistics(self, entity_id: str, hours: int = 24) -> list[dict[str, Any]]:
        self.asked.append(("statistics", hours))
        if isinstance(self.stats, Exception):
            raise self.stats
        return list(self.stats or [])


def test_a_detailed_history_has_its_times_buckets_and_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import native_pictures

    core = _HistoryCore(
        [
            {"state": "10", "last_changed": _ago(30)},
            {"state": "14", "last_changed": _ago(20)},
            {"state": "12", "last_changed": _ago(19)},
            {"state": "unavailable", "last_changed": _ago(15)},
            {"state": "heat", "last_changed": _ago(13)},  # a word, passed over
            {"state": "20", "last_changed": _ago(8)},
            {"state": "25", "last_changed": _ago(5)},
            {"state": "22", "last_changed": _ago(3)},
        ]
    )
    monkeypatch.setattr(native_pictures, "_ha", lambda app: core)
    before = time.time()
    got = native_pictures.history_value(
        Flask(__name__), "sensor.t", {"history": "sensor.t", "points": 5, "detail": True}
    )
    assert set(got) == {"from", "to", "points", "min", "max"}
    assert abs(got["to"] - before) < 5 and got["to"] - got["from"] == pytest.approx(
        24 * 3600, abs=1
    )
    # Each point is the last reading at or before its moment; null where the
    # entity was unavailable; min and max are what the stretch since the
    # moment before held, or the point where nothing was read in it.
    assert got["points"] == [10.0, 12.0, None, 20.0, 22.0]
    assert got["min"] == [10.0, 12.0, None, 20.0, 22.0]
    assert got["max"] == [10.0, 14.0, None, 20.0, 25.0]
    # A day is read from the raw states, never from the statistics.
    assert core.asked == [("history", 24)]


def test_on_and_off_states_graph_as_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import native_pictures

    core = _HistoryCore(
        [
            {"state": "off", "last_changed": _ago(30)},
            {"state": "on", "last_changed": _ago(10)},
            {"state": "off", "last_changed": _ago(4)},
            {"state": "on", "last_changed": _ago(3)},
            {"state": "off", "last_changed": _ago(1)},
        ]
    )
    monkeypatch.setattr(native_pictures, "_ha", lambda app: core)
    got = native_pictures.history_detail(Flask(__name__), "binary_sensor.door", 24, 5)
    assert got["points"] == [0.0, 0.0, 0.0, 1.0, 0.0]
    assert got["max"][-1] == 1.0 and got["min"][-1] == 0.0
    words = {
        "on": 1.0,
        "off": 0.0,
        "open": 1.0,
        "closed": 0.0,
        "home": 1.0,
        "not_home": 0.0,
        "true": 1.0,
        "false": 0.0,
        "detected": 1.0,
        "clear": 0.0,
        "locked": 1.0,
        "unlocked": 0.0,
    }
    for word, number in words.items():
        assert native_pictures._reading(word) == (True, number)
    assert native_pictures._reading("unknown") == (True, None)
    assert native_pictures._reading("heat") == (False, None)


def test_a_long_history_is_read_from_the_statistics(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import native_pictures

    now = time.time()
    hours = [
        {"start": now - 72 * 3600 + k * 3600 - 1, "mean": k, "min": k - 1, "max": k + 1}
        for k in range(72)
    ]
    core = _HistoryCore([], hours)
    monkeypatch.setattr(native_pictures, "_ha", lambda app: core)
    got = native_pictures.history_detail(Flask(__name__), "sensor.t", 72, 4)
    assert core.asked == [("statistics", 72)]
    # The mean of the hours each stretch touches, their lowest and highest.
    assert got["points"][0] == 0.0 and got["min"][0] == -1.0 and got["max"][0] == 1.0
    assert got["points"][1] == 12.0 and got["min"][1] == -1.0 and got["max"][1] == 25.0
    assert got["points"][3] == 59.5 and got["min"][3] == 47.0 and got["max"][3] == 72.0
    # Milliseconds, as newer Home Assistant says them, read the same.
    core.stats = [{**h, "start": h["start"] * 1000} for h in hours]
    assert native_pictures.history_detail(Flask(__name__), "sensor.t", 72, 4) == got


def test_a_long_history_without_statistics_reads_the_raw_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import native_pictures

    rows = [{"state": "5", "last_changed": _ago(100)}, {"state": "7", "last_changed": _ago(10)}]
    for stats in ([], RuntimeError("no recorder")):
        core = _HistoryCore(rows, stats)
        monkeypatch.setattr(native_pictures, "_ha", lambda app, c=core: c)
        got = native_pictures.history_detail(Flask(__name__), "binary_sensor.t", 24 * 7, 3)
        assert core.asked == [("statistics", 168), ("history", 168)]
        assert got["points"] == [5.0, 5.0, 7.0]
    # A gap in the statistics is a gap, the hour not yet summed up is not.
    now = time.time()
    core = _HistoryCore([], [{"start": now - 72 * 3600 - 1, "mean": 3.0}])
    monkeypatch.setattr(native_pictures, "_ha", lambda app: core)
    got = native_pictures.history_detail(Flask(__name__), "sensor.t", 72, 4)
    assert got["points"] == [3.0, 3.0, None, None]
    core.stats = [{"start": now - 2.5 * 3600, "mean": 3.0}]
    got = native_pictures.history_detail(Flask(__name__), "sensor.t", 72, 400)
    assert got["points"][0] is None and got["points"][-1] == 3.0
    assert got["points"].count(None) > 350


def test_a_history_source_is_held_within_bounds() -> None:
    from app import native_pictures

    window = native_pictures.history_window
    # The detailed form: an hour to ninety days, two to four hundred points.
    assert window({"hours": 99999, "points": 1, "detail": True}) == (24 * 90, 2, True)
    assert window({"hours": -3, "points": 9999, "detail": True}) == (1, 400, True)
    # The list keeps the bounds it always had.
    assert window({"hours": 99999, "points": 9999}) == (24 * 14, 200, False)
    # Nothing, nought or nonsense is the default; only true asks for detail.
    assert window({"hours": "abc", "points": 0, "detail": "yes"}) == (24, 48, False)
    assert window({}) == (24, 48, False)


def test_a_detailed_history_is_cached_apart_from_the_list(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    calls: list[dict[str, Any]] = []

    def value(_app: Flask, entity: str, source: dict[str, Any]) -> Any:
        calls.append(source)
        return {"points": [1, 2]} if source.get("detail") else [1, 2]

    monkeypatch.setattr(native_pictures, "history_value", value)
    plain = {"history": "sensor.t", "hours": 24, "points": 48}
    detail = {**plain, "detail": True}
    assert native_routes._source_value(app, object(), plain) == (True, [1, 2])
    assert native_routes._source_value(app, object(), detail) == (True, {"points": [1, 2]})
    # Asked again inside the time it is good for, neither is read again; a
    # number written as text names the same reading.
    assert native_routes._source_value(app, object(), dict(detail)) == (True, {"points": [1, 2]})
    assert native_routes._source_value(app, object(), {**plain, "points": "48"})[0]
    assert len(calls) == 2
    assert native_routes._source_value(app, object(), {**detail, "hours": 72})[0]
    assert len(calls) == 3


def test_a_convert_on_history_and_ha_comes_after_the_cache_and_the_source_s_own(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    calls: list[str] = []

    def value(_app: Flask, entity: str, source: dict[str, Any]) -> Any:
        calls.append(entity)
        return [68, 86]

    monkeypatch.setattr(native_pictures, "history_value", value)
    plain = {"history": "sensor.f", "hours": 24, "points": 48}
    assert native_routes._source_value(app, object(), plain) == (True, [68, 86])
    celsius = {**plain, "convert": {"unit": "F>C"}}
    assert native_routes._source_value(app, object(), celsius) == (True, [20, 30])
    assert calls == ["sensor.f"]  # the reading is shared, the convert is not cached

    class Ha:
        def get_state(self, entity: str) -> dict[str, Any]:
            return {"state": "on", "attributes": {"brightness": 128}}

    lamp = {"ha": "light.x", "attribute": "brightness", "percent_of": 255}
    assert native_routes._source_value(app, Ha(), lamp) == (True, 50)
    halved = {**lamp, "convert": [{"scale": 0.5}, {"round": 0}]}
    assert native_routes._source_value(app, Ha(), halved) == (True, 25)
    door = {"ha": "light.x", "on_state": "on", "convert": {"map": {"true": "Lit"}}}
    assert native_routes._source_value(app, Ha(), door) == (True, "Lit")


def test_a_palette_from_a_picture_reads_on_itself() -> None:
    import io

    from PIL import Image

    from app import native_pictures

    def cover(colours: list[tuple[tuple[int, int, int], tuple[int, int, int, int]]]) -> bytes:
        img = Image.new("RGB", (64, 64), colours[0][0])
        for colour, box in colours[1:]:
            img.paste(colour, box)
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue()

    # A dark cover with a small orange detail: the detail is the accent.
    vivid = native_pictures.palette_of(
        cover([((40, 30, 60), (0, 0, 0, 0)), ((255, 120, 20), (4, 4, 14, 14))])
    )
    red, green, blue = (int(vivid["accent"][i : i + 2], 16) for i in (1, 3, 5))
    assert red > green > blue
    # Black and white: nothing is invented, the accent stays close to grey.
    plain = native_pictures.palette_of(
        cover([((250, 250, 245), (0, 0, 0, 0)), ((10, 10, 10), (0, 0, 32, 64))])
    )
    r, g, b = (int(plain["accent"][i : i + 2], 16) for i in (1, 3, 5))
    assert max(r, g, b) - min(r, g, b) < 40
    for made in (vivid, plain):
        assert set(made) >= {"page", "card", "accent", "on_accent", "text", "muted", "line"}
        assert (
            native_pictures._contrast(
                tuple(int(made["text"][i : i + 2], 16) for i in (1, 3, 5)),  # type: ignore[arg-type]
                tuple(int(made["card"][i : i + 2], 16) for i in (1, 3, 5)),  # type: ignore[arg-type]
            )
            > 7
        )


def test_the_preview_page_is_good_for_its_ticket_alone(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    hub = app.config["NATIVE_HUB"]
    ticket = hub.put_job(
        {"scene": SCENE, "values": {}, "w": 800, "h": 480, "kind": 1, "page": 0, "ready": False}
    )
    assert client.get(f"/compose/_native/{ticket}").status_code == 200
    job = client.get(f"/compose/_native/{ticket}/job.json").get_json()
    assert job["scene"] == SCENE and job["ready"] is False
    asked = client.get(
        f"/compose/_native/{ticket}/asks", query_string={"list": '[["bg","800","480"]]'}
    )
    assert asked.status_code == 204
    assert hub.job(ticket)["asks"] == [["bg", "800", "480"]]
    assert client.get(f"/compose/_native/{ticket}/picture/bg?w=800&h=480").status_code == 404
    hub.drop_job(ticket)
    assert client.get(f"/compose/_native/{ticket}").status_code == 404
    assert client.get("/compose/_native/nonsense/job.json").status_code == 404


def test_a_widget_s_data_is_read_by_path() -> None:
    from app import native_pictures

    data = {
        "current": {"temp": 18.4, "summary": "Cloudy"},
        "hourly": [{"t": "09", "temp": 17}, {"t": "12", "temp": 21}],
        "days": [{"name": "Tue", "high": 22}],
    }
    assert native_pictures.field_of(data, "current.temp") == 18.4
    assert native_pictures.field_of(data, "hourly[].temp") == [17, 21]
    assert native_pictures.field_of(data, "days[0].high") == 22
    assert native_pictures.field_of(data, "nothing.here") is None
    rows = native_pictures.widget_value(
        data, {"field": "hourly", "rows": {"text": "t", "detail": "temp"}}
    )
    assert rows == [{"text": "09", "detail": "17"}, {"text": "12", "detail": "21"}]
    assert native_pictures.widget_value(data, {"field": "current.summary"}) == "Cloudy"


def test_a_widget_feeds_a_scene_its_data(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    calls = []

    def probe(app_: Flask, key: str, options: Any) -> tuple[Any, str, str | None]:
        calls.append(key)
        return {"current": {"temp": 18.4}}, "live", None

    monkeypatch.setattr(native_pictures, "widget_probe", probe)
    got = client.post(
        "/devices/native/sticky/preview.json",
        json={
            "sources": {
                "out": {"widget": "weather", "field": "current.temp"},
                "out2": {"widget": "weather", "field": "current.temp"},
            }
        },
    )
    assert got.get_json()["values"] == {"out": 18.4, "out2": 18.4}
    assert calls == ["weather"]  # one fetch feeds every key that reads the widget


def test_a_widget_source_with_a_convert_resolves(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from zoneinfo import ZoneInfo

    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    calls = []
    departures = [
        {"scheduled": "2099-12-09T00:34:00Z", "estimated": None, "direction_name": "Mernda"},
        {
            "scheduled": "2099-12-09T00:24:00Z",
            "estimated": "2099-12-09T00:25:00Z",
            "direction_name": "City",
        },
    ]

    def probe(app_: Flask, key: str, options: Any) -> tuple[Any, str, str | None]:
        calls.append(key)
        return {"departures": departures, "stop_id": 1226}, "live", None

    monkeypatch.setattr(native_pictures, "widget_probe", probe)
    monkeypatch.setitem(app.config, "RESOLVE_TIMEZONE", lambda: ZoneInfo("Australia/Melbourne"))
    widget = {"widget": "public_transport_times", "options": {"stop_id": 1226, "route_type": 0}}
    got = client.post(
        "/devices/native/sticky/preview.json",
        json={
            "sources": {
                "times": {**widget, "field": "departures[].scheduled", "convert": "H:mm"},
                "city": {
                    **widget,
                    "field": "departures",
                    "convert": [
                        {"filter": {"field": "direction_name", "equals": "City"}},
                        {
                            "fields": {
                                "late": {
                                    "minus": ["estimated", "scheduled"],
                                    "convert": {"minutes": True},
                                }
                            }
                        },
                    ],
                    "rows": {"text": "direction_name", "late": {"field": "late"}},
                },
                "how_many": {**widget, "field": "departures", "count": True},
            }
        },
    )
    values = got.get_json()["values"]
    assert values["times"] == ["11:34", "11:24"]
    assert values["city"] == [{"text": "City", "late": 1}]
    assert values["how_many"] == 2
    # The fetch is cached as it came: three converts of one widget, one fetch.
    assert calls == ["public_transport_times"]


def test_a_picture_can_be_named_by_an_address_in_a_widget_s_data(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    native_pictures._probe_kept.clear()
    data = {"items": [{"thumb": "https://example.org/a.jpg"}, {"thumb": ""}]}
    monkeypatch.setattr(native_pictures, "widget_probe", lambda a, k, o: (data, "live", None))
    of = {"widget": "news", "field": "items[0].thumb"}
    assert native_pictures.picture_address(app, of) == "https://example.org/a.jpg"
    first = native_pictures.picture_word(app, {"picture": of})
    assert first and first.startswith("u")
    # No address there: no picture, and nothing is fetched.
    assert (
        native_pictures.picture_word(
            app, {"picture": {"widget": "news", "field": "items[1].thumb"}}
        )
        is None
    )
    # Another address is another picture.
    other = native_pictures.picture_word(app, {"picture": {"url": "https://example.org/b.jpg"}})
    assert other and other != first
    # A widget shown whole is still a render of it, on a timer.
    assert str(native_pictures.picture_word(app, {"picture": {"widget": "news"}})).startswith("t")


def test_a_public_api_feeds_values_from_one_fetch(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    asked: list[str] = []

    def answer(url: str) -> Any:
        asked.append(url)
        if url.endswith("/pulls"):
            return [{"n": 1}, {"n": 2}, {"n": 3}]
        return {"stargazers_count": 1343, "owner": {"login": "someone"}}

    monkeypatch.setattr(native_pictures, "json_from", answer)
    repo = "https://api.example.org/repos/a/b"
    got = client.post(
        "/devices/native/sticky/preview.json",
        json={
            "sources": {
                "stars": {"json": repo, "field": "stargazers_count"},
                "who": {"json": repo, "field": "owner.login"},
                "prs": {"json": repo + "/pulls", "count": True},
            }
        },
    ).get_json()["values"]
    assert got == {"stars": 1343, "who": "someone", "prs": 3}
    assert sorted(asked) == [repo, repo + "/pulls"]  # each address once, whatever the order


def test_an_api_with_nothing_yet_is_asked_again_soon_but_not_at_once(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    answers: list[Any] = [{}, [{"total": 4}, {"total": 9}]]
    asked = []

    def answer(url: str) -> Any:
        asked.append(url)
        return answers[min(len(asked), len(answers)) - 1]

    monkeypatch.setattr(native_pictures, "json_from", answer)
    body = {"sources": {"weeks": {"json": "https://api.example.org/stats", "field": "[].total"}}}

    def look() -> Any:
        return client.post("/devices/native/sticky/preview.json", json=body).get_json()["values"]

    assert look() == {} and look() == {}
    assert len(asked) == 1  # the second look did not ask again
    app.config["NATIVE_HUB"].forget("wait:")  # a minute on
    assert look() == {"weeks": [4, 9]}


def test_a_calendar_s_events_carry_what_a_page_about_one_shows(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import native_pictures

    class Core:
        def request_json(self, path: str) -> list[dict[str, Any]]:
            return [
                {
                    "summary": "Dentist",
                    "start": {"dateTime": "2026-12-03T11:15:00+00:00"},
                    "end": {"dateTime": "2026-12-03T12:00:00+00:00"},
                    "location": "12 Quay St",
                    "description": "Check-up",
                },
                {"summary": "Bins", "start": {"date": "2026-12-04"}, "end": {"date": "2026-12-05"}},
            ]

    monkeypatch.setattr(native_pictures, "_ha", lambda app: Core())
    timed, all_day = native_pictures.calendar_events(app, "calendar.home")
    assert timed["text"] == timed["title"] == "Dentist"
    assert (timed["start"], timed["end"], timed["day"]) == ("11:15", "12:00", "Thu 3 Dec")
    assert (timed["where"], timed["notes"], timed["all_day"]) == ("12 Quay St", "Check-up", False)
    assert (all_day["start"], all_day["end"], all_day["all_day"]) == ("All day", "", True)


def test_a_sleeping_screen_wakes_as_often_as_its_scene_needs(app: Flask) -> None:
    page = {"id": "a", "root": {"type": "grid", "children": [{"type": "value", "bind": "t"}]}}
    until_page = {
        "id": "u",
        "root": {"type": "col", "children": [{"type": "text", "until": "arrivals.0.at"}]},
    }
    clock = {"id": "b", "root": {"type": "col", "children": [{"type": "clock"}]}}
    assert native_routes.wake_every_s({"pages": [page]}) == 900
    assert native_routes.wake_every_s({"pages": [until_page]}) == 900
    assert native_routes.wake_every_s({"pages": [until_page], "wake_every": 60}) == 60
    assert native_routes.wake_every_s({"pages": [page, clock]}) == 60
    assert native_routes.wake_every_s({"pages": [page, clock], "wake_every": 3600}) == 3600
    assert native_routes.wake_every_s({"pages": [page], "wake_every": 5}) == 30
    assert native_routes.wake_every_s({"pages": [page], "look": "os7"}) == 60
    assert native_routes.wake_every_s({"pages": [page], "look": "os7", "wake_every": 900}) == 900
    assert native_routes.wake_every_s({"pages": [page], "wake_every": True}) == 900


def test_a_save_works_out_the_holds_when_the_scene_asks(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.test_client()
    _register(app, client)
    lamp = {
        "entity_id": "light.sofa",
        "state": "on",
        "attributes": {"friendly_name": "Sofa", "supported_color_modes": ["hs"]},
    }
    monkeypatch.setattr(native_routes, "_ha_states", lambda _app: {"light.sofa": lamp})
    scene = {
        "scene": 0,
        "touches": "auto",
        "pages": [
            {
                "id": "home",
                "root": {
                    "type": "grid",
                    "cols": 1,
                    "rows": 1,
                    "children": [{"type": "light", "id": "n1", "entity": "light.sofa"}],
                },
            }
        ],
    }
    drafted = client.post("/devices/native/sticky/touches.json", json=scene).get_json()
    assert drafted["given"] == ["n1"]
    assert drafted["touches"][0]["hold"] == "Opens its controls: brightness and colour"
    assert client.get("/devices/native/sticky/scene.json").get_json() != drafted["scene"]
    assert client.put("/devices/native/sticky/scene.json", json=scene).status_code == 200
    saved = client.get("/devices/native/sticky/scene.json").get_json()
    assert saved == drafted["scene"]
    assert [p["id"] for p in saved["pages"]] == ["home", "n1_more"]
    # Without the word on the document a scene is saved as it came.
    plain = {k: v for k, v in scene.items() if k != "touches"}
    client.put("/devices/native/sticky/scene.json", json=plain)
    assert client.get("/devices/native/sticky/scene.json").get_json() == plain


def test_a_number_can_be_scaled_on_its_way_to_home_assistant(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.test_client()
    auth = _register(app, client)
    calls: list[Any] = []

    class Ha:
        def call_service(self, domain: str, name: str, data: dict[str, Any]) -> None:
            calls.append((domain, name, data))

    monkeypatch.setattr(native_routes, "_ha_module", lambda _app: Ha())
    scene = {
        **SCENE,
        "actions": {
            "vol": {
                "ha": "media_player.volume_set",
                "entity_id": "media_player.k",
                "value_key": "volume_level",
                "scale": 0.01,
            }
        },
    }
    client.put("/devices/native/sticky/scene.json", json=scene)
    sent = client.post(
        "/api/v1/device/sticky/native/action", headers=auth, json={"id": "vol", "value": 40}
    )
    assert sent.status_code == 200
    assert calls == [
        ("media_player", "volume_set", {"entity_id": "media_player.k", "volume_level": 0.4})
    ]


def test_the_editor_knows_a_page_that_was_never_saved(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    assert 'data-fresh="1"' in client.get("/devices/native/sticky").get_data(as_text=True)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    assert 'data-fresh="0"' in client.get("/devices/native/sticky").get_data(as_text=True)


def test_a_source_can_say_whether_something_is_going_on(monkeypatch: pytest.MonkeyPatch) -> None:
    going = native_routes._going_on
    assert going({"ha": "x"}, "playing") is None  # asks no such thing
    assert going({"on_states": ["playing", "paused"]}, "paused") is True
    assert going({"on_states": ["playing", "paused"]}, "idle") is False
    assert going({"off_states": ["off"]}, "cool") is True
    assert going({"off_states": ["off"]}, None) is False  # no state at all is not "on"
    assert going({"below": 20}, 12) is True and going({"below": 20}, 50) is False
    assert going({"above": 0, "below": 100}, 100) is False
    assert going({"above": 0}, "many") is False
    # It lingers: true for a while after it stops, then false.
    clock = [100.0]
    monkeypatch.setattr(native_routes.time, "monotonic", lambda: clock[0])
    rule = {"ha": "media_player.k", "on_states": ["playing"], "linger": 60}
    assert going(rule, "playing") is True
    clock[0] += 30
    assert going(rule, "idle") is True
    clock[0] += 31
    assert going(rule, "idle") is False


def test_a_logo_is_uploaded_and_stands_whole_on_its_ground(app: Flask) -> None:
    import io

    from PIL import Image

    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    # A black disc on nothing: a logo with see-through around it.
    logo = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    for x in range(10, 30):
        for y in range(5, 15):
            logo.putpixel((x, y), (0, 0, 0, 255))
    raw = io.BytesIO()
    logo.save(raw, format="PNG")
    assert client.post("/devices/native/sticky/upload", data={}).status_code == 400
    bad = client.post(
        "/devices/native/sticky/upload", data={"file": (io.BytesIO(b"not a picture"), "x.png")}
    )
    assert bad.status_code == 400
    sent = client.post(
        "/devices/native/sticky/upload", data={"file": (io.BytesIO(raw.getvalue()), "logo.png")}
    )
    name = sent.get_json()["file"]
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    files = native_routes.assets_dir(device)
    assert (files / name).exists()
    source = {"picture": {"file": "../../" + name, "over": "#102030", "tint": "#FFB000"}}
    assert native_pictures.picture_word(app, source) is not None
    made = native_pictures.picture_bytes(app, source, 80, 80, 0, files)
    assert made is not None and len(made) == 80 * 80 * 2

    def pixel(x: int, y: int) -> int:
        return made[2 * (y * 80 + x)] | (made[2 * (y * 80 + x) + 1] << 8)

    def rgb565(r: int, g: int, b: int) -> int:
        return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)

    assert pixel(2, 2) == rgb565(0x10, 0x20, 0x30)  # its ground, not white
    assert pixel(40, 40) == rgb565(0xFF, 0xB0, 0x00)  # its shape, in the tint
    # Sixteen-grey panels honour the original ground and tint before LVGL blends them.
    logo16 = {"picture": {"file": name, "over": "#CCC", "tint": "#242424"}}
    gray = native_pictures.picture_bytes(app, logo16, 80, 80, 16, files)
    assert gray is not None and gray[2 * 80 + 2] == 204 and gray[40 * 80 + 40] == 36
    # On low-depth paper the ground stays white and the shape black.
    paper = native_pictures.picture_bytes(app, source, 80, 80, 4, files)
    assert paper is not None and paper[2 * 80 + 2] == 255 and paper[40 * 80 + 40] == 0
    assert (
        native_pictures.picture_bytes(app, {"picture": {"file": "none.png"}}, 80, 80, 0, files)
        is None
    )


def test_a_control_panel_is_offered_and_listed_under_its_screen(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    # A screen that cannot draw one, and has none: not offered, not listed.
    listing = client.get("/pages").get_data(as_text=True)
    assert 'value="native"' not in listing
    assert "data-native-row" not in listing
    # Its firmware says it can: it is offered on the create form.
    app.config["NATIVE_HUB"].note_firmware("sticky", True, True)
    listing = client.get("/pages").get_data(as_text=True)
    assert 'value="native"' not in listing
    assert 'name="native_device"' in client.get("/devices/native/").text
    assert "data-native-row" not in listing
    # Choosing it makes a panel for that screen and opens its editor.
    made = client.post("/pages/new", data={"layout_kind": "native", "native_device": "sticky"})
    assert made.status_code == 302
    assert made.headers["Location"].endswith("/devices/native/sticky?panel=main")
    assert client.post("/pages/new", data={"layout_kind": "native"}).status_code == 302
    # With a scene saved it is listed under the screen, though no dashboard is.
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    native_routes.set_device_enabled(device, True)
    listing = client.get("/pages").get_data(as_text=True)
    assert "data-native-row" in listing
    assert "On the panel" in listing
    # And none of it without the experiment.
    app.config["SETTINGS_STORE"].patch_section("experiments", {"native_screens": False})
    listing = client.get("/pages").get_data(as_text=True)
    assert 'value="native"' not in listing
    assert "data-native-row" not in listing


def test_a_screen_has_as_many_control_panels_as_it_likes(app: Flask) -> None:
    client = app.test_client()
    token = _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    app.config["NATIVE_HUB"].note_firmware("sticky", True, True)
    # The one from before there were several is the first, under its old file.
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    assert native_routes.panels(device) == [{"id": "main", "name": "Control panel"}]
    # Another, by name, from the create form.
    made = client.post(
        "/pages/new",
        data={"layout_kind": "native", "native_device": "sticky", "name": "  Evening  lights "},
    )
    second = made.headers["Location"].rsplit("panel=", 1)[1]
    assert second != "main"
    assert [p["name"] for p in native_routes.panels(device)] == ["Control panel", "Evening lights"]
    # It has a scene of its own, and saving it leaves the first alone.
    other = json.loads(json.dumps(SCENE))
    other["data"] = {"marker": "second"}
    assert (
        client.put(f"/devices/native/sticky/scene.json?panel={second}", json=other).status_code
        == 200
    )
    assert native_routes.load_scene(device, second)["data"] == {"marker": "second"}
    assert native_routes.load_scene(device, "main").get("data") != {"marker": "second"}
    # The screen draws the first until told otherwise.
    assert native_routes.active_panel(device) == "main"
    assert native_routes.load_scene(device).get("data") != {"marker": "second"}
    # Turned on from the second's editor, the second is the one it draws.
    client.post(f"/devices/native/sticky/enabled.json?panel={second}", json={"enabled": True})
    assert native_routes.active_panel(device) == second
    assert native_routes.panel_shown(device, second)
    assert not native_routes.panel_shown(device, "main")
    got = client.get("/api/v1/device/sticky/native/scene", headers=token)
    assert got.get_json()["data"] == {"marker": "second"}
    # The screen is sent back to dashboards from the list, and its panels are kept.
    stopped = client.post("/devices/native/sticky/dashboards", data={"return_to": "dashboards"})
    assert stopped.status_code == 302
    assert not native_routes.device_enabled(device)
    assert len(native_routes.panels(device)) == 2
    # Shown again from the list.
    client.post(f"/devices/native/sticky/panels/{second}/show", data={"return_to": "dashboards"})
    assert native_routes.panel_shown(device, second)
    # It is renamed, from the editor and from the list.
    renamed = client.post(f"/devices/native/sticky/panels/{second}/rename", json={"name": "Night"})
    assert renamed.get_json() == {"ok": True, "name": "Night"}
    back = client.post(
        "/devices/native/sticky/panels/main/rename",
        data={"name": "Day", "return_to": "dashboards"},
    )
    assert back.status_code == 302 and "opened=cp-sticky-main" in back.headers["Location"]
    assert (
        client.post("/devices/native/sticky/panels/main/rename", json={"name": " "}).status_code
        == 400
    )
    listing = client.get("/pages").get_data(as_text=True)
    assert listing.count("data-native-row") == 2
    assert ">Day<" in listing and ">Night<" in listing
    assert "thumb.png?panel=main" in listing
    # A panel that is not there is not found.
    assert client.get("/devices/native/sticky/scene.json?panel=nope").status_code == 404
    # Deleting the one on the screen hands the screen to the next.
    assert client.post(f"/devices/native/sticky/panels/{second}/delete").get_json() == {"ok": True}
    assert native_routes.panels(device) == [{"id": "main", "name": "Day"}]
    assert native_routes.active_panel(device) == "main"
    assert native_routes.device_enabled(device)
    # Deleting the last sends it back to dashboards.
    client.post("/devices/native/sticky/panels/main/delete")
    assert native_routes.panels(device) == []
    assert not native_routes.device_enabled(device)


def test_a_scene_can_say_what_the_device_s_buttons_do(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    scene = json.loads(json.dumps(SCENE))
    scene["keys"] = {"left": {"page": "home"}, "right": False}
    assert client.put("/devices/native/sticky/scene.json", json=scene).status_code == 200
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    assert native_routes.load_scene(device)["keys"] == scene["keys"]
    scene["keys"] = ["left"]
    refused = client.put("/devices/native/sticky/scene.json", json=scene)
    assert refused.status_code == 400 and "keys" in refused.get_json()["error"]


def test_a_picture_sent_to_a_screen_drawing_a_panel_is_shown_over_it(app: Flask) -> None:
    import io

    from PIL import Image

    client = app.test_client()
    token = _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    scene = json.loads(json.dumps(SCENE))
    scene["sent"] = {"for": 30, "close": "double"}
    client.put("/devices/native/sticky/scene.json", json=scene)
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "red").save(buf, format="PNG")
    with app.test_request_context():
        # A screen that shows frames gets its picture as a frame, not this way.
        assert not native_routes.show_sent(device, buf.getvalue())
        native_routes.set_device_enabled(device, True)
        assert not native_routes.show_sent(device, b"not a picture")
        assert native_routes.show_sent(device, buf.getvalue())
    # The device is handed its panel with the picture over it; the panel's own scene is as it was.
    got = client.get("/api/v1/device/sticky/native/scene", headers=token).get_json()
    alert = got["alerts"][-1]
    assert alert["kind"] == "page" and alert["bare"] is True
    assert alert["for"] == 30 and alert["close"] == "double"
    assert alert["node"] == {"type": "image", "bind": "_sent", "frame": False}
    assert (
        got["data"][alert["while"]] == alert["is"] and "file" in got["sources"]["_sent"]["picture"]
    )
    assert "alerts" not in native_routes.load_scene(device)
    picture = client.get(
        "/api/v1/device/sticky/native/image/_sent?w=800&h=480&inks=4", headers=token
    )
    assert picture.status_code == 200 and len(picture.data) > 0
    # Put away on the glass: the panel alone again.
    closed = client.post(
        "/api/v1/device/sticky/native/action",
        headers=token,
        json={"id": alert["action"], "value": None},
    )
    assert closed.status_code == 200
    got = client.get("/api/v1/device/sticky/native/scene", headers=token).get_json()
    assert "alerts" not in got and "_sent" not in got.get("sources", {})
    # Left alone, it goes when its time is up, counted from when the device first had it.
    with app.test_request_context():
        native_routes.show_sent(device, buf.getvalue())
    assert not native_routes.sent_is_over(device)
    client.get("/api/v1/device/sticky/native/scene", headers=token)
    state = native_routes._state(device)
    state["sent"]["shown"] -= 60
    native_routes._write_state(device, state)
    assert native_routes.sent_is_over(device)
    assert "sent" not in native_routes._state(device)
    # With no touch to close it and no time, it is given a time.
    assert native_routes.sent_rules({"sent": {"for": 0, "close": "none"}}) == (60, "none")
    assert native_routes.sent_rules({}) == (60, "tap")


def test_the_send_page_reaches_a_screen_that_draws_a_panel(app: Flask) -> None:
    import io

    from PIL import Image

    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    native_routes.set_device_enabled(device, True)
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), "blue").save(buf, format="PNG")
    sent = client.post(
        "/send/file",
        data={"image": (io.BytesIO(buf.getvalue()), "blue.png"), "device_id": "sticky"},
        content_type="multipart/form-data",
    )
    assert sent.status_code == 302
    assert native_routes._state(device).get("sent", {}).get("file")


def test_a_screen_s_panels_go_by_a_timetable(app: Flask) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    app.config["NATIVE_HUB"].note_firmware("sticky", True, True)
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    made = client.post(
        "/pages/new", data={"layout_kind": "native", "native_device": "sticky", "name": "Evening"}
    )
    evening = made.headers["Location"].rsplit("panel=", 1)[1]
    add = "/devices/native/sticky/timetable"
    assert client.post(add, json={"at": "07:00", "show": "main"}).status_code == 200
    assert (
        client.post(add, json={"at": "18:30", "days": [0, 1, 2, 3, 4], "show": evening}).status_code
        == 200
    )
    assert client.post(add, json={"at": "23:00", "show": "dashboards"}).status_code == 200
    assert client.post(add, json={"at": "25:00", "show": "main"}).status_code == 400
    assert client.post(add, json={"at": "08:00", "show": "nope"}).status_code == 400
    assert [r["at"] for r in native_routes.timetable(device)] == ["07:00", "18:30", "23:00"]
    zone = ZoneInfo("UTC")

    def at(day: int, hh: int, mm: int) -> datetime:
        return datetime(2026, 12, day, hh, mm, tzinfo=zone)  # the 7th is a Monday

    # Nothing passes: nothing changes.
    assert native_routes.timetable_tick(app, at(7, 6, 0), at(7, 6, 59)) == 0
    assert not native_routes.device_enabled(device)
    # Seven o'clock passes: the day panel, and the screen draws it.
    assert native_routes.timetable_tick(app, at(7, 6, 59), at(7, 7, 0)) == 1
    assert native_routes.panel_shown(device, "main")
    # Chosen by hand in between, it stands.
    native_routes.set_device_enabled(device, False)
    assert native_routes.timetable_tick(app, at(7, 7, 0), at(7, 12, 0)) == 0
    assert not native_routes.device_enabled(device)
    # Monday evening: the evening panel.
    assert native_routes.timetable_tick(app, at(7, 18, 29), at(7, 18, 31)) == 1
    assert native_routes.panel_shown(device, evening)
    # Eleven at night: back to dashboards, its panels kept.
    assert native_routes.timetable_tick(app, at(7, 22, 59), at(7, 23, 0)) == 1
    assert not native_routes.device_enabled(device)
    # Saturday the 12th has no evening entry.
    native_routes.show_panel(device, "main")
    native_routes.set_device_enabled(device, True)
    assert native_routes.timetable_tick(app, at(12, 18, 29), at(12, 18, 31)) == 0
    assert native_routes.panel_shown(device, "main")
    # It is listed under the display, and a time can be taken out from there.
    listing = client.get("/pages").get_data(as_text=True)
    assert "data-native-timetable" in listing and "weekdays" in listing and "18:30" in listing
    first = native_routes.timetable(device)[0]["id"]
    gone = client.post(
        f"/devices/native/sticky/timetable/{first}/delete", data={"return_to": "dashboards"}
    )
    assert gone.status_code == 302 and len(native_routes.timetable(device)) == 2
    # A deleted panel's times go with it.
    client.post(f"/devices/native/sticky/panels/{evening}/delete")
    assert [r["show"] for r in native_routes.timetable(device)] == ["dashboards"]


def test_a_sent_picture_is_fitted_for_the_panel_as_the_send_page_says(app: Flask) -> None:
    import io

    from PIL import Image

    from app.native_sends import _fitted_for_control_panel

    # Left half red, right half blue, twice as wide as it is tall.
    src = Image.new("RGB", (400, 200), "red")
    src.paste(Image.new("RGB", (200, 200), "blue"), (200, 0))
    buf = io.BytesIO()
    src.save(buf, format="PNG")
    raw = buf.getvalue()

    def made(fit: str | None, framing: dict[str, float] | None = None) -> Image.Image:
        out = _fitted_for_control_panel(raw, 200, 200, fit, None, framing)
        return Image.open(io.BytesIO(out)).convert("RGB")

    # Fit: all of it, with margins above and below.
    fitted = made("fit")
    assert fitted.size == (200, 200)
    assert fitted.getpixel((100, 5)) == (255, 255, 255)
    assert fitted.getpixel((20, 100))[0] > 200 and fitted.getpixel((180, 100))[2] > 200
    # Fill: the middle, no margins.
    filled = made("fill")
    assert filled.getpixel((100, 5)) != (255, 255, 255)
    assert filled.getpixel((20, 100))[0] > 200 and filled.getpixel((180, 100))[2] > 200
    # Fill, dragged to the picture's left: all red.
    left = made("fill", {"focus_x": 0.25, "focus_y": 0.5, "zoom": 1.0})
    assert left.getpixel((20, 100))[0] > 200 and left.getpixel((180, 100))[0] > 200
    # Stretch: both halves, squashed, no margins.
    squashed = made("stretch")
    assert squashed.getpixel((100, 5)) != (255, 255, 255)

    # The Send page's own post: fill with a chosen part reaches the panel that way.
    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    native_routes.set_device_enabled(device, True)
    client.post(
        "/send/file",
        data={
            "image": (io.BytesIO(raw), "halves.png"),
            "device_id": "sticky",
            "fit": "fill",
            "focus_x": "0.2",
            "focus_y": "0.5",
        },
        content_type="multipart/form-data",
    )
    name = native_routes._state(device)["sent"]["file"]
    kept = Image.open(native_routes.assets_dir(device) / name).convert("RGB")
    assert kept.size == native_routes.sent_size(device) == (800, 480)
    # Kept from its left edge, the red half reaches past the middle (x = 480);
    # left in the middle it would end at 400.
    assert kept.getpixel((440, 240))[0] > 200 and kept.getpixel((520, 240))[2] > 200


def test_hold_for_on_the_send_page_is_how_long_it_stays_over_a_panel(app: Flask) -> None:
    import io

    from PIL import Image

    client = app.test_client()
    token = _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    client.put("/devices/native/sticky/scene.json", json=SCENE)
    native_routes.set_device_enabled(device, True)
    # A display drawing a control panel is offered "Hold for".
    assert "data-in-lineup" in client.get("/send").get_data(as_text=True)
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), "blue").save(buf, format="PNG")
    client.post(
        "/send/file",
        data={
            "image": (io.BytesIO(buf.getvalue()), "b.png"),
            "device_id": "sticky",
            "hold_minutes": "30",
        },
        content_type="multipart/form-data",
    )
    got = client.get("/api/v1/device/sticky/native/scene", headers=token).get_json()
    assert got["alerts"][-1]["for"] == 30 * 60
    # With none chosen it stays as long as the panel's scene says (a minute, usually).
    client.post(
        "/send/file",
        data={"image": (io.BytesIO(buf.getvalue()), "b.png"), "device_id": "sticky"},
        content_type="multipart/form-data",
    )
    got = client.get("/api/v1/device/sticky/native/scene", headers=token).get_json()
    assert got["alerts"][-1]["for"] == 60


def _second_screen(app: Flask, client: FlaskClient, device_id: str = "wall") -> None:
    code = app.config["PAIRING_STORE"].issue(note="test").code
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": device_id, "kind": "esp32_client", "panel_w": 480, "panel_h": 480}
        ),
    )
    assert resp.status_code == 201


def test_a_control_panel_can_be_put_on_other_screens(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    _second_screen(app, client)
    registry = app.config["DEVICE_REGISTRY"]
    sticky, wall = registry.get("sticky"), registry.get("wall")
    client.put("/devices/native/sticky/scene.json", json=SCENE)

    # A screen that cannot draw a panel is not offered; one that can is.
    rows = client.get("/devices/native/sticky/screens.json").get_json()["screens"]
    assert [(r["id"], r["here"], r["on"]) for r in rows] == [("sticky", True, True)]
    refused = client.post(
        "/devices/native/sticky/screens.json", json={"screen": "wall", "on": True}
    )
    assert refused.status_code == 400
    app.config["NATIVE_HUB"].note_firmware("wall", True, True)
    rows = client.get("/devices/native/sticky/screens.json").get_json()["screens"]
    assert [(r["id"], r["on"]) for r in rows] == [("sticky", True), ("wall", False)]

    # Ticking it gives that screen a panel with the same scene and name.
    client.post("/devices/native/sticky/panels/main/rename", json={"name": "Music"})
    got = client.post("/devices/native/sticky/screens.json", json={"screen": "wall", "on": True})
    row = next(r for r in got.get_json()["screens"] if r["id"] == "wall")
    assert row["on"] is True and row["shown"] is False
    theirs = native_routes.panels(wall)
    assert len(theirs) == 1 and theirs[0]["name"] == "Music"
    there = theirs[0]["id"]
    assert row["url"].endswith(f"/devices/native/wall?panel={there}")
    assert native_routes.load_scene(wall, there) == native_routes.load_scene(sticky, "main")
    # It does not turn the other screen over to it; that stays the screen's own.
    assert native_routes.device_enabled(wall) is False
    # Ticking twice makes no second panel.
    client.post("/devices/native/sticky/screens.json", json={"screen": "wall", "on": True})
    assert len(native_routes.panels(wall)) == 1

    # A save on either screen reaches the other, and so does a new name.
    changed = json.loads(json.dumps(SCENE))
    changed["data"]["note"] = "from the sticky"
    client.put("/devices/native/sticky/scene.json", json=changed)
    assert native_routes.load_scene(wall, there)["data"]["note"] == "from the sticky"
    changed["data"]["note"] = "from the wall"
    client.put(f"/devices/native/wall/scene.json?panel={there}", json=changed)
    assert native_routes.load_scene(sticky, "main")["data"]["note"] == "from the wall"
    client.post(f"/devices/native/wall/panels/{there}/rename", json={"name": "Records"})
    assert native_routes.panels(sticky)[0]["name"] == "Records"
    assert "and 1 more" in client.get("/devices/native/sticky").get_data(as_text=True)

    # A picture uploaded on one screen goes with a scene that names it.
    held = native_routes.assets_dir(sticky)
    held.mkdir(parents=True, exist_ok=True)
    (held / "0123456789abcdef.png").write_bytes(b"png")
    changed["sources"] = {"cover": {"picture": {"file": "0123456789abcdef.png"}}}
    client.put("/devices/native/sticky/scene.json", json=changed)
    assert (native_routes.assets_dir(wall) / "0123456789abcdef.png").read_bytes() == b"png"

    # Unticking takes it off that screen and leaves this one's alone. The
    # screen being edited cannot be unticked.
    assert (
        client.post(
            "/devices/native/sticky/screens.json", json={"screen": "sticky", "on": False}
        ).status_code
        == 404
    )
    client.post("/devices/native/sticky/screens.json", json={"screen": "wall", "on": False})
    assert native_routes.panels(wall) == []
    assert native_routes.load_scene(sticky, "main")["data"]["note"] == "from the wall"
    changed["data"]["note"] = "alone again"
    client.put("/devices/native/sticky/scene.json", json=changed)
    assert native_routes.panels(wall) == []


def _jpeg(colour: str, size: tuple[int, int] = (640, 360)) -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, format="JPEG")
    return out.getvalue()


def test_a_camera_stream_is_cut_into_its_frames() -> None:
    from app import native_live

    one, two = _jpeg("red"), _jpeg("blue")
    # Parts that say their length, as Home Assistant sends them.
    buf = bytearray()
    for frame in (one, two):
        buf += b"--frameboundary\r\nContent-Type: image/jpeg\r\n"
        buf += f"Content-Length: {len(frame)}\r\n\r\n".encode() + frame + b"\r\n"
    assert native_live.split_frames(buf) == [one, two]
    # Parts that do not: cut at the end-of-image mark, and a frame still
    # arriving waits for the rest of itself.
    buf = bytearray(b"--b\r\n\r\n" + one + b"\r\n--b\r\n\r\n" + two[:100])
    assert native_live.split_frames(buf) == [one]
    buf += two[100:]
    assert native_live.split_frames(buf) == [two]


def test_a_lit_screen_that_asks_for_jpeg_gets_one(app: Flask) -> None:
    import io

    from PIL import Image

    client = app.test_client()
    auth = _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    held = native_routes.assets_dir(device)
    held.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (200, 100), "#3060c0").save(buf, format="PNG")
    (held / "0123456789abcdef.png").write_bytes(buf.getvalue())
    scene = json.loads(json.dumps(SCENE))
    scene["sources"] = {"cover": {"picture": {"file": "0123456789abcdef.png"}}}
    client.put("/devices/native/sticky/scene.json", json=scene)

    url = "/api/v1/device/sticky/native/image/cover?w=96&h=64"
    got = client.get(url + "&inks=0&fmt=jpeg", headers=auth)
    assert got.status_code == 200 and got.mimetype == "image/jpeg"
    img = Image.open(io.BytesIO(got.data))
    # The size it is drawn at, and baseline: the small decoders read no other.
    assert img.format == "JPEG" and img.size == (96, 64)
    assert not img.info.get("progressive")
    # Without the word it is the pixels, as it always was.
    raw = client.get(url + "&inks=0", headers=auth)
    assert raw.mimetype == "application/octet-stream" and len(raw.data) == 96 * 64 * 2
    # Paper never gets a JPEG, whatever it asks.
    paper = client.get(url + "&inks=4&fmt=jpeg", headers=auth)
    assert paper.mimetype == "application/octet-stream" and len(paper.data) == 96 * 64


def test_a_live_camera_is_answered_from_its_stream(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import threading

    from PIL import Image

    from app import native_live, native_pictures

    frames = [_jpeg("red"), _jpeg("blue")]
    more, done = threading.Event(), threading.Event()
    opened: list[str] = []
    features = [0]  # a camera that only makes JPEGs

    class _Stream:
        def __init__(self) -> None:
            self.sent = 0

        def __enter__(self) -> _Stream:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read1(self, _n: int) -> bytes:
            if self.sent == 1:
                more.wait(5)
            if self.sent >= len(frames):
                # A camera's stream does not end; this one waits to be let go.
                done.wait(5)
                return b""
            frame = frames[self.sent]
            self.sent += 1
            head = f"--f\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n"
            return head.encode() + frame + b"\r\n"

    class _Ha:
        @staticmethod
        def base_url() -> str:
            return "http://ha.test"

        @staticmethod
        def _headers() -> dict[str, str]:
            # As the real module does: its token is in the app's settings,
            # found through the app context, also on the camera's own thread.
            from flask import current_app

            assert current_app.config["SETTINGS_STORE"] is not None
            return {}

        @staticmethod
        def get_state(entity_id: str) -> dict[str, Any]:
            return {"attributes": {"supported_features": features[0]}}

        @staticmethod
        def _urlopen(req: Any, *, timeout: float) -> Any:
            opened.append(req.full_url)
            if "/camera_proxy/" in req.full_url:
                return io.BytesIO(_jpeg("green"))
            return _Stream()

    monkeypatch.setattr(native_pictures, "_ha", lambda _app: _Ha)
    client = app.test_client()
    auth = _register(app, client)
    scene = json.loads(json.dumps(SCENE))
    scene["sources"] = {"cam": {"picture": {"ha": "camera.porch"}}}
    scene["pages"][0]["root"] = {"type": "image", "bind": "cam", "live": 5}
    client.put("/devices/native/sticky/scene.json", json=scene)
    url = "/api/v1/device/sticky/native/image/cam?w=128&h=128&inks=0&fmt=jpeg"
    try:
        first = client.get(url, headers=auth)
        assert first.status_code == 200 and first.mimetype == "image/jpeg"
        img = Image.open(io.BytesIO(first.data)).convert("RGB")
        assert img.size == (128, 128)
        r, _g, b = img.getpixel((64, 64))
        assert r > 200 and b < 60
        assert opened == ["http://ha.test/api/camera_proxy_stream/camera.porch"]
        # Asked again before the camera has a new frame: the same one, not packed twice.
        assert client.get(url, headers=auth).data == first.data
        # The camera's next frame is the next answer; the stream was opened once.
        more.set()
        for _ in range(100):
            again = client.get(url, headers=auth)
            if again.data != first.data:
                break
            time.sleep(0.02)
        r, _g, b = Image.open(io.BytesIO(again.data)).convert("RGB").getpixel((64, 64))
        assert b > 200 and r < 60
        assert opened.count("http://ha.test/api/camera_proxy_stream/camera.porch") == 1
        assert native_live.watching() == ["camera.porch"]

        # A camera that is a video stream: Home Assistant's made-up run of
        # JPEGs is not read at all, and it is asked for stills.
        done.set()
        native_live.stop_all()
        opened.clear()
        features[0] = 2
        still = client.get(url, headers=auth)
        r, g, b = Image.open(io.BytesIO(still.data)).convert("RGB").getpixel((64, 64))
        assert g > 100 and r < 60 and b < 60
        assert opened and all("/api/camera_proxy/camera.porch" in u for u in opened)
    finally:
        more.set()
        done.set()
        native_live.stop_all()


def test_a_video_camera_is_watched_over_webrtc(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where Home Assistant offers WebRTC for a camera, the server is its
    viewer: the offer goes over the WebSocket API, the answer comes back as
    an event, and the pictures are decoded out of the video that follows. The
    other end here is a real one, in this process: aiortc answering with a
    track of blue pictures, so the video crosses a real connection."""
    import asyncio
    import contextlib
    import io
    import queue
    import threading

    pytest.importorskip("av")
    aiortc = pytest.importorskip("aiortc")
    import av
    from PIL import Image

    from app import native_live, native_pictures

    class _Blue(aiortc.VideoStreamTrack):  # type: ignore[misc]
        async def recv(self) -> Any:
            pts, time_base = await self.next_timestamp()
            frame = av.VideoFrame.from_image(Image.new("RGB", (320, 240), "#1030e0"))
            frame.pts, frame.time_base = pts, time_base
            return frame

    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    peers: list[Any] = []
    sent: list[dict[str, Any]] = []

    async def _answer(offer: str) -> str:
        pc = aiortc.RTCPeerConnection()
        peers.append(pc)
        pc.addTrack(_Blue())
        await pc.setRemoteDescription(aiortc.RTCSessionDescription(sdp=offer, type="offer"))
        await pc.setLocalDescription(await pc.createAnswer())
        return str(pc.localDescription.sdp)

    class _Socket:
        def __init__(self) -> None:
            self.said: queue.Queue[str] = queue.Queue()

        def send(self, text: str) -> None:
            command = json.loads(text)
            sent.append(command)
            self.said.put(
                json.dumps({"id": command["id"], "type": "result", "success": True, "result": None})
            )
            event = {"type": "session", "session_id": "one"}
            self.said.put(json.dumps({"id": command["id"], "type": "event", "event": event}))
            answer = asyncio.run_coroutine_threadsafe(_answer(command["offer"]), loop).result(20)
            event = {"type": "answer", "answer": answer}
            self.said.put(json.dumps({"id": command["id"], "type": "event", "event": event}))

        def recv(self, timeout: float | None = None) -> str:
            try:
                return self.said.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError from None

    class _Ha:
        @staticmethod
        def base_url() -> str:
            return "http://ha.test"

        @staticmethod
        def _headers() -> dict[str, str]:
            return {}

        @staticmethod
        def get_state(entity_id: str) -> dict[str, Any]:
            return {"attributes": {"supported_features": 2}}

        @staticmethod
        @contextlib.contextmanager
        def ws_open(*, timeout: float = 15.0) -> Any:
            yield _Socket()

        @staticmethod
        def ws_command(command: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
            raise AssertionError("HLS was asked for though WebRTC gave pictures")

        @staticmethod
        def _urlopen(req: Any, *, timeout: float) -> Any:
            # Its still, shown while the video is being opened.
            return io.BytesIO(_jpeg("green"))

    monkeypatch.setattr(native_pictures, "_ha", lambda _app: _Ha)
    client = app.test_client()
    auth = _register(app, client)
    scene = json.loads(json.dumps(SCENE))
    scene["sources"] = {"cam": {"picture": {"ha": "camera.printer"}}}
    scene["pages"][0]["root"] = {"type": "image", "bind": "cam", "live": True}
    client.put("/devices/native/sticky/scene.json", json=scene)
    url = "/api/v1/device/sticky/native/image/cam?w=128&h=96&inks=0&fmt=jpeg"
    try:
        seen = (0, 0, 0)
        for _ in range(400):
            got = client.get(url, headers=auth)
            assert got.status_code == 200 and got.mimetype == "image/jpeg"
            seen = Image.open(io.BytesIO(got.data)).convert("RGB").getpixel((64, 48))
            if seen[2] > 180 and seen[1] < 100:
                break
            time.sleep(0.02)
        # The video's own picture, not the still.
        assert seen[2] > 180 and seen[0] < 80 and seen[1] < 100
        assert sent[0]["type"] == "camera/webrtc/offer" and sent[0]["entity_id"] == "camera.printer"
        assert "m=video" in sent[0]["offer"]
    finally:
        native_live.stop_all()
        for pc in peers:
            asyncio.run_coroutine_threadsafe(pc.close(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        runner.join(10)
        loop.close()


def test_a_fast_video_camera_has_every_second_picture_kept() -> None:
    """A camera at 60 pictures a second is thinned to 30, not to 20, and one
    at 30 keeps them all: which pictures are kept goes by their own stamps,
    with a little to spare."""
    from app import native_live

    def kept_of(fps: float, seconds: int = 2) -> int:
        kept: float | None = None
        count = 0
        for i in range(int(fps * seconds)):
            at = i / fps
            if native_live.keeps(at, kept):
                kept = at
                count += 1
        return count

    assert kept_of(60) == 60
    assert kept_of(50) == 50
    assert kept_of(30) == 60
    assert kept_of(25) == 50
    assert kept_of(15) == 30
    assert kept_of(10) == 20
    # A stream that starts its stamps again is not held up by the old one.
    assert native_live.keeps(0.0, 12.5)


def test_a_video_camera_is_decoded_from_its_stream(
    app: Flask, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import contextlib
    import io
    import sys

    av = pytest.importorskip("av")
    from PIL import Image

    from app import native_live, native_pictures

    # A second of video: blue all through.
    clip = tmp_path / "camera.mp4"
    with av.open(str(clip), "w") as out:
        stream = out.add_stream("mpeg4", rate=15)
        stream.width, stream.height, stream.pix_fmt = 320, 240, "yuv420p"
        for _ in range(15):
            frame = av.VideoFrame.from_image(Image.new("RGB", (320, 240), "#1030e0"))
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)
    asked: list[dict[str, Any]] = []
    offered: list[dict[str, Any]] = []

    class _Ha:
        @staticmethod
        def base_url() -> str:
            return "http://ha.test"

        @staticmethod
        def _headers() -> dict[str, str]:
            return {}

        @staticmethod
        def get_state(entity_id: str) -> dict[str, Any]:
            return {"attributes": {"supported_features": 2}}

        @staticmethod
        @contextlib.contextmanager
        def ws_open(*, timeout: float = 15.0) -> Any:
            # A camera Home Assistant has no WebRTC for: the offer is refused.
            class _Refuses:
                def send(self, text: str) -> None:
                    offered.append(json.loads(text))

                def recv(self, timeout: float | None = None) -> str:
                    error = {
                        "code": "webrtc_offer_failed",
                        "message": "Camera does not support WebRTC",
                    }
                    return json.dumps({"id": 1, "type": "result", "success": False, "error": error})

            yield _Refuses()

        @staticmethod
        def ws_command(command: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
            asked.append(command)
            return {"success": True, "result": {"url": clip.as_uri()}}

        @staticmethod
        def _urlopen(req: Any, *, timeout: float) -> Any:
            # Its still, shown while the video is being opened.
            return io.BytesIO(_jpeg("green"))

    monkeypatch.setattr(native_pictures, "_ha", lambda _app: _Ha)
    client = app.test_client()
    auth = _register(app, client)
    scene = json.loads(json.dumps(SCENE))
    scene["sources"] = {"cam": {"picture": {"ha": "camera.printer"}}}
    scene["pages"][0]["root"] = {"type": "image", "bind": "cam", "live": True}
    client.put("/devices/native/sticky/scene.json", json=scene)
    url = "/api/v1/device/sticky/native/image/cam?w=128&h=96&inks=0&fmt=jpeg"
    try:
        seen = (0, 0, 0)
        for _ in range(200):
            got = client.get(url, headers=auth)
            assert got.status_code == 200 and got.mimetype == "image/jpeg"
            img = Image.open(io.BytesIO(got.data)).convert("RGB")
            assert img.size == (128, 96)
            seen = img.getpixel((64, 48))
            if seen[2] > 180 and seen[1] < 100:
                break
            time.sleep(0.02)
        # The video's own picture, not the still.
        assert seen[2] > 180 and seen[0] < 80 and seen[1] < 100
        # WebRTC was tried first and refused; HLS had the camera after that.
        if "aiortc" in sys.modules:
            assert offered and offered[0]["type"] == "camera/webrtc/offer"
        assert asked[0] == {"type": "camera/stream", "entity_id": "camera.printer", "format": "hls"}
    finally:
        native_live.stop_all()


def test_a_live_picture_is_sized_by_its_quality_for_a_screen_that_scales() -> None:
    from app import native_pictures
    from app.native_routes import _live_quality

    # A screen that shows a picture as it comes is sent the size it asked for.
    assert native_pictures.live_size(1275, 677, "low", fit=False) == (1275, 677)
    # One that scales is sent whole blocks, and a share of the size.
    assert native_pictures.live_size(1275, 677, "high", fit=True) == (1264, 672)
    assert native_pictures.live_size(1280, 800, "low", fit=True) == (640, 400)
    assert native_pictures.live_size(1280, 800, "medium", fit=True) == (848, 528)
    assert native_pictures.live_size(1280, 800, "what", fit=True) == (1280, 800)
    assert native_pictures.live_size(20, 20, "low", fit=True) == (16, 16)

    pages = [
        {
            "root": {
                "type": "box",
                "children": [
                    {"type": "image", "bind": "still", "quality": "low"},
                    {"type": "image", "bind": "cam", "live": 10, "quality": "low"},
                    {"type": "image", "bind": "other", "live": True, "quality": "best"},
                ],
            }
        }
    ]
    assert _live_quality(pages, "cam") == "low"
    assert _live_quality(pages, "still") is None
    assert _live_quality(pages, "other") is None


def test_a_screen_s_own_sheet_changes_its_panel_and_its_light(app: Flask) -> None:
    client = app.test_client()
    token = _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    app.config["NATIVE_HUB"].note_firmware("sticky", True, True)
    client.put("/devices/native/sticky/scene.json", json=SCENE)

    def scene() -> dict[str, Any]:
        return client.get("/api/v1/device/sticky/native/scene", headers=token).get_json()

    def act(action: str, value: Any) -> int:
        return client.post(
            "/api/v1/device/sticky/native/action",
            headers=token,
            json={"id": action, "value": value},
        ).status_code

    # With one panel there is nothing to choose from, and no level was set.
    assert "_panels" not in scene() and "light" not in scene()
    made = client.post(
        "/pages/new",
        data={"layout_kind": "native", "native_device": "sticky", "name": "Evening"},
    )
    second = made.headers["Location"].rsplit("panel=", 1)[1]
    assert scene()["_panels"] == [
        {"id": "main", "name": "Control panel"},
        {"id": second, "name": "Evening"},
    ]
    assert scene()["_panel"] == "main"
    # The panel chosen on the glass is the one the screen draws from then on.
    assert act("_panel", second) == 200
    assert native_routes.active_panel(device) == second
    assert scene()["_panel"] == second
    assert act("_panel", "nosuch") == 422
    assert act("_panel", 7) == 422
    assert native_routes.active_panel(device) == second
    # The level set on the glass is kept and handed back, within its limits.
    assert act("_light", 45) == 200
    assert scene()["light"] == 45
    assert act("_light", 2) == 200
    assert scene()["light"] == 10
    assert act("_light", "bright") == 422
    assert act("_light", True) == 422
    assert scene()["light"] == 10
    # All of it is no level at all: the scene says nothing.
    assert act("_light", 100) == 200
    assert "light" not in scene()


def test_the_sheet_s_touch_settings_are_kept_and_handed_back(app: Flask) -> None:
    client = app.test_client()
    token = _register(app, client)
    app.config["NATIVE_HUB"].note_firmware("sticky", True, True)
    client.put("/devices/native/sticky/scene.json", json=SCENE)

    def scene() -> dict[str, Any]:
        return client.get("/api/v1/device/sticky/native/scene", headers=token).get_json()

    def act(action: str, value: Any) -> int:
        return client.post(
            "/api/v1/device/sticky/native/action",
            headers=token,
            json={"id": action, "value": value},
        ).status_code

    # Nothing chosen: Normal, and no ring, which the scene says by saying nothing.
    assert "touch" not in scene() and "touch_ring" not in scene()
    # How firm a touch is taken, as chosen on the glass.
    assert act("_touch", "firm") == 200
    assert scene()["touch"] == "firm"
    assert act("_touch", "light") == 200
    assert scene()["touch"] == "light"
    assert act("_touch", "hard") == 422
    assert act("_touch", 2) == 422
    assert act("_touch", None) == 422
    assert scene()["touch"] == "light"
    assert act("_touch", "normal") == 200
    assert "touch" not in scene()
    # The ring where the glass is touched, the person's own.
    assert act("_touch_ring", True) == 200
    assert scene()["touch_ring"] is True
    assert act("_touch_ring", "yes") == 422
    assert act("_touch_ring", 1) == 422
    assert scene()["touch_ring"] is True
    assert act("_touch_ring", False) == 200
    assert "touch_ring" not in scene()


def test_what_a_hand_chose_on_the_sheet_wins_over_the_scene(app: Flask) -> None:
    client = app.test_client()
    token = _register(app, client)
    app.config["NATIVE_HUB"].note_firmware("sticky", True, True)
    client.put(
        "/devices/native/sticky/scene.json",
        json={**SCENE, "touch": "firm", "touch_ring": True},
    )

    def scene() -> dict[str, Any]:
        return client.get("/api/v1/device/sticky/native/scene", headers=token).get_json()

    def act(action: str, value: Any) -> int:
        return client.post(
            "/api/v1/device/sticky/native/action",
            headers=token,
            json={"id": action, "value": value},
        ).status_code

    # Until a hand chooses, the scene's own words stand.
    assert scene()["touch"] == "firm" and scene()["touch_ring"] is True
    assert act("_touch", "normal") == 200
    assert act("_touch_ring", False) == 200
    assert "touch" not in scene() and "touch_ring" not in scene()


def test_the_sheet_s_credits_are_names_with_an_at_before_them() -> None:
    shown = native_credits.shown()
    makers = shown[: len(native_credits.CREDITS)]
    assert len(native_credits.CREDITS) > 0
    assert all(
        name.startswith("@") and name[1:] == plain
        for name, plain in zip(makers, native_credits.CREDITS, strict=True)
    )


def test_the_sponsors_follow_the_makers_under_a_line_of_their_own() -> None:
    shown = native_credits.shown()
    rest = shown[len(native_credits.CREDITS) :]
    assert rest[:2] == [" ", native_credits.SPONSORS_HEAD]
    assert rest[2:] == [f"@{name}" for name in native_credits.SPONSORS]
    # The sheet leaves out an empty line: the gap must be a space, not "".
    assert all(line for line in shown)


def test_a_detailed_history_says_its_zone_only_when_one_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app import native_pictures

    monkeypatch.setattr(native_pictures, "_ha", lambda app: None)
    flask_app = Flask(__name__)
    # Left to the system: no "tz", and the device works its zone out itself.
    assert "tz" not in native_pictures.history_detail(flask_app, "sensor.t", 24, 4)
    flask_app.config["RESOLVE_TIMEZONE"] = lambda: None
    assert "tz" not in native_pictures.history_detail(flask_app, "sensor.t", 24, 4)
    # Set under Settings: its offset at the end of the graph, in seconds east of UTC.
    zone = ZoneInfo("Australia/Adelaide")
    flask_app.config["RESOLVE_TIMEZONE"] = lambda: zone
    got = native_pictures.history_detail(flask_app, "sensor.t", 24, 4)
    offset = datetime.fromtimestamp(got["to"], zone).utcoffset()
    assert offset is not None and got["tz"] == int(offset.total_seconds())
    assert got["tz"] in (9 * 3600 + 1800, 10 * 3600 + 1800)


def test_the_editor_is_told_what_will_not_draw(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    scene = {
        "scene": 0,
        "pages": [
            {
                "id": "home",
                "root": {
                    "type": "box",
                    "children": [{"type": "text", "text": "Hi", "colour": "#fff"}],
                },
            }
        ],
    }
    got = client.post("/devices/native/sticky/warnings.json", json=scene).get_json()
    assert got["ok"] is True
    assert got["warnings"] == [
        'page[0] "home" > box > text[0]: unknown key "colour" on a text: it is ignored'
        ' (did you mean "color"?)'
    ]
    # Nothing is saved, and what is not JSON is said so.
    assert "colour" not in json.dumps(client.get("/devices/native/sticky/scene.json").get_json())
    bad = client.post(
        "/devices/native/sticky/warnings.json", data="{", content_type="application/json"
    )
    assert bad.status_code == 400


def test_first_draft_is_empty_and_stale_editor_saves_are_refused(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    url = "/devices/native/sticky/scene.json?panel=main"
    draft = client.get(url)
    assert draft.status_code == 200
    assert draft.get_json()["pages"][0]["root"]["children"] == []
    assert draft.get_json()["look"] == "studio"
    assert (
        client.get("/api/v1/device/sticky/native/scene", headers=auth).get_json()["pages"]
        == native_routes.DEFAULT_SCENE["pages"]
    )
    assert client.get(url.replace("main", "missing")).status_code == 404
    headers = {"If-Match": draft.headers["ETag"]}
    saved = client.put(url, json=SCENE, headers=headers)
    assert saved.status_code == 200
    assert saved.get_json()["revision"] == client.get(url).get_etag()[0]
    assert client.put(url, json=draft.get_json(), headers=headers).status_code == 412
    assert client.get(url).get_json() == SCENE


def test_missing_lock_is_not_unlocked_or_operable(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    calls = []

    class House:
        state = "unavailable"

        @classmethod
        def get_state(cls, target: str) -> dict[str, str]:
            return {"state": cls.state}

        @staticmethod
        def call_service(domain: str, name: str, data: dict[str, Any]) -> None:
            calls.append((domain, name))

    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    scene = {**SCENE, "actions": {"door": {"ha": "lock.unlock", "entity_id": "lock.front"}}}
    native_routes.save_scene(device, scene)
    sources = {
        "status": {"ha": "lock.front", "lock_status": True},
        "legacy": {"ha": "lock.front", "on_state": "locked"},
    }
    for state in ("unavailable", "jammed", "unlocking"):
        House.state = state
        got = client.post("/devices/native/sticky/preview.json", json={"sources": sources})
        assert got.get_json()["values"] == {"status": state, "legacy": None}
        assert native_routes.run_action(app, device, "door", None)
    assert not calls
    House.state = "locked"
    assert native_routes.run_action(app, device, "door", None) is None
    assert calls == [("lock", "unlock")]


def test_legacy_lock_only_offers_a_guarded_toggle_in_a_known_state(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.test_client()
    _register(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")

    class House:
        state = "jammed"
        calls = 0

        @classmethod
        def get_state(cls, key: str) -> dict[str, str]:
            cls.calls += 1
            return {"state": cls.state}

    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    scene = {**SCENE, "sources": {"lamp": {"ha": "lock.front", "on_state": "locked"}}}
    native_routes.save_scene(device, scene)
    sent = native_routes.device_scene(device)
    switch, status = sent["pages"][0]["root"]["children"]
    assert switch["guard"] and status["type"] == "state"
    result = native_routes.resolve_values(app, device, sent)
    assert result[switch["while"]] is False and result[status["bind"]] == "jammed"
    assert House.calls == 1
    House.state = "locked"
    result = native_routes.resolve_values(app, device, sent)
    assert result[switch["while"]] is True and result[switch["bind"]] is True
    assert native_routes.load_scene(device) == scene


def test_native_preview_shares_the_last_reading_and_reports_its_reason(
    app: Flask, monkeypatch: Any
) -> None:
    from app import native_pictures

    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section(
        "app", {"location": {"name": "Test Hill", "latitude": 12.5, "longitude": 3.5}}
    )
    assert (
        client.get("/devices/native/sticky/tesserae.json").json["location"]["name"] == "Test Hill"
    )
    calls = []

    def probe(*args: Any) -> Any:
        calls.append(1)
        return None, "error", "Choose a place."

    monkeypatch.setattr(native_pictures, "widget_probe", probe)
    src = {"widget": "wind", "options": {}, "field": "speed", "native_bytes": 12}
    got = client.post(
        "/devices/native/sticky/preview.json",
        json={"sources": {"n1_nw_speed": src, "n1_nw_gust": {**src, "field": "gust"}}},
    ).json
    assert got["readings"] == {"n1": {"state": "error", "reason": "Choose a place."}}
    assert calls == [1]
