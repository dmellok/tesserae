"""MCP API (agentic canvas dashboards): the token-authed /api/mcp surface.

Covers the experiment gate, token-or-loopback auth, the canvas create/get/set
roundtrip + 422 validation, the grid-page guardrail, and the preview/push paths
(with the renderer + push manager mocked so no Chromium is spun up).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.push import PushResult
from app.state.page_store import Page

_FAKE_PNG = b"\x89PNG\r\n\x1a\nfake-bytes"
_REMOTE = {"REMOTE_ADDR": "203.0.113.9"}  # a non-loopback client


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


def _enable(app: Flask) -> None:
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})


def _set_token(app: Flask, token: str) -> None:
    app.config["SETTINGS_STORE"].patch_section("app", {"mcp_token_secret": token})


def _create_page(client: Any, name: str = "Agent board") -> str:
    resp = client.post("/api/mcp/pages", json={"name": name, "w": 800, "h": 480})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return str(resp.get_json()["id"])


# -- gate + auth --------------------------------------------------------


def test_404_when_switched_off(app: Flask) -> None:
    # Switched off in Settings → the whole surface 404s.
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": False})
    assert app.test_client().get("/api/mcp/catalog").status_code == 404


def test_loopback_allowed_without_token(app: Flask) -> None:
    _enable(app)
    resp = app.test_client().get("/api/mcp/catalog")
    assert resp.status_code == 200
    assert "widgets" in resp.get_json()


def test_remote_without_token_401(app: Flask) -> None:
    _enable(app)
    resp = app.test_client().get("/api/mcp/catalog", environ_overrides=_REMOTE)
    assert resp.status_code == 401


def test_remote_with_token_ok(app: Flask) -> None:
    _enable(app)
    _set_token(app, "s3cret-token")
    resp = app.test_client().get(
        "/api/mcp/catalog",
        headers={"Authorization": "Bearer s3cret-token"},
        environ_overrides=_REMOTE,
    )
    assert resp.status_code == 200


def _remote_get(app: Flask, token: str) -> int:
    resp = app.test_client().get(
        "/api/mcp/catalog",
        headers={"Authorization": f"Bearer {token}"},
        environ_overrides=_REMOTE,
    )
    return int(resp.status_code)


def test_each_listed_token_authorises_and_a_revoked_one_stops(app: Flask) -> None:
    from app import mcp_tokens

    _enable(app)
    store = app.config["SETTINGS_STORE"]
    # The single token from before, then one for each of two more computers.
    _set_token(app, "s3cret-token")
    laptop = mcp_tokens.add_token(store, "Laptop")
    work = mcp_tokens.add_token(store, "Work Mac")

    assert _remote_get(app, "s3cret-token") == 200
    assert _remote_get(app, laptop.token) == 200
    assert _remote_get(app, work.token) == 200
    assert _remote_get(app, laptop.token + work.token) == 401

    mcp_tokens.revoke_token(store, laptop.id)
    assert _remote_get(app, laptop.token) == 401
    assert _remote_get(app, "s3cret-token") == 200
    assert _remote_get(app, work.token) == 200


def test_a_call_records_when_its_token_was_last_used_once_a_minute(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import mcp_tokens

    _enable(app)
    store = app.config["SETTINGS_STORE"]
    laptop = mcp_tokens.add_token(store, "Laptop")
    work = mcp_tokens.add_token(store, "Work Mac")
    clock = {"now": 2_000_000_000.0}
    monkeypatch.setattr(mcp_tokens.time, "time", lambda: clock["now"])

    # A call that is refused records nothing.
    assert _remote_get(app, "wrong") == 401
    assert mcp_tokens.get_token(store, laptop.id).last_used_at == 0.0

    assert _remote_get(app, laptop.token) == 200
    assert mcp_tokens.get_token(store, laptop.id).last_used_at == clock["now"]
    assert mcp_tokens.get_token(store, work.id).last_used_at == 0.0

    # A burst inside the minute does not write the tokens again.
    written: list[dict] = []
    real = store.patch_section

    def counting(section: str, values: dict) -> None:
        if mcp_tokens.TOKENS_KEY in values:
            written.append(values)
        real(section, values)

    monkeypatch.setattr(store, "patch_section", counting)
    first_use = clock["now"]
    for step in (1.0, 20.0, 59.0):
        clock["now"] = first_use + step
        assert _remote_get(app, laptop.token) == 200
    assert written == []
    assert mcp_tokens.get_token(store, laptop.id).last_used_at == first_use

    clock["now"] = first_use + 61.0
    assert _remote_get(app, laptop.token) == 200
    assert len(written) == 1
    assert mcp_tokens.get_token(store, laptop.id).last_used_at == first_use + 61.0


def test_a_token_presented_from_this_computer_is_still_recorded(app: Flask) -> None:
    from app import mcp_tokens

    _enable(app)
    store = app.config["SETTINGS_STORE"]
    laptop = mcp_tokens.add_token(store, "Laptop")
    resp = app.test_client().get(
        "/api/mcp/catalog", headers={"Authorization": f"Bearer {laptop.token}"}
    )
    assert resp.status_code == 200
    assert mcp_tokens.get_token(store, laptop.id).last_used_at > 0


def test_no_token_reaches_a_log_line(app: Flask, caplog: pytest.LogCaptureFixture) -> None:
    import logging

    from app import mcp_tokens

    _enable(app)
    store = app.config["SETTINGS_STORE"]
    with caplog.at_level(logging.DEBUG):
        laptop = mcp_tokens.add_token(store, "Laptop")
        assert _remote_get(app, laptop.token) == 200
        assert _remote_get(app, "wrong-token-value") == 401
        mcp_tokens.rename_token(store, laptop.id, "Old laptop")
        mcp_tokens.revoke_token(store, laptop.id)
    assert laptop.token not in caplog.text
    assert "wrong-token-value" not in caplog.text


def test_remote_with_bad_token_401(app: Flask) -> None:
    _enable(app)
    _set_token(app, "s3cret-token")
    resp = app.test_client().get(
        "/api/mcp/catalog",
        headers={"Authorization": "Bearer wrong"},
        environ_overrides=_REMOTE,
    )
    assert resp.status_code == 401


@pytest.mark.parametrize("header", ["Authorization", "X-Tesserae-Token"])
@pytest.mark.parametrize(
    "presented,stored",
    [
        ("café", "s3cret-token"),
        ("café", "café"),
        ("s3cret-token", "café"),
        ("", "s3cret-token"),
        ("wrong", "s3cret-token"),
    ],
)
def test_malformed_or_non_ascii_credentials_are_unauthorised(
    app: Flask, header: str, presented: str, stored: str
) -> None:
    _enable(app)
    _set_token(app, stored)
    value = f"Bearer {presented}" if header == "Authorization" else presented
    response = app.test_client().get(
        "/api/mcp/catalog", headers={header: value}, environ_overrides=_REMOTE
    )
    assert response.status_code == 401


# -- agent docs (served to the bridge) ----------------------------------


def test_instructions_served_with_schema_and_text(app: Flask) -> None:
    from app import mcp_docs

    _enable(app)
    body = app.test_client().get("/api/mcp/instructions").get_json()
    assert body["schema"] == mcp_docs.DOCS_SCHEMA
    # Full canonical text, byte-for-byte, so the bridge can use it verbatim.
    assert body["instructions"] == mcp_docs.INSTRUCTIONS
    assert body["doc_shape"] == mcp_docs.DOC_SHAPE


def test_instructions_gated_by_the_switch(app: Flask) -> None:
    # Same gate as the rest of the surface: off → 404.
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": False})
    assert app.test_client().get("/api/mcp/instructions").status_code == 404


# -- discovery ----------------------------------------------------------


def test_catalog_and_widget_options(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    cat = client.get("/api/mcp/catalog").get_json()
    assert isinstance(cat["widgets"], list) and cat["widgets"]
    assert "appearance" in cat
    key = str(cat["widgets"][0]["key"])
    opts = client.get(f"/api/mcp/widgets/{key}/options")
    assert opts.status_code == 200
    assert opts.get_json()["key"] == key
    assert client.get("/api/mcp/widgets/not_a_widget/options").status_code == 404


def test_devices_shape(app: Flask) -> None:
    _enable(app)
    body = app.test_client().get("/api/mcp/devices").get_json()
    assert "devices" in body and isinstance(body["devices"], list)


def test_devices_surface_firmware_capabilities(app: Flask) -> None:
    """overlay / deck_cache flags from the device's live heartbeats ride
    along on the MCP device list so an agent knows which panels support
    instant tap echo, live value slots, and radio-off deck nav."""
    _enable(app)
    from app.device_service import create_instance

    result = create_instance(
        devices=app.config["DEVICE_REGISTRY"],
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="cap_panel",
        kind_id="esp32_client",
    )
    assert result.ok
    app.config["DEVICE_STATUS"]["cap_panel"] = {
        "overlay": {"schema": 1, "max_targets": 32},
        "deck_cache": {"schema": 1, "capacity_bytes": 7_900_000},
    }
    devices = app.test_client().get("/api/mcp/devices").get_json()["devices"]
    entry = next(d for d in devices if d["id"] == "cap_panel")
    assert entry["overlay"] == {"schema": 1, "max_targets": 32}
    assert entry["deck_cache"] == {"capacity_bytes": 7_900_000}
    assert entry["kind"] == "esp32_client"
    # v1.8 firmware (no max_targets field) reads as the baseline 8.
    app.config["DEVICE_STATUS"]["cap_panel"]["overlay"] = {"schema": 1}
    devices = app.test_client().get("/api/mcp/devices").get_json()["devices"]
    entry = next(d for d in devices if d["id"] == "cap_panel")
    assert entry["overlay"] == {"schema": 1, "max_targets": 8}
    # Patch-capable firmware surfaces its schema so an agent knows taps
    # on HA actions reflect on-glass automatically.
    app.config["DEVICE_STATUS"]["cap_panel"]["overlay"] = {"schema": 2, "max_targets": 32}
    devices = app.test_client().get("/api/mcp/devices").get_json()["devices"]
    entry = next(d for d in devices if d["id"] == "cap_panel")
    assert entry["overlay"] == {"schema": 2, "max_targets": 32}
    assert "proto" not in entry  # no v2 handshake yet
    # Protocol v2 firmware surfaces proto so an agent knows the panel
    # hit-tests locally against stable region ids (data-touch-id matters).
    app.config["DEVICE_STATUS"]["cap_panel"]["proto"] = {"v": 2}
    devices = app.test_client().get("/api/mcp/devices").get_json()["devices"]
    entry = next(d for d in devices if d["id"] == "cap_panel")
    assert entry["proto"] == {"v": 2}


def test_devices_report_active_picpak_photo_palette(app: Flask) -> None:
    from app.chroma import picpak
    from app.device_service import create_instance
    from app.mcp_api import _gamut_info

    _enable(app)
    client = app.test_client()
    store = app.config["SETTINGS_STORE"]
    status = app.config["DEVICE_STATUS"]
    for key, kind in (("desk", "picpak_client"), ("wall", "picpak_4_2"), ("note", "note4c_client")):
        assert create_instance(
            devices=app.config["DEVICE_REGISTRY"],
            renderers=app.config["RENDERER_REGISTRY"],
            data_root=app.config["DEVICE_DATA_ROOT"],
            instance_id=key,
            kind_id=kind,
        ).ok
        status[key] = {"parsed": {"picpak_chroma": 1}}

    def devices() -> dict[str, Any]:
        return {d["id"]: d for d in client.get("/api/mcp/devices").get_json()["devices"]}

    def assert_standard(entry: dict[str, Any]) -> None:
        standard = _gamut_info("bwry_4")
        assert {k: entry[k] for k in standard} == standard
        assert "picpak_chroma" not in entry

    assert_standard(devices()["desk"])
    # The NOTE4C shares the protocol and gamut. A capability flag alone
    # cannot opt that hardware into PicPak's photo format.
    store.update_item("devices", "note", {"picpak_chroma": {"mode": "photo", "panel": "B"}})
    assert_standard(devices()["note"])
    for key, profile in (("desk", "A"), ("wall", "B"), ("desk", "C")):
        store.update_item("devices", key, {"picpak_chroma": {"mode": "photo", "panel": profile}})
        entry = devices()[key]
        assert entry["gamut"] == "bwry_4" and entry["mono"] is False
        assert "Chroma 16" in entry["color_mode"]
        assert entry["colors"] == list(picpak.swatches(profile))
        assert entry["blends"] == []
        assert entry["picpak_chroma"] == {"mode": "photo", "profile": profile}

    # Lose firmware support on one device and switch the other back to Native.
    status["desk"] = {"parsed": {}}
    store.update_item("devices", "wall", {"picpak_chroma": {"mode": "standard", "panel": "B"}})
    current = devices()
    assert_standard(current["desk"])
    assert_standard(current["wall"])


def test_render_report_extracts_overlay_slots(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """The combined interactive extraction splits into tap_regions +
    overlay_slots, and slots normalize through the same validator the
    push-time sidecar uses."""
    _enable(app)
    fake = {
        "board": {"w": 800},
        "elements": [],
        "interactive": {
            "regions": [],
            "slots": [
                {
                    "x": 10,
                    "y": 20,
                    "w": 100,
                    "h": 40,
                    "key": "ha:sensor.temp",
                    "suffix": "°",
                    "align": "right",
                    "px": 32,
                    "weight": 700,
                },
                {"x": 1, "y": 1, "w": 10, "h": 10, "key": "not-ha", "px": 32, "weight": 400},
            ],
        },
    }
    monkeypatch.setattr("app.renderer.inspect_composed", lambda req, pool=None: fake)
    client = app.test_client()
    pid = _create_page(client)
    body = client.get(f"/api/mcp/pages/{pid}/render_report").get_json()
    assert len(body["overlay_slots"]) == 1
    assert body["overlay_slots"][0]["key"] == "ha:sensor.temp"


def test_render_report_debug_and_fresh(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """``?debug=1`` flips the InspectRequest to diagnostics mode, unwraps the
    renderer's ``{result, diagnostics}`` envelope, and merges the in-page diag
    (fonts / css / libraries) with the renderer-side capture (settle / console /
    network) into one ``diagnostics`` section. ``?fresh=1`` rides on the compose
    URL so widget-data caches are bypassed."""
    _enable(app)
    captured: dict[str, Any] = {}

    def fake_inspect(req: Any, pool: Any = None) -> Any:
        captured["req"] = req
        return {
            "result": {
                "board": {},
                "elements": [],
                "interactive": None,
                "diag": {"fonts": [{"family": "Inter", "status": "loaded"}], "css": []},
            },
            "diagnostics": {
                "settle": {"compose_signal": "fired", "goto_ms": 12},
                "console": [{"level": "error", "text": "[code-el x] script threw: boom"}],
                "page_errors": [],
                "network": [{"url": "http://x/f.woff2", "status": 404, "resource_type": "font"}],
            },
        }

    monkeypatch.setattr("app.renderer.inspect_composed", fake_inspect)
    client = app.test_client()
    pid = _create_page(client)
    body = client.get(f"/api/mcp/pages/{pid}/render_report?debug=1&fresh=1").get_json()
    req = captured["req"]
    assert req.diagnostics is True
    assert "fresh=1" in req.render.url
    diag = body["diagnostics"]
    assert diag["settle"]["compose_signal"] == "fired"
    assert diag["console"][0]["text"].startswith("[code-el x]")
    assert diag["network"][0]["status"] == 404
    assert diag["fonts"][0]["family"] == "Inter"  # in-page half merged in
    assert "diag" not in body  # merged, not duplicated


def test_render_report_debug_survives_fields_trim(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(app)

    def fake_inspect(req: Any, pool: Any = None) -> Any:
        return {
            "result": {"board": {}, "elements": [], "diag": {"fonts": []}},
            "diagnostics": {"settle": {}, "console": [], "page_errors": [], "network": []},
        }

    monkeypatch.setattr("app.renderer.inspect_composed", fake_inspect)
    client = app.test_client()
    pid = _create_page(client)
    body = client.get(f"/api/mcp/pages/{pid}/render_report?debug=1&fields=board").get_json()
    assert "diagnostics" in body and "elements" not in body


def test_render_report_default_has_no_diagnostics(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(app)
    captured: dict[str, Any] = {}

    def fake_inspect(req: Any, pool: Any = None) -> Any:
        captured["req"] = req
        return {"board": {}, "elements": []}

    monkeypatch.setattr("app.renderer.inspect_composed", fake_inspect)
    client = app.test_client()
    pid = _create_page(client)
    body = client.get(f"/api/mcp/pages/{pid}/render_report").get_json()
    assert captured["req"].diagnostics is False
    assert "fresh" not in captured["req"].render.url
    assert "diagnostics" not in body


def test_preview_fresh_bypasses_caches(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    urls: list[str] = []

    def fake_render(req: Any, pool: Any = None) -> bytes:
        urls.append(req.url)
        return _FAKE_PNG

    monkeypatch.setattr("app.renderer.render_to_png", fake_render)
    client = app.test_client()
    pid = _create_page(client)
    assert client.get(f"/api/mcp/pages/{pid}/preview.png").status_code == 200
    assert client.get(f"/api/mcp/pages/{pid}/preview.png?fresh=1").status_code == 200
    assert "fresh" not in urls[0]
    assert "fresh=1" in urls[1]


def test_icons_search_normalises_query(app: Flask) -> None:
    """A prefixed or underscored query still finds slugs: q=ph-heart and
    q=calendar_heart match, since the search normalises to bare slug form."""
    _enable(app)
    client = app.test_client()
    plain = client.get("/api/mcp/icons?q=heart").get_json()
    assert plain["matched"] > 0 and "heart" in plain["icons"]
    prefixed = client.get("/api/mcp/icons?q=ph-heart").get_json()
    assert prefixed["icons"] == plain["icons"]
    underscored = client.get("/api/mcp/icons?q=calendar_heart").get_json()
    assert "calendar-heart" in underscored["icons"]


def test_render_report_flags_invalid_icons(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """icon_invalid names every icon reference that would render a blank box:
    an unknown icon-element slug, an unknown weight, a bad bind-table value,
    and a ph-<name> markup class that isn't a real Phosphor icon. Valid refs
    (including the ph-/underscore spelling variants) stay unflagged."""
    _enable(app)
    monkeypatch.setattr(
        "app.renderer.inspect_composed", lambda req, pool=None: {"board": {}, "elements": []}
    )
    client = app.test_client()
    pid = _create_page(client)
    body = {
        "w": 800,
        "h": 480,
        "els": [
            {"id": "ok1", "kind": "icon", "icon": "heart", "x": 0, "y": 0, "w": 40, "h": 40},
            {"id": "ok2", "kind": "icon", "icon": "ph-heart", "x": 40, "y": 0, "w": 40, "h": 40},
            {
                "id": "bad_slug",
                "kind": "icon",
                "icon": "temperature",
                "x": 80,
                "y": 0,
                "w": 40,
                "h": 40,
            },
            {
                "id": "bad_weight",
                "kind": "icon",
                "icon": "heart",
                "weight": "solid",
                "x": 120,
                "y": 0,
                "w": 40,
                "h": 40,
            },
            {
                "id": "bad_bind",
                "kind": "rect",
                "x": 160,
                "y": 0,
                "w": 40,
                "h": 40,
                "bind": [
                    {
                        "source": "weather_now",
                        "field": "code",
                        "transform": "icon",
                        "params": {"table": {"0": "ph-sun"}, "default": "ph-not-an-icon"},
                    }
                ],
            },
            {
                "id": "bad_markup",
                "kind": "code",
                "x": 200,
                "y": 0,
                "w": 100,
                "h": 100,
                "html": "<i class='ph-bold ph-heart'></i><i class='ph-bold ph-fake-glyph'></i>",
                "js": "",
            },
        ],
    }
    assert client.put(f"/api/mcp/pages/{pid}/canvas", json=body).status_code == 200
    report = client.get(f"/api/mcp/pages/{pid}/render_report").get_json()
    bad = {(e["el"], e.get("icon") or e.get("weight")) for e in report["icon_invalid"]}
    assert ("bad_slug", "temperature") in bad
    assert ("bad_weight", "solid") in bad
    assert ("bad_bind", "ph-not-an-icon") in bad
    assert ("bad_markup", "ph-fake-glyph") in bad
    flagged_els = {e["el"] for e in report["icon_invalid"]}
    assert "ok1" not in flagged_els and "ok2" not in flagged_els
    assert not any(e.get("icon") in ("ph-heart", "heart", "ph-sun") for e in report["icon_invalid"])


def test_services_listed_and_excluded_from_catalog(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    body = client.get("/api/mcp/services").get_json()
    assert "services" in body and isinstance(body["services"], list)
    keys = {str(s["key"]) for s in body["services"]}
    # The bundled reference services are present...
    assert {"rest_service", "openmeteo_service", "ha_service"} <= keys
    for svc in body["services"]:
        assert svc["name"] and "options" in svc
    # ...and none of them leak into the placeable widget catalog.
    cat_keys = {str(w["key"]) for w in client.get("/api/mcp/catalog").get_json()["widgets"]}
    assert not (keys & cat_keys)


def test_service_probe_returns_discovery(app: Flask) -> None:
    # A service probed with empty options returns its self-describing scope map,
    # the convention the agent relies on to explore the API.
    _enable(app)
    body = app.test_client().post("/api/mcp/widgets/openmeteo_service/data", json={"options": {}})
    assert body.status_code == 200
    data = body.get_json()["data"]
    assert data["service"] == "open-meteo" and "scopes" in data


# -- canvas CRUD --------------------------------------------------------


def test_create_get_set_roundtrip(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)

    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    assert doc["w"] == 800 and doc["h"] == 480 and doc["els"] == []

    new_doc = {
        "w": 800,
        "h": 480,
        "els": [{"id": "e1", "kind": "text", "text": "Hi", "x": 10, "y": 10, "w": 200, "h": 60}],
    }
    saved = client.put(f"/api/mcp/pages/{pid}/canvas", json=new_doc)
    assert saved.status_code == 200
    assert saved.get_json()["elements"] == 1  # compact ack

    again = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    assert again["els"][0]["text"] == "Hi"

    # Marked as agent-made and listed.
    pages = client.get("/api/mcp/pages").get_json()["pages"]
    entry = next(p for p in pages if p["id"] == pid)
    assert entry["created_by"] == "mcp" and entry["elements"] == 1


def test_mcp_canvas_enforces_update_on_change_capability(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(app)
    weather = app.config["PLUGIN_REGISTRY"].get("weather_now")
    assert weather is not None
    monkeypatch.setitem(
        weather.manifest,
        "updates",
        {"on_change": [{"source": "test.weather"}]},
    )
    client = app.test_client()
    pid = _create_page(client)
    resp = client.put(
        f"/api/mcp/pages/{pid}/canvas",
        json={
            "els": [
                {"id": "capable", "widget": "weather_now", "update_on_change": True},
                {"id": "unsupported", "widget": "clock_analog", "update_on_change": True},
            ]
        },
    )
    assert resp.status_code == 200
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    by_id = {element["id"]: element for element in doc["els"]}
    assert by_id["capable"]["update_on_change"] is True
    assert by_id["unsupported"]["update_on_change"] is False

    # A partial MCP widget swap cannot carry the old widget's opt-in forward.
    resp = client.patch(
        f"/api/mcp/pages/{pid}/elements/capable",
        json={"widget": "clock_analog"},
    )
    assert resp.status_code == 200
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    swapped = next(element for element in doc["els"] if element["id"] == "capable")
    assert swapped["update_on_change"] is False


def test_code_element_sources_a_service(app: Flask) -> None:
    # End-to-end: a code element names a service (rest_service) as a source, and
    # the composer resolves it through the same path a widget uses, injecting the
    # service's payload as ctx.data.<name>. Probed with no url, rest_service
    # returns its discovery map, so this stays offline.
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    body = {
        "w": 800,
        "h": 480,
        "els": [
            {
                "id": "c1",
                "kind": "code",
                "x": 0,
                "y": 0,
                "w": 400,
                "h": 300,
                "sources": [{"key": "rest_service", "name": "api", "options": {}}],
                "html": "<div id=out></div>",
                "js": "document.getElementById('out').textContent = ctx.data.api.service",
            }
        ],
    }
    assert client.put(f"/api/mcp/pages/{pid}/canvas", json=body).status_code == 200
    html = client.get(f"/compose/{pid}").get_data(as_text=True)
    # The discovery payload (service: "rest") reached the element's injected data.
    assert '"service": "rest"' in html or '"service":"rest"' in html


def test_delete_page(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    resp = client.delete(f"/api/mcp/pages/{pid}")
    assert resp.status_code == 200 and resp.get_json()["ok"] is True
    pages = client.get("/api/mcp/pages").get_json()["pages"]
    assert not any(p["id"] == pid for p in pages)
    # Gone now -> 404; a grid page is never deletable via this route.
    assert client.delete(f"/api/mcp/pages/{pid}").status_code == 404
    app.config["PAGE_STORE"].save(Page(id="grid9", name="Grid", layout_kind="grid"))
    assert client.delete("/api/mcp/pages/grid9").status_code == 404


def test_delete_page_in_a_lineup_is_409_until_remove_from_lineups(app: Flask) -> None:
    from app.state.deck_model import Deck, DeckPage

    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    other = _create_page(client)
    app.config["DECK_STORE"].upsert(
        Deck(id="rot", name="Rotation", pages=[DeckPage(page_id=pid), DeckPage(page_id=other)])
    )
    resp = client.delete(f"/api/mcp/pages/{pid}")
    body = resp.get_json()
    assert resp.status_code == 409
    assert body["error"] == "page_in_lineups" and body["lineups"] == ["Rotation"]
    assert "remove_from_lineups=true" in body["fix"]
    assert body["would_delete_lineups"] == []
    solo = _create_page(client)
    app.config["DECK_STORE"].upsert(Deck(id="solo", name="Solo", pages=[DeckPage(page_id=solo)]))
    assert client.delete(f"/api/mcp/pages/{solo}").get_json()["would_delete_lineups"] == ["Solo"]
    assert app.config["PAGE_STORE"].get(pid) is not None
    ok = client.delete(f"/api/mcp/pages/{pid}?remove_from_lineups=true")
    assert ok.status_code == 200 and ok.get_json()["removed_from_lineups"] == ["Rotation"]
    assert app.config["PAGE_STORE"].get(pid) is None
    assert app.config["DECK_STORE"].get("rot").page_ids == [other]


def test_set_canvas_compact_and_return_doc(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    body = {
        "w": 800,
        "h": 480,
        "els": [{"id": "e1", "kind": "rect", "x": 0, "y": 0, "w": 20, "h": 20}],
    }
    # Default: compact ack, no document echoed.
    ack = client.put(f"/api/mcp/pages/{pid}/canvas", json=body).get_json()
    assert ack["ok"] is True and ack["elements"] == 1 and ack["rev"] and "els" not in ack
    # Opt-in: full document.
    doc = client.put(f"/api/mcp/pages/{pid}/canvas?return=doc", json=body).get_json()
    assert "els" in doc and len(doc["els"]) == 1


def test_set_canvas_accepts_and_persists_shape_bindings(app: Flask) -> None:
    """The MCP surface accepts live shape bindings with no endpoint change: the
    write paths validate the Element model, which carries `bind`, so a bound shape
    round-trips through set_canvas -> get_canvas."""
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    bind = {
        "source": "weather_now",
        "options": {"location": "Melbourne"},
        "field": "temp",
        "transform": "color",
        "params": {"stops": [[5, "#4a5aa8"], [25, "#c08a2c"]], "else": "#900000"},
    }
    body = {
        "w": 800,
        "h": 480,
        "els": [{"id": "badge", "kind": "rect", "x": 0, "y": 0, "w": 60, "h": 30, "bind": [bind]}],
    }
    assert client.put(f"/api/mcp/pages/{pid}/canvas", json=body).status_code == 200
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    el = doc["els"][0]
    assert el["bind"][0]["transform"] == "color"
    assert el["bind"][0]["field"] == "temp"


def test_append_element_saves_incrementally(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    r1 = client.post(
        f"/api/mcp/pages/{pid}/elements",
        json={"kind": "text", "text": "hi", "x": 5, "y": 5, "w": 80, "h": 30},
    )
    assert r1.status_code == 200
    j1 = r1.get_json()
    assert j1["ok"] and j1["elements"] == 1 and j1["element_id"]
    r2 = client.post(
        f"/api/mcp/pages/{pid}/elements", json={"kind": "rect", "x": 0, "y": 0, "w": 40, "h": 40}
    )
    assert r2.get_json()["elements"] == 2  # accumulates
    # Bad element → 422.
    assert (
        client.post(f"/api/mcp/pages/{pid}/elements", json={"kind": "rect", "w": 0}).status_code
        == 422
    )


def test_probe_widget_data_returns_payload(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    resp = client.post("/api/mcp/widgets/weather_now/data", json={})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["key"] == "weather_now" and "data" in body
    assert client.post("/api/mcp/widgets/not_a_widget/data", json={}).status_code == 404


def test_probe_url_returns_fields(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    client = app.test_client()
    monkeypatch.setattr("app.net_guard.fetch_json", lambda url, headers=None: {"temp": 21})
    resp = client.post("/api/mcp/probe-url", json={"url": "https://api.example.com/w"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["data_source"] == "live"
    assert body["data"] == {"temp": 21}
    assert any(f["path"] == "temp" for f in body["fields"])


def test_probe_url_blocks_private_host(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    resp = client.post("/api/mcp/probe-url", json={"url": "http://10.0.0.1/x"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["data_source"] == "error"
    assert "error" in body["data"]


def test_probe_url_requires_url(app: Flask) -> None:
    _enable(app)
    assert app.test_client().post("/api/mcp/probe-url", json={}).status_code == 422


def test_catalog_omits_samples(app: Flask) -> None:
    _enable(app)
    cat = app.test_client().get("/api/mcp/catalog").get_json()
    assert cat["widgets"] and all("sample" not in w for w in cat["widgets"])


def test_set_invalid_returns_422(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    # w must be > 0 → a validation error with field-level details.
    resp = client.put(f"/api/mcp/pages/{pid}/canvas", json={"w": 0})
    assert resp.status_code == 422
    body = resp.get_json()
    assert body["error"] == "invalid canvas document"
    assert isinstance(body["details"], list) and body["details"]


def test_grid_page_write_rejected(app: Flask) -> None:
    _enable(app)
    # A grid dashboard is not a canvas → MCP writes/reads 404 (guardrail).
    app.config["PAGE_STORE"].save(Page(id="grid1", name="Grid", layout_kind="grid"))
    client = app.test_client()
    assert client.get("/api/mcp/pages/grid1/canvas").status_code == 404
    assert client.put("/api/mcp/pages/grid1/canvas", json={"w": 800}).status_code == 404


# -- preview + push (renderer / push manager mocked) --------------------


def test_preview_returns_png(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: _FAKE_PNG)
    client = app.test_client()
    pid = _create_page(client)
    resp = client.get(f"/api/mcp/pages/{pid}/preview.png")
    assert resp.status_code == 200 and resp.mimetype == "image/png"
    assert resp.get_data() == _FAKE_PNG


# -- faithful render / Screenshot Contract (widgets/<id>/render.png) ------


def _png_of_size(w: int, h: int) -> bytes:
    """A real PNG at exactly ``w x h`` so the render mock exercises the
    endpoint's dimensioning end to end (the browser viewport drives the size)."""
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format="PNG")
    return buf.getvalue()


def _viewport_render(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.renderer.render_to_png",
        lambda req, pool=None: _png_of_size(req.viewport_w, req.viewport_h),
    )


def test_render_png_lg_is_1200x800(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    from io import BytesIO

    from PIL import Image

    _enable(app)
    _viewport_render(monkeypatch)
    resp = app.test_client().get("/api/mcp/widgets/clock_analog/render.png?size=lg")
    assert resp.status_code == 200 and resp.mimetype == "image/png"
    assert Image.open(BytesIO(resp.get_data())).size == (1200, 800)


def test_render_png_explicit_wh_overrides_size(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    from io import BytesIO

    from PIL import Image

    _enable(app)
    _viewport_render(monkeypatch)
    resp = app.test_client().get("/api/mcp/widgets/clock_analog/render.png?w=300&h=200")
    assert resp.status_code == 200
    assert Image.open(BytesIO(resp.get_data())).size == (300, 200)


def test_render_png_wh_clamped(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    from io import BytesIO

    from PIL import Image

    _enable(app)
    _viewport_render(monkeypatch)
    resp = app.test_client().get("/api/mcp/widgets/clock_analog/render.png?w=999999&h=1")
    assert resp.status_code == 200
    # 4096 max / 16 min bounds (see composer.clamp_screenshot_dim).
    assert Image.open(BytesIO(resp.get_data())).size == (4096, 16)


def test_render_png_bad_wh_400(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    _viewport_render(monkeypatch)
    resp = app.test_client().get("/api/mcp/widgets/clock_analog/render.png?w=abc&h=200")
    assert resp.status_code == 400 and "error" in resp.get_json()


def test_render_png_unknown_widget_404(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: _FAKE_PNG)
    resp = app.test_client().get("/api/mcp/widgets/does_not_exist/render.png")
    assert resp.status_code == 404 and "error" in resp.get_json()


def test_render_png_render_unavailable_503(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)

    def _boom(req: Any, pool: Any = None) -> bytes:
        raise RuntimeError("no browser")

    monkeypatch.setattr("app.renderer.render_to_png", _boom)
    resp = app.test_client().get("/api/mcp/widgets/clock_analog/render.png?size=lg")
    assert resp.status_code == 503 and "error" in resp.get_json()


def test_render_png_bad_options_400(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: _FAKE_PNG)
    client = app.test_client()
    # Both spellings validate; malformed JSON is a 400, not a silent fallthrough.
    assert client.get("/api/mcp/widgets/clock_analog/render.png?opts=not-json").status_code == 400
    assert client.get("/api/mcp/widgets/clock_analog/render.png?options=%7Bbad").status_code == 400
    # Valid JSON that isn't an object is also rejected ([1,2]).
    assert (
        client.get("/api/mcp/widgets/clock_analog/render.png?opts=%5B1%2C2%5D").status_code == 400
    )
    # A valid object still renders.
    assert client.get("/api/mcp/widgets/clock_analog/render.png?opts=%7B%7D").status_code == 200


def test_render_png_unknown_fragment_400(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: _FAKE_PNG)
    resp = app.test_client().get("/api/mcp/widgets/weather_now/render.png?fragment=nope")
    assert resp.status_code == 400 and "error" in resp.get_json()


# -- AI background generation (fal.ai, Approach A) -----------------------


def test_generate_background_sets_bg_image(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    from app import fal_backgrounds as fb

    monkeypatch.setattr(fb, "resolve_fal_key", lambda reg, ss: "test-key")
    # Stand in for the fal round-trip: return a PNG sized to the canvas.
    monkeypatch.setattr(
        fb, "generate", lambda prompt, **kw: _png_of_size(kw["width"], kw["height"])
    )
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(
        f"/api/mcp/pages/{pid}/background",
        json={"prompt": "a calm foggy sea", "style": "watercolor", "fit": "cover"},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is True
    assert body["bg_image"].startswith("/renders/") and body["bg_image"].endswith(".png")
    # Persisted on the canvas doc so the render + editor pick it up.
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    assert doc["bg_image"] == body["bg_image"] and doc["bg_fit"] == "cover"
    # The asset was actually written under the renders dir.
    fname = body["bg_image"].split("/renders/")[1]
    assert (app.config["RENDERS_DIR"] / fname).exists()


def test_generate_background_requires_prompt(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    from app import fal_backgrounds as fb

    monkeypatch.setattr(fb, "resolve_fal_key", lambda reg, ss: "k")
    client = app.test_client()
    pid = _create_page(client)
    assert client.post(f"/api/mcp/pages/{pid}/background", json={}).status_code == 400


def test_generate_background_no_key_400(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    from app import fal_backgrounds as fb

    monkeypatch.setattr(fb, "resolve_fal_key", lambda reg, ss: None)
    client = app.test_client()
    pid = _create_page(client)
    r = client.post(f"/api/mcp/pages/{pid}/background", json={"prompt": "x"})
    assert r.status_code == 400 and "fal" in r.get_json()["error"].lower()


def test_generate_background_fal_failure_502(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    from app import fal_backgrounds as fb

    monkeypatch.setattr(fb, "resolve_fal_key", lambda reg, ss: "k")

    def _boom(prompt: str, **kw: Any) -> bytes:
        raise fb.FalError("fal.ai returned 401: bad key")

    monkeypatch.setattr(fb, "generate", _boom)
    client = app.test_client()
    pid = _create_page(client)
    r = client.post(f"/api/mcp/pages/{pid}/background", json={"prompt": "x"})
    assert r.status_code == 502 and "generation failed" in r.get_json()["error"]


def test_generate_background_unknown_page_404(app: Flask) -> None:
    _enable(app)
    r = app.test_client().post("/api/mcp/pages/nope/background", json={"prompt": "x"})
    assert r.status_code == 404


# -- code elements (HTML/CSS/JS fed by a widget's data) ------------------


def test_code_element_roundtrips_via_mcp(app: Flask) -> None:
    # An agent authors a code element through the existing element endpoint
    # (kind is a free string; source/html/css/js already on the model), and it
    # validates + persists.
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    code_el = {
        "kind": "code",
        "source": "weather_now",
        "options": {"location": "Melbourne"},
        "html": "<div id='o'></div>",
        "css": "#o{color:red}",
        "js": "document.getElementById('o').textContent = ctx.data ? 'ok' : 'none';",
        "x": 0,
        "y": 0,
        "w": 200,
        "h": 100,
    }
    r = client.post(f"/api/mcp/pages/{pid}/elements", json=code_el)
    assert r.status_code == 200, r.get_data(as_text=True)
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    e = doc["els"][0]
    assert e["kind"] == "code" and e["source"] == "weather_now"
    assert e["js"].startswith("document.getElementById") and e["css"] == "#o{color:red}"


def test_code_element_multi_source_roundtrips_via_mcp(app: Flask) -> None:
    # The multi-source `sources` array round-trips through the element endpoint.
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    code_el = {
        "kind": "code",
        "sources": [
            {"key": "weather_now", "options": {"location": "Melbourne"}, "name": "weather"},
            {"key": "clock_word", "options": {}, "name": "time"},
        ],
        "js": "document.body.textContent = Object.keys(ctx.data).join(',');",
        "x": 0,
        "y": 0,
        "w": 300,
        "h": 200,
    }
    r = client.post(f"/api/mcp/pages/{pid}/elements", json=code_el)
    assert r.status_code == 200, r.get_data(as_text=True)
    e = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()["els"][0]
    assert [s["name"] for s in e["sources"]] == ["weather", "time"]
    assert e["sources"][0]["key"] == "weather_now"


def test_code_element_build_resolves_named_sources(app: Flask) -> None:
    # The composer resolves each named source and hands a {name: data} map, so
    # the client injects it as ctx.data.<name>.
    from app.composer import _build_canvas_els
    from app.state.panel_store import CodeSource, Element

    _enable(app)
    with app.app_context():
        els = _build_canvas_els(
            [
                Element(
                    id="c1",
                    kind="code",
                    sources=[
                        CodeSource(key="weather_now", name="weather"),
                        CodeSource(key="clock_word", name="time"),
                    ],
                    html="<div></div>",
                    js="x",
                    w=300,
                    h=200,
                )
            ],
            800,
            480,
        )
    out = els[0]
    assert out["kind"] == "code" and out["js"] == "x"
    assert isinstance(out["data"], dict) and set(out["data"].keys()) == {"weather", "time"}
    assert out["data_source"] in ("live", "sample", "error")


def test_code_element_legacy_single_source_maps(app: Flask) -> None:
    # A bare `source` (pre-multi-source form) still resolves, keyed by widget id.
    from app.composer import _build_canvas_els
    from app.state.panel_store import Element

    _enable(app)
    with app.app_context():
        els = _build_canvas_els(
            [Element(id="c1", kind="code", source="weather_now", js="x", w=200, h=100)],
            800,
            480,
        )
    assert "weather_now" in els[0]["data"]


def test_append_code_streams_and_saves(app: Flask) -> None:
    # Streaming a code element in: each append grows the field, bumps the rev
    # (which is what pushes a live update to an open editor), and persists.
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    created = client.post(
        f"/api/mcp/pages/{pid}/elements", json={"kind": "code", "x": 0, "y": 0, "w": 100, "h": 100}
    ).get_json()
    eid, rev0 = created["element_id"], created["rev"]
    a = client.post(
        f"/api/mcp/pages/{pid}/elements/{eid}/append", json={"field": "js", "text": "var a=1;\n"}
    )
    assert a.status_code == 200
    ja = a.get_json()
    assert ja["length"] == len("var a=1;\n") and ja["rev"] != rev0
    b = client.post(
        f"/api/mcp/pages/{pid}/elements/{eid}/append", json={"field": "js", "text": "var b=2;\n"}
    ).get_json()
    assert b["length"] == len("var a=1;\nvar b=2;\n")
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    assert doc["els"][0]["js"] == "var a=1;\nvar b=2;\n"


def test_append_code_validates_inputs(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    eid = client.post(
        f"/api/mcp/pages/{pid}/elements", json={"kind": "code", "x": 0, "y": 0, "w": 10, "h": 10}
    ).get_json()["element_id"]
    base = f"/api/mcp/pages/{pid}/elements/{eid}/append"
    assert client.post(base, json={"field": "nope", "text": "x"}).status_code == 400
    assert client.post(base, json={"field": "js"}).status_code == 400  # missing text
    assert (
        client.post(
            f"/api/mcp/pages/{pid}/elements/missing/append", json={"field": "js", "text": "x"}
        ).status_code
        == 404
    )


def test_push_requires_device_ids(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    assert client.post(f"/api/mcp/pages/{pid}/push", json={}).status_code == 400


def test_push_ok(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: _FAKE_PNG)
    pm = MagicMock()
    pm.push_image.return_value = PushResult(status="sent", page_id="c", composition_digest="d")
    app.config["PUSH_MANAGER"] = pm
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(f"/api/mcp/pages/{pid}/push", json={"device_ids": ["dev1"]})
    assert resp.status_code == 200
    assert resp.get_json()["sent"] == ["dev1"]
    (payload,) = pm.push_image.call_args.args
    assert payload == _FAKE_PNG


def test_push_fans_out_to_multiple_devices(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    # One render, pushed to every device in the list.
    _enable(app)
    monkeypatch.setattr("app.renderer.render_to_png", lambda req, pool=None: _FAKE_PNG)
    pm = MagicMock()
    pm.push_image.return_value = PushResult(status="sent", page_id="c", composition_digest="d")
    app.config["PUSH_MANAGER"] = pm
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(f"/api/mcp/pages/{pid}/push", json={"device_ids": ["dev1", "dev2", "dev3"]})
    assert resp.status_code == 200
    assert resp.get_json()["sent"] == ["dev1", "dev2", "dev3"]
    assert pm.push_image.call_count == 3  # rendered once, pushed thrice


def test_bind_devices_persists_and_filters_unknown(app: Flask) -> None:
    from types import SimpleNamespace

    _enable(app)
    reg = MagicMock()
    reg.all.return_value = [
        SimpleNamespace(id="dev1", kind_of="pico_bin_client"),
        SimpleNamespace(id="dev2", kind_of="pico_bin_client"),
    ]
    app.config["DEVICE_REGISTRY"] = reg
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(
        f"/api/mcp/pages/{pid}/devices", json={"device_ids": ["dev1", "dev2", "ghost"]}
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["bound"] == ["dev1", "dev2"] and body["unknown"] == ["ghost"]
    # Persisted on the page so a later push / schedule / editor Send targets it.
    page = app.config["PAGE_STORE"].get(pid)
    assert page.device_ids == ["dev1", "dev2"]


def test_bind_devices_rejects_non_list(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    assert (
        client.post(f"/api/mcp/pages/{pid}/devices", json={"device_ids": "dev1"}).status_code == 400
    )


# -- partial updates (#3) -----------------------------------------------


def test_patch_element_updates_in_place(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    client.put(
        f"/api/mcp/pages/{pid}/canvas",
        json={
            "w": 800,
            "h": 480,
            "els": [{"id": "e1", "kind": "text", "text": "Hi", "x": 0, "y": 0, "w": 100, "h": 40}],
        },
    )
    ack = client.patch(f"/api/mcp/pages/{pid}/elements/e1", json={"text": "Bye", "x": 20})
    assert ack.status_code == 200 and ack.get_json()["elements"] == 1
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    assert doc["els"][0]["text"] == "Bye" and doc["els"][0]["x"] == 20
    assert doc["els"][0]["y"] == 0  # untouched field preserved
    # Unknown element → 404; invalid patch → 422.
    assert client.patch(f"/api/mcp/pages/{pid}/elements/nope", json={"x": 1}).status_code == 404
    assert client.patch(f"/api/mcp/pages/{pid}/elements/e1", json={"w": 0}).status_code == 422


def test_delete_element(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    client.put(
        f"/api/mcp/pages/{pid}/canvas",
        json={
            "w": 800,
            "h": 480,
            "els": [
                {"id": "a", "kind": "rect", "x": 0, "y": 0, "w": 10, "h": 10},
                {"id": "b", "kind": "rect", "x": 0, "y": 0, "w": 10, "h": 10},
            ],
        },
    )
    ack = client.delete(f"/api/mcp/pages/{pid}/elements/a")
    assert ack.status_code == 200 and ack.get_json()["elements"] == 1
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    assert [e["id"] for e in doc["els"]] == ["b"]
    assert client.delete(f"/api/mcp/pages/{pid}/elements/a").status_code == 404


def test_patch_canvas_meta_only(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    client.post(
        f"/api/mcp/pages/{pid}/elements",
        json={"kind": "rect", "x": 0, "y": 0, "w": 10, "h": 10},
    )
    ack = client.patch(f"/api/mcp/pages/{pid}/canvas", json={"theme": "dark", "w": 600})
    assert ack.status_code == 200
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    assert doc["theme"] == "dark" and doc["w"] == 600
    assert len(doc["els"]) == 1  # elements untouched


# -- drift guard (#8) ---------------------------------------------------


def test_base_rev_conflict(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    rev0 = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()["rev"]
    # Write with the correct base_rev succeeds and moves the rev on.
    ok = client.put(
        f"/api/mcp/pages/{pid}/canvas?base_rev={rev0}",
        json={
            "w": 800,
            "h": 480,
            "els": [{"id": "e1", "kind": "rect", "x": 0, "y": 0, "w": 9, "h": 9}],
        },
    )
    assert ok.status_code == 200 and ok.get_json()["updated_by"] == "mcp"
    # A second write with the now-stale rev is refused as a drift conflict.
    stale = client.put(
        f"/api/mcp/pages/{pid}/canvas?base_rev={rev0}",
        json={"w": 800, "h": 480, "els": []},
    )
    assert stale.status_code == 409
    body = stale.get_json()
    assert body["drifted"] is True and body["current_rev"]


# -- slim options + choices (#4/#5) -------------------------------------


def test_widget_options_format_hint_and_choice_strip(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    opts = client.get("/api/mcp/widgets/weather_now/options").get_json()["options"]
    loc = next(o for o in opts if o["name"] == "location")
    assert loc["type"] == "location_search" and "lat,lon" in loc["format"]
    # A long choice list is stripped by default; a short one is inlined.
    for o in opts:
        if "choices_count" in o:
            assert "choices" not in o and o["choices_endpoint"]


def test_widget_choices_endpoint(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    # Missing option → 400; unknown option → 404.
    assert client.get("/api/mcp/widgets/weather_now/choices").status_code == 400
    assert client.get("/api/mcp/widgets/weather_now/choices?option=nope").status_code == 404
    # A real option returns a paginated shape (units has concrete choices).
    r = client.get("/api/mcp/widgets/weather_now/choices?option=units&limit=1")
    assert r.status_code == 200
    body = r.get_json()
    assert body["option"] == "units" and "total" in body and isinstance(body["choices"], list)


# -- device capabilities (#6) -------------------------------------------


def test_gamut_info_palette_and_mono() -> None:
    from app import mcp_api

    e6 = mcp_api._gamut_info("waveshare_e6")
    assert e6["color_mode"].startswith("6-colour") and len(e6["colors"]) == 6
    assert e6["mono"] is False
    unknown = mcp_api._gamut_info("nonsense")
    assert unknown["colors"] == [] and unknown["mono"] is True


def test_gamut_info_resolves_chemistry_aliases() -> None:
    """Panels declare ``spectra_6``/``acep_7colour``; these must report their
    full palette, not fall through to the mono default (the e1002 bug)."""
    from app import mcp_api

    spectra = mcp_api._gamut_info("spectra_6")
    assert spectra["color_mode"].startswith("6-colour")
    assert len(spectra["colors"]) == 6
    assert spectra["mono"] is False
    # The declared alias is preserved in the reported gamut field.
    assert spectra["gamut"] == "spectra_6"

    acep = mcp_api._gamut_info("acep_7colour")
    assert acep["color_mode"].startswith("7-colour")
    assert len(acep["colors"]) == 7
    assert acep["mono"] is False


def test_gamut_info_grayscale_and_mono_flags() -> None:
    from app import mcp_api

    # gray_4 carries four ink levels but is still a grayscale design target.
    gray = mcp_api._gamut_info("gray_4")
    assert len(gray["colors"]) == 4
    assert gray["mono"] is True

    # gray_16 (E1003 / TRMNL X class) reports a 16-step ramp, still grayscale.
    gray16 = mcp_api._gamut_info("gray_16")
    assert gray16["color_mode"].startswith("16-level")
    assert len(gray16["colors"]) == 16
    assert gray16["mono"] is True

    mono = mcp_api._gamut_info("mono")
    assert mono["colors"] == [] and mono["mono"] is True

    # Full-colour transports are not mono despite carrying no fixed palette.
    rgb = mcp_api._gamut_info("rgb24")
    assert rgb["colors"] == [] and rgb["mono"] is False


# -- probe data_source + fields (#1/#5) ---------------------------------


def test_probe_reports_data_source_and_fields(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    # Force the live fetch to fail so the branch is deterministic offline.
    monkeypatch.setattr("app.composer._fetch_plugin_data", lambda *a, **k: {"error": "boom"})
    client = app.test_client()
    # No location configured → falls back to the demo sample, flagged as such.
    j = client.post("/api/mcp/widgets/weather_now/data", json={}).get_json()
    assert j["data_source"] == "sample"
    assert any(f["path"] == "temp" for f in j["fields"])  # bindable paths surfaced
    # A configured (but here failing) location surfaces the real error, no sample.
    j2 = client.post(
        "/api/mcp/widgets/weather_now/data",
        json={"options": {"location": {"name": "X", "latitude": 1.0, "longitude": 2.0}}},
    ).get_json()
    assert j2["data_source"] == "error" and j2["reason"]


# -- layout arrange (#7) ------------------------------------------------


def test_arrange_grid_row_column(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    box = {"x": 0, "y": 0, "w": 300, "h": 200}
    grid = client.post(
        "/api/mcp/layout", json={"box": box, "count": 4, "layout": "grid", "cols": 2}
    ).get_json()["boxes"]
    assert len(grid) == 4
    assert grid[0]["x"] == 0 and grid[1]["x"] == 150  # two columns
    assert grid[2]["y"] == 100  # second row
    row = client.post(
        "/api/mcp/layout", json={"box": box, "count": 3, "layout": "row", "gap": 10}
    ).get_json()["boxes"]
    assert len(row) == 3 and all(b["h"] == 200 for b in row)
    col = client.post(
        "/api/mcp/layout", json={"box": box, "count": 2, "layout": "column"}
    ).get_json()["boxes"]
    assert col[0]["w"] == 300 and col[1]["y"] == 100
    assert client.post("/api/mcp/layout", json={"box": box, "count": 0}).status_code == 400


# -- render report + measure (#2/#7a) -----------------------------------


def test_render_report_shape(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    fake = {
        "board": {"w": 800, "h": 480, "background": "rgb(1,2,3)", "theme": "light"},
        "elements": [
            {"id": "e1", "kind": "text", "data_source": "static", "overflow_x": True, "text": "hi"}
        ],
    }
    monkeypatch.setattr("app.renderer.inspect_composed", lambda req, pool=None: fake)
    client = app.test_client()
    pid = _create_page(client)
    body = client.get(f"/api/mcp/pages/{pid}/render_report").get_json()
    assert body["id"] == pid and body["rev"]
    assert body["board"]["w"] == 800
    assert body["elements"][0]["overflow_x"] is True


def test_render_report_view_touch_trims_to_touch_fields(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``?view=touch`` returns only the touch-wiring sections so a feedback
    loop on a big board doesn't pull the whole elements array (issue #49
    agent feedback: full reads blow the token cap)."""
    _enable(app)
    fake = {"board": {"w": 800}, "elements": [{"id": "e1"}], "tap_regions": []}
    monkeypatch.setattr("app.renderer.inspect_composed", lambda req, pool=None: fake)
    client = app.test_client()
    pid = _create_page(client)
    body = client.get(f"/api/mcp/pages/{pid}/render_report?view=touch").get_json()
    assert set(body) == {
        "id",
        "rev",
        "tap_regions",
        "tap_invalid",
        "tap_dangling",
        "overlay_slots",
        "touch_primitives",
    }
    assert "elements" not in body and "board" not in body


def test_render_report_fields_selector(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    fake = {"board": {"w": 800}, "elements": [{"id": "e1"}], "tap_regions": []}
    monkeypatch.setattr("app.renderer.inspect_composed", lambda req, pool=None: fake)
    client = app.test_client()
    pid = _create_page(client)
    body = client.get(f"/api/mcp/pages/{pid}/render_report?fields=tap_invalid,board").get_json()
    assert set(body) == {"id", "rev", "tap_invalid", "board"}
    # Unknown field names are ignored, not errored.
    body2 = client.get(f"/api/mcp/pages/{pid}/render_report?fields=bogus").get_json()
    assert set(body2) == {"id", "rev"}


def test_describe_actions(app: Flask) -> None:
    """The touch-action vocabulary is served authoritatively so an agent
    doesn't reverse-engineer it (issue #49 agent feedback)."""
    _enable(app)
    d = app.test_client().get("/api/mcp/actions/describe").get_json()
    specs = {a["spec"] for a in d["string_actions"]}
    assert "refresh" in specs and "page:<arg>" in specs and "webhook:<arg>" in specs
    assert set(d["element_fields"]) == {"on_tap", "on_swipe", "on_slide", "actions"}
    assert d["home_assistant"]["canonical"]["action"] == "ha"
    assert d["home_assistant"]["accepted_variations"]  # non-empty
    assert "config origin" in d["provenance"]


def test_bulk_append_adds_all_in_one_save(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    els = [{"kind": "box", "x": i, "y": 0, "w": 10, "h": 10} for i in range(25)]
    resp = client.post(f"/api/mcp/pages/{pid}/elements/bulk", json={"elements": els})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert data["appended"] == 25 and len(data["element_ids"]) == 25
    assert len(client.get(f"/api/mcp/pages/{pid}/canvas").get_json()["els"]) == 25


def test_bulk_append_is_all_or_nothing(app: Flask) -> None:
    """A bad element in the chunk aborts the whole append (named by index),
    so a partial board never half-lands."""
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(
        f"/api/mcp/pages/{pid}/elements/bulk",
        json={
            "elements": [
                {"kind": "box", "x": 0, "y": 0, "w": 10, "h": 10},
                {"kind": "box", "tap": "x"},
            ]
        },
    )
    assert resp.status_code == 422
    assert "els[1]" in resp.get_json()["error"]
    # Nothing appended.
    assert client.get(f"/api/mcp/pages/{pid}/canvas").get_json()["els"] == []


def test_bulk_append_rejects_bad_body(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    assert client.post(f"/api/mcp/pages/{pid}/elements/bulk", json={}).status_code == 400
    assert (
        client.post(f"/api/mcp/pages/{pid}/elements/bulk", json={"elements": []}).status_code == 400
    )


def test_measure_text(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(app)
    monkeypatch.setattr(
        "app.renderer.inspect_composed",
        lambda req, pool=None: [{"text": "4.89 kg", "width": 120, "height": 24, "fits": False}],
    )
    client = app.test_client()
    out = client.post("/api/mcp/measure-text", json={"text": "4.89 kg", "max_width": 80})
    assert out.status_code == 200
    items = out.get_json()["items"]
    assert items[0]["width"] == 120 and items[0]["fits"] is False
    assert client.post("/api/mcp/measure-text", json={}).status_code == 400


# -- unknown element keys 422 (touch actions that would silently vanish) --


def test_append_element_rejects_unknown_keys(app: Flask) -> None:
    """Pydantic ignores unknown keys, so an agent writing ``tap`` instead
    of ``on_tap`` used to get a 200 while the interaction evaporated
    (then nothing fired on the panel and the touch monitor showed no
    regions). The MCP write paths now 422 with the bad keys named."""
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(
        f"/api/mcp/pages/{pid}/elements",
        json={"kind": "box", "x": 0, "y": 0, "w": 100, "h": 50, "tap": "page:other"},
    )
    assert resp.status_code == 422
    body = resp.get_json()
    assert body["unknown_fields"] == ["tap"]
    assert "on_tap" in body["error"]


def test_append_element_accepts_touch_fields(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(
        f"/api/mcp/pages/{pid}/elements",
        json={
            "kind": "hotspot",
            "x": 0,
            "y": 0,
            "w": 100,
            "h": 50,
            "on_tap": {"action": "ha", "domain": "light", "service": "toggle"},
            "on_swipe": {"left": "rotate_next"},
        },
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    doc = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()
    el = doc["els"][0]
    assert el["on_tap"]["action"] == "ha"
    assert el["on_swipe"] == {"left": "rotate_next"}


def test_append_element_accepts_structured_swipe(app: Flask) -> None:
    """A swipe direction can carry a structured HA object (issue #49 agent
    feedback: on_swipe was typed dict[str, str], so an inline HA action
    422'd at write time and the interaction never stored)."""
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    resp = client.post(
        f"/api/mcp/pages/{pid}/elements",
        json={
            "kind": "hotspot",
            "x": 0,
            "y": 0,
            "w": 100,
            "h": 50,
            "on_swipe": {
                "left": {"action": "ha", "domain": "light", "service": "toggle"},
                "right": "rotate_next",
            },
        },
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    el = client.get(f"/api/mcp/pages/{pid}/canvas").get_json()["els"][0]
    assert el["on_swipe"]["left"]["service"] == "toggle"
    assert el["on_swipe"]["right"] == "rotate_next"


def test_patch_element_rejects_unknown_keys(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    made = client.post(
        f"/api/mcp/pages/{pid}/elements",
        json={"kind": "box", "x": 0, "y": 0, "w": 100, "h": 50},
    ).get_json()
    resp = client.patch(
        f"/api/mcp/pages/{pid}/elements/{made['element_id']}",
        json={"swipe": {"left": "rotate_next"}},
    )
    assert resp.status_code == 422
    assert resp.get_json()["unknown_fields"] == ["swipe"]


def test_set_canvas_rejects_unknown_element_keys_with_index(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    pid = _create_page(client)
    resp = client.put(
        f"/api/mcp/pages/{pid}/canvas",
        json={
            "w": 800,
            "h": 480,
            "els": [
                {"id": "a1", "kind": "box", "x": 0, "y": 0, "w": 10, "h": 10},
                {"id": "b2", "kind": "box", "x": 0, "y": 0, "w": 10, "h": 10, "onTap": "refresh"},
            ],
        },
    )
    assert resp.status_code == 422
    body = resp.get_json()
    assert body["unknown_fields"] == ["onTap"]
    assert "els[1]" in body["error"]


# -- rotations / schedules / decks -------------------------------------


def test_rotations_crud(app: Flask) -> None:
    _enable(app)
    c = app.test_client()
    body = {
        "id": "r1",
        "name": "R",
        "device_ids": [],
        "steps": [{"page_id": "home", "dwell_minutes": 5}],
    }
    assert c.post("/api/mcp/rotations", json=body).status_code == 200
    assert any(r["id"] == "r1" for r in c.get("/api/mcp/rotations").get_json()["rotations"])
    assert c.delete("/api/mcp/rotations/r1").status_code == 200
    assert c.delete("/api/mcp/rotations/r1").status_code == 404


def test_rotation_invalid_returns_422_with_details(app: Flask) -> None:
    _enable(app)
    resp = app.test_client().post("/api/mcp/rotations", json={"id": "bad"})
    assert resp.status_code == 422
    assert resp.get_json()["details"]


def test_schedules_crud(app: Flask) -> None:
    _enable(app)
    c = app.test_client()
    body = {"id": "s1", "name": "S", "page_id": "home", "type": "interval", "interval_minutes": 60}
    assert c.post("/api/mcp/schedules", json=body).status_code == 200
    assert any(s["id"] == "s1" for s in c.get("/api/mcp/schedules").get_json()["schedules"])
    assert c.delete("/api/mcp/schedules/s1").status_code == 200


def test_decks_crud(app: Flask) -> None:
    _enable(app)
    c = app.test_client()
    body = {
        "id": "d1",
        "name": "D",
        "device_ids": [],
        "pages": [
            {"page_id": "a", "links": [{"target_page_id": "b", "button": "right"}]},
            {"page_id": "b", "links": []},
        ],
    }
    assert c.post("/api/mcp/decks", json=body).status_code == 200
    assert any(d["id"] == "d1" for d in c.get("/api/mcp/decks").get_json()["decks"])
    assert c.delete("/api/mcp/decks/d1").status_code == 200


def test_deck_with_bad_link_returns_422(app: Flask) -> None:
    _enable(app)
    body = {
        "id": "d",
        "name": "D",
        "pages": [{"page_id": "a", "links": [{"target_page_id": "ghost", "button": "right"}]}],
    }
    assert app.test_client().post("/api/mcp/decks", json=body).status_code == 422


def test_decks_suggest_from_page_links(app: Flask) -> None:
    _enable(app)
    from app.state.page_store import Cell

    ps = app.config["PAGE_STORE"]
    ps.save(Page(id="ov", name="Ov", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:cal")]))
    ps.save(Page(id="cal", name="Cal", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:ov")]))
    out = app.test_client().get("/api/mcp/decks/suggest").get_json()["suggestions"]
    assert len(out) == 1
    assert {p["page_id"] for p in out[0]["pages"]} == {"ov", "cal"}


def test_create_deck_derives_graph_from_page_links(app: Flask) -> None:
    """An agent creating a deck with just a page set (no hand-built
    graph) gets the graph auto-derived from the pages' page:<id> tap /
    swipe links, same as the Decks page 'Sync from links'."""
    _enable(app)
    from app.state.page_store import Cell, Page

    ps = app.config["PAGE_STORE"]
    ps.save(Page(id="ov", name="Ov", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:cal")]))
    ps.save(Page(id="cal", name="Cal", cells=[Cell(id="c", x=0, y=0, w=12, h=6, on_tap="page:ov")]))
    resp = app.test_client().post(
        "/api/mcp/decks",
        json={
            "id": "auto",
            "name": "Auto",
            "device_ids": [],
            "pages": [{"page_id": "ov"}, {"page_id": "cal"}],
        },
    )
    assert resp.status_code == 200
    assert resp.get_json()["links_derived"] is True
    deck = app.config["DECK_STORE"].get("auto")
    ov = next(p for p in deck.pages if p.page_id == "ov")
    assert any(link.target_page_id == "cal" for link in ov.links)


def test_create_deck_keeps_explicit_graph_verbatim(app: Flask) -> None:
    _enable(app)
    resp = app.test_client().post(
        "/api/mcp/decks",
        json={
            "id": "explicit",
            "name": "Explicit",
            "device_ids": [],
            "pages": [
                {"page_id": "a", "links": [{"target_page_id": "b", "button": "right"}]},
                {"page_id": "b"},
            ],
        },
    )
    assert resp.status_code == 200
    deck = app.config["DECK_STORE"].get("explicit")
    assert deck.pages[0].links[0].target_page_id == "b"


# -- icon search + library catalog (agent discoverability) --------------


def test_catalog_advertises_libraries_and_icon_search(app: Flask) -> None:
    _enable(app)
    body = app.test_client().get("/api/mcp/catalog").get_json()
    libs = {lib["name"]: lib for lib in body["libraries"]}
    # The vendored toolkit is enumerated, including the previously-undocumented
    # Sankey chart plugin (surfaced in the Chart.js entry).
    assert {"Chart.js", "chroma.js", "SVG.js", "Phosphor icons"} <= set(libs)
    assert "Sankey" in libs["Chart.js"]["purpose"]
    # The icon set is discoverable: total count + weights + the search endpoint.
    assert body["icons"]["total"] > 1000
    assert set(body["icons"]["weights"]) == {
        "thin",
        "light",
        "regular",
        "bold",
        "fill",
        "duotone",
    }
    assert "/api/mcp/icons" in body["icons"]["search_endpoint"]


def test_icons_search_filters_by_query(app: Flask) -> None:
    _enable(app)
    client = app.test_client()
    # Unfiltered: capped list plus the true total.
    full = client.get("/api/mcp/icons").get_json()
    assert full["total"] > 1000
    assert len(full["icons"]) <= 100
    assert "regular" in full["weights"]
    # Filtered: every returned slug contains the query substring.
    res = client.get("/api/mcp/icons?q=cloud").get_json()
    assert res["matched"] >= 1
    assert res["matched"] <= res["total"]
    assert all("cloud" in slug for slug in res["icons"])
    assert "cloud" in res["icons"]  # the base 'cloud' slug exists


def test_icons_respects_limit(app: Flask) -> None:
    _enable(app)
    res = app.test_client().get("/api/mcp/icons?limit=5").get_json()
    assert len(res["icons"]) == 5
    # Out-of-range / garbage limits fall back rather than error.
    assert app.test_client().get("/api/mcp/icons?limit=99999").status_code == 200
    assert app.test_client().get("/api/mcp/icons?limit=abc").status_code == 200


def test_render_report_lists_touch_primitives_and_who_draws_them(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every primitive on the canvas is reported with the bound devices whose
    firmware draws it on-device. The report's own render paints all of them, so
    without this an agent can't tell a reserved rect from a broken one (#228)."""
    _enable(app)
    monkeypatch.setattr(
        "app.renderer.inspect_composed",
        lambda req, pool=None: {"board": {}, "elements": [], "interactive": None},
    )
    client = app.test_client()
    pid = _create_page(client)
    for body in (
        {"kind": "button", "x": 10, "y": 10, "w": 200, "h": 90, "label": "Movie"},
        {"kind": "slider", "x": 10, "y": 120, "w": 300, "h": 64, "axis": "x"},
        {"kind": "rect", "x": 10, "y": 200, "w": 50, "h": 50},
    ):
        assert client.post(f"/api/mcp/pages/{pid}/elements", json=body).status_code == 200

    report = client.get(f"/api/mcp/pages/{pid}/render_report").get_json()
    kinds = [p["kind"] for p in report["touch_primitives"]]
    assert kinds == ["button", "slider"]  # the rect is not a primitive
    assert report["touch_primitives"][0]["w"] == 200
    # Unbound page: nothing else will draw them, so the server paints them.
    assert all(p["device_drawn"] == [] for p in report["touch_primitives"])

    from app.device_service import create_instance

    assert create_instance(
        devices=app.config["DEVICE_REGISTRY"],
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="e1003",
        kind_id="esp32_client",
    ).ok
    store = app.config["PAGE_STORE"]
    page = store.get(pid)
    assert page is not None
    page.device_ids = ["e1003", "plain"]
    store.save(page)
    app.config["DEVICE_STATUS"]["e1003"] = {"proto": {"v": 2}}

    report = client.get(f"/api/mcp/pages/{pid}/render_report").get_json()
    # Only the protocol-v2 panel draws its own; "plain" gets a painted control.
    assert all(p["device_drawn"] == ["e1003"] for p in report["touch_primitives"])


# -- catalog description budget (#257) ---------------------------------


def test_catalog_carries_only_the_first_sentence_of_each_description(app: Flask) -> None:
    """The catalog was 48% description by weight, paid on every build.

    Every widget's full ``desc`` rode along in ``/catalog`` whether or not the
    agent placed it. This pins the summary down to one sentence.
    """
    _enable(app)
    resp = app.test_client().get("/api/mcp/catalog")
    assert resp.status_code == 200
    widgets = resp.get_json()["widgets"]
    assert widgets, "no widgets in the catalog"

    for w in widgets:
        desc = w["desc"]
        assert "\n" not in desc
        # One sentence: no full stop followed by more prose.
        assert not re.search(r"[.!?]\s+\S", desc), f"{w['key']} carries more than one sentence"


def test_catalog_summary_is_materially_smaller_than_the_full_text(app: Flask) -> None:
    """Guards the point of the change, not just its mechanism.

    A summariser that returned the whole string would satisfy every other
    assertion here; this fails if the saving quietly disappears.
    """
    _enable(app)
    catalog = app.test_client().get("/api/mcp/catalog").get_json()["widgets"]
    registry = app.config["PLUGIN_REGISTRY"]

    summarised = sum(len(w["desc"].encode()) for w in catalog)
    full = sum(
        len(str(registry.get(w["key"]).manifest.get("description") or "").encode()) for w in catalog
    )
    assert summarised < full // 2, (
        f"summarised {summarised} B vs full {full} B — the catalog is no longer paying off"
    )


def test_the_full_description_is_still_reachable_per_widget(app: Flask) -> None:
    """The text moved, it was not dropped — the round trip has to hold.

    Without this the change is indistinguishable from deleting information the
    agent needs to pick a widget.
    """
    _enable(app)
    client = app.test_client()
    catalog = client.get("/api/mcp/catalog").get_json()["widgets"]
    registry = app.config["PLUGIN_REGISTRY"]

    # The widget with the longest description: the one the truncation matters for.
    longest = max(
        catalog,
        key=lambda w: len(str(registry.get(w["key"]).manifest.get("description") or "")),
    )
    expected = str(registry.get(longest["key"]).manifest.get("description") or "")

    resp = client.get(f"/api/mcp/widgets/{longest['key']}/options")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["desc"] == expected
    assert len(body["desc"]) > len(longest["desc"])
    # And the summary really is a prefix of the full text, not a rewrite.
    assert expected.startswith(longest["desc"].rstrip("…"))


def test_a_widget_with_no_description_summarises_to_empty(app: Flask) -> None:
    _enable(app)
    from app.mcp_api import _desc_summary

    assert _desc_summary("") == ""
    assert _desc_summary("   ") == ""


def test_a_single_long_sentence_is_cut_at_a_word_boundary(app: Flask) -> None:
    from app.mcp_api import _DESC_SUMMARY_MAX, _desc_summary

    long_sentence = "word " * 100
    out = _desc_summary(long_sentence)
    assert len(out) <= _DESC_SUMMARY_MAX + 1  # +1 for the ellipsis
    assert out.endswith("…")
    assert "  " not in out
