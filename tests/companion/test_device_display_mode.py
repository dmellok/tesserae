"""Companion selects a display's saved native panel or rendered frames."""

from __future__ import annotations

from typing import Any

import pytest
from flask import Flask

from app import native_routes
from app.device_loader import Device

from .test_companion_api import _CLIENT, _issue_companion_code, _pair, _seed_device, _validate
from .test_companion_api import app as app

_PATH = "/api/app/v1/devices/paper/display-mode"
_SCENE = {"pages": [{"id": "home", "root": {"type": "label", "text": "Private content"}}]}


def _register(app: Flask, kind: str = "seeed_reterminal_e1003") -> Device:
    app.config["SETTINGS_STORE"].patch_section("experiments", {"native_screens": True})
    width, height = (1872, 1404) if kind == "seeed_reterminal_e1003" else (480, 800)
    code = app.config["PAIRING_STORE"].issue(note="paper").code
    response = app.test_client().post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={"device_id": "paper", "kind": kind, "panel_w": width, "panel_h": height},
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    device: Device = app.config["DEVICE_REGISTRY"].get("paper")
    return device


def _heartbeat(app: Flask, device: Device, version: str = "1.74.0-dev", **extra: Any) -> Any:
    response = app.test_client().post(
        f"/api/v1/device/{device.id}/status",
        headers={"Authorization": f"Bearer {device.manifest['access_token']}"},
        json={"fw_version": version, **extra},
    )
    assert response.status_code == 200
    return response.get_json()["config"]


def _pair_headers(app: Flask) -> dict[str, str]:
    token = _pair(app.test_client(), _issue_companion_code(app)).get_json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("kind", ["seeed_reterminal_e1003", "seeed_reterminal_sticky"])
def test_display_mode_reaches_only_the_selected_device_on_next_heartbeat(
    app: Flask, kind: str
) -> None:
    client = app.test_client()
    headers = _pair_headers(app)
    device = _register(app, kind)
    other = app.config["DEVICE_REGISTRY"].get(_seed_device(app))
    native_routes.set_device_enabled(other, True)
    native_routes.add_panel(device, "Other")
    panel = native_routes.add_panel(device, "Morning")
    native_routes.save_scene(device, _SCENE, panel)
    assert native_routes.show_panel(device, panel)
    assert native_routes.add_timetable_entry(device, "08:30", [1, 3], panel) is None
    schedule = native_routes.timetable(device)
    before = native_routes.panels(device)
    mark = native_routes.scene_mark(device)
    _heartbeat(app, device, native=0, native_store=True)
    expected = {
        "device_id": "paper",
        "mode": "frames",
        "can_enable_native": True,
        "unavailable_reason": None,
        "panel_name": "Morning",
    }
    response = client.get(_PATH, headers=headers)
    assert response.status_code == 200
    assert response.cache_control.no_store
    assert response.get_json() == expected
    for mode in ("native", "native", "frames", "frames"):
        _validate({"mode": mode}, "DeviceDisplayModeRequest")
        saved = client.put(_PATH, headers=headers, json={"mode": mode})
        assert saved.status_code == 200
        _validate(saved.get_json(), "DeviceDisplayMode")
        assert saved.get_json() == {**expected, "mode": mode}
        assert client.get(_PATH, headers=headers).get_json() == saved.get_json()
        assert _heartbeat(app, device, native=0)["native"] is (mode == "native")
        assert native_routes.active_panel(device) == panel
        assert native_routes.panels(device) == before
        assert native_routes.timetable(device) == schedule
        assert native_routes.scene_mark(device) == mark
        assert native_routes.load_scene(device) == _SCENE
        assert native_routes.device_enabled(other)


def _blocked(app: Flask, headers: dict[str, str], reason: str, path: str = _PATH) -> None:
    client = app.test_client()
    view = client.get(path, headers=headers).get_json()
    _validate(view, "DeviceDisplayMode")
    assert view["can_enable_native"] is False
    assert view["unavailable_reason"] == reason
    blocked = client.put(path, headers=headers, json={"mode": "native"})
    assert blocked.status_code == 409
    _validate(blocked.get_json(), "ErrorResponse")
    assert blocked.get_json()["error"]["code"] == "native_unavailable"
    assert client.get(path, headers=headers).get_json() == view


def test_native_requires_a_saved_panel_and_fresh_firmware_advertisement(app: Flask) -> None:
    headers = _pair_headers(app)
    device = _register(app)
    _heartbeat(app, device, native=0)
    _blocked(app, headers, "no_panel")
    native_routes.add_panel(device, "Empty")
    _blocked(app, headers, "no_panel")
    native_routes.save_scene(device, _SCENE)
    # After a server restart the persisted status can still say native: 0.
    app.config["NATIVE_HUB"] = native_routes.NativeHub()
    _blocked(app, headers, "firmware_unknown")
    _heartbeat(app, device, "1.68.0")
    assert app.config["DEVICE_STATUS"]["paper"]["parsed"]["native"] == 0
    _blocked(app, headers, "unsupported_firmware")
    _heartbeat(app, device, "1.68.0", native=0)
    _blocked(app, headers, "unsupported_firmware")
    _heartbeat(app, device, "1.74.0")
    _blocked(app, headers, "unsupported_firmware")
    _heartbeat(app, device, "1.74.0", native=False)
    _blocked(app, headers, "unsupported_firmware")
    _heartbeat(app, device, "unknown", native=0)
    _blocked(app, headers, "firmware_unknown")
    _heartbeat(app, device, "1.69.0", native=0)
    assert app.test_client().get(_PATH, headers=headers).get_json()["can_enable_native"]
    assert not native_routes.device_enabled(device)


def test_neither_selection_changes_an_unsupported_display(app: Flask) -> None:
    headers = _pair_headers(app)
    other = _seed_device(app)
    device = app.config["DEVICE_REGISTRY"].get(other)
    native_routes.set_device_enabled(device, True)
    path = _PATH.replace("paper", other)
    _blocked(app, headers, "unsupported_device", path)
    response = app.test_client().put(path, headers=headers, json={"mode": "frames"})
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "native_unavailable"
    assert native_routes.device_enabled(device)


def test_frames_remains_available_without_a_heartbeat_or_experiment(app: Flask) -> None:
    device = _register(app)
    headers = _pair_headers(app)
    native_routes.save_scene(device, _SCENE)
    for enabled, reason in ((True, "firmware_unknown"), (False, "feature_disabled")):
        app.config["SETTINGS_STORE"].patch_section("experiments", {"native_screens": enabled})
        native_routes.set_device_enabled(device, True)
        _blocked(app, headers, reason)
        saved = app.test_client().put(_PATH, headers=headers, json={"mode": "frames"})
        assert saved.status_code == 200
        assert saved.get_json()["mode"] == "frames"
        assert not native_routes.device_enabled(device)
        assert native_routes.load_scene(device) == _SCENE
    assert _heartbeat(app, device, "1.68.0")["native"] is False


def test_display_mode_requires_companion_scopes_and_strict_input(app: Flask) -> None:
    device = _register(app)
    client = app.test_client()
    headers = _pair_headers(app)
    device_auth = {"Authorization": f"Bearer {device.manifest['access_token']}"}
    tokens = app.config["COMPANION_TOKENS"]
    for call in (client.get, client.put):
        assert call(_PATH).status_code == 401
        assert call(_PATH, headers=device_auth).status_code == 401
        for missing in ("unknown", "seeed_reterminal_e1003"):
            assert call(_PATH.replace("paper", missing), headers=headers).status_code == 404
        for read in ("devices:read", "dashboards:read"):
            token, _ = tokens.issue(client=_CLIENT, scopes=[read, "device_setup:write"])
            assert call(_PATH, headers={"Authorization": f"Bearer {token}"}).status_code == 403
    token, record = tokens.issue(client=_CLIENT, scopes=["devices:read", "dashboards:read"])
    old = {"Authorization": f"Bearer {token}"}
    assert client.get(_PATH, headers=old).status_code == 200
    assert client.put(_PATH, headers=old, json={"mode": "frames"}).status_code == 403
    assert tokens.set_optional_scope(record.token_id, "device_setup:write", granted=True)
    assert (
        "device_setup:write" in client.get("/api/app/v1/session", headers=old).get_json()["scopes"]
    )
    assert client.put(_PATH, headers=old, json={"mode": "frames"}).status_code == 200
    assert _heartbeat(app, device, native=0)["native"] is False
    malformed: list[Any] = [
        [],
        {},
        {"mode": []},
        {"mode": "wifi"},
        {"mode": "frames", "panel": "x"},
    ]
    for invalid in malformed:
        assert client.put(_PATH, headers=headers, json=invalid).status_code == 400
    assert not native_routes.device_enabled(device)
