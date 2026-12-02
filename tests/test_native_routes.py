"""Native devices: the scene, the value stream and actions (app/native_routes.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app import native_routes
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


def _parse(chunk: str) -> tuple[str, Any]:
    name, _, rest = chunk.partition("\n")
    return name[7:], json.loads(rest.partition("data: ")[2].strip())


def test_scene_needs_the_device_token(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    assert client.get("/api/v1/device/sticky/native/scene").status_code == 401
    resp = client.get("/api/v1/device/sticky/native/scene", headers=auth)
    assert resp.status_code == 200
    assert resp.get_json() == native_routes.DEFAULT_SCENE


def test_editor_saves_a_scene_and_refuses_one_without_pages(app: Flask) -> None:
    client = app.test_client()
    auth = _register(app, client)
    bad = client.put("/devices/native/sticky/scene.json", json={"pages": []})
    assert bad.status_code == 400
    assert "no pages" in bad.get_json()["error"]
    ok = client.put("/devices/native/sticky/scene.json", json=SCENE)
    assert ok.status_code == 200
    assert ok.get_json() == {"ok": True, "connected": False}
    assert client.get("/api/v1/device/sticky/native/scene", headers=auth).get_json() == SCENE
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
    assert heartbeat_config()["native"] is True
    client.post("/devices/native/sticky/enabled.json", json={"enabled": False})
    assert heartbeat_config()["native"] is False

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
