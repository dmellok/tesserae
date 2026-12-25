"""TRMNL panel adoption: the buffer a client reports on its first poll
(png-width / png-height) becomes the device panel's native dims so the
trmnl renderers can turn the composition onto the real screen.

Root cause this locks down: a Kindle running KOReader's trmnl-display
plugin paints whatever frame it fetches across its full 758×1024
portrait screen. The device panel used to carry only the kind-default
800×480 landscape dims, so every frame was served at the wrong aspect
and the client stretched it into a squashed landscape-in-portrait;
selecting "Rotation: 90" did nothing because the renderer had no
signal about the real buffer to rotate onto.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from flask import Flask

from app import device_service, trmnl_api
from app.main import REPO_ROOT, create_app


@pytest.fixture
def app_with_trmnl(tmp_path: Path) -> Flask:
    """App built at a tmp data root with one manually-added TRMNL
    instance (the token-typed KOReader path), panel still at the kind
    default 800x480 landscape."""
    app = create_app(
        testing=True,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    devices = app.config["DEVICE_REGISTRY"]
    result = device_service.create_instance(
        devices=devices,
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="trmnl_kindle",
        kind_id="trmnl_client",
        name="Kindle",
        access_token="abcde",
        api_key_strength="typeable",
    )
    assert result.ok, result.error
    return app


def _instance(app: Flask, device_id: str):
    return app.config["DEVICE_REGISTRY"].devices[device_id]


def _panel_file(app: Flask, device_id: str) -> Path:
    return _instance(app, device_id).path


def _panel_block(app: Flask, device_id: str) -> dict:
    raw = json.loads(_panel_file(app, device_id).read_text(encoding="utf-8"))
    return dict(raw.get("panel") or {})


def test_first_report_adopts_native_dims_and_seeds_composition(
    app_with_trmnl: Flask,
) -> None:
    """A Paperwhite 2 reports 758x1024. First adoption stamps that as the
    native buffer, and because the kind-default canvas is still 800x480
    (landscape orientation), the composition is seeded to the swapped
    pair 1024x758: the "Rotation: 90" semantics of a landscape canvas
    turned onto a portrait screen."""
    app = app_with_trmnl
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        trmnl_api._adopt_reported_panel(device, 758, 1024)
    panel = _panel_block(app, "trmnl_kindle")
    assert panel["native_w"] == 758
    assert panel["native_h"] == 1024
    assert panel["w"] == 1024
    assert panel["h"] == 758
    assert panel["orientation"] == "landscape"
    # The registry entry must be the reloaded one, so device_panel() in
    # the push pipeline sees the native block.
    assert _instance(app, "trmnl_kindle").panel["native_w"] == 758


def test_repeat_report_is_a_noop(app_with_trmnl: Flask) -> None:
    """Steady-state polls report the same size every time; adoption must
    not rewrite the file (or the reload churn) once the values match."""
    app = app_with_trmnl
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        trmnl_api._adopt_reported_panel(device, 758, 1024)
    before = _panel_file(app, "trmnl_kindle").read_bytes()
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        trmnl_api._adopt_reported_panel(device, 758, 1024)
    assert _panel_file(app, "trmnl_kindle").read_bytes() == before


def test_landscape_og_buffer_keeps_wide_composition(app_with_trmnl: Flask) -> None:
    """A native TRMNL OG (800x480 landscape screen) reporting its own
    dims keeps the wide composition — the seed must not transpose a
    landscape-native buffer into a portrait canvas."""
    app = app_with_trmnl
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        trmnl_api._adopt_reported_panel(device, 800, 480)
    panel = _panel_block(app, "trmnl_kindle")
    assert panel["native_w"] == 800
    assert panel["native_h"] == 480
    assert panel["w"] == 800
    assert panel["h"] == 480


def test_later_size_change_is_ignored_once_adopted(
    app_with_trmnl: Flask,
) -> None:
    """Adoption is one-shot. A different size reported later (a second
    client on the same token, or the token moved to another reader)
    leaves both the native block and the composition alone; the panel
    settings are the place to change it."""
    app = app_with_trmnl
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        assert trmnl_api._adopt_reported_panel(device, 758, 1024) is True
    result = device_service.update_instance_panel(
        devices=app.config["DEVICE_REGISTRY"],
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="trmnl_kindle",
        w=600,
        h=800,
        orientation="portrait",
    )
    assert result.ok
    before = _panel_file(app, "trmnl_kindle").read_bytes()
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        assert trmnl_api._adopt_reported_panel(device, 1072, 1448) is False
    assert _panel_file(app, "trmnl_kindle").read_bytes() == before
    panel = _panel_block(app, "trmnl_kindle")
    assert panel["native_w"] == 758
    assert panel["native_h"] == 1024
    assert panel["w"] == 600
    assert panel["h"] == 800
    assert panel["orientation"] == "portrait"


def test_adoption_patches_the_live_device_without_a_registry_reload(
    app_with_trmnl: Flask,
) -> None:
    """The registry entry is the same object after adoption, patched in
    place: no pop + reload from a request thread while background
    threads iterate the registry."""
    app = app_with_trmnl
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        trmnl_api._adopt_reported_panel(device, 758, 1024)
    after = _instance(app, "trmnl_kindle")
    assert after is device
    assert after.panel["native_w"] == 758
    assert after.panel["w"] == 1024


def test_garbage_reported_dims_are_ignored(app_with_trmnl: Flask) -> None:
    """Zero / negative / oversized headers must never corrupt the stored
    panel."""
    app = app_with_trmnl
    with app.app_context():
        device = _instance(app, "trmnl_kindle")
        trmnl_api._adopt_reported_panel(device, 0, 1024)
        trmnl_api._adopt_reported_panel(device, 758, -1)
        trmnl_api._adopt_reported_panel(device, 5000, 5000)
    panel = _panel_block(app, "trmnl_kindle")
    assert "native_w" not in panel
    assert panel["w"] == 800
    assert panel["h"] == 480


# -- through the poll route ---------------------------------------------


def _poll(app: Flask, headers: dict[str, str]) -> int:
    resp = app.test_client().get("/api/display", headers={"Access-Token": "abcde", **headers})
    return resp.status_code


def test_display_poll_adopts_the_reported_buffer(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    assert _poll(app, {"png-width": "758", "png-height": "1024"}) == 200
    panel = _panel_block(app, "trmnl_kindle")
    assert (panel["native_w"], panel["native_h"]) == (758, 1024)
    assert (panel["w"], panel["h"]) == (1024, 758)


def test_display_poll_with_zero_headers_adopts_nothing(app_with_trmnl: Flask) -> None:
    """A zero size header used to be clamped to 1 before the panel saw
    it; it must reach the poll as 'no report', never as a 1x1 panel."""
    app = app_with_trmnl
    assert _poll(app, {"png-width": "0", "png-height": "0"}) == 200
    assert _poll(app, {"Width": "-5", "Height": "480"}) == 200
    assert _poll(app, {"png-width": "9000", "png-height": "9000"}) == 200
    panel = _panel_block(app, "trmnl_kindle")
    assert "native_w" not in panel
    assert (panel["w"], panel["h"]) == (800, 480)


def test_display_poll_without_size_headers_adopts_nothing(app_with_trmnl: Flask) -> None:
    """The stored composition dims are not a hardware fact; a client that
    doesn't say its size must not have them written back as native."""
    app = app_with_trmnl
    assert _poll(app, {}) == 200
    panel = _panel_block(app, "trmnl_kindle")
    assert "native_w" not in panel


def test_display_poll_from_a_second_client_does_not_rewrite(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    assert _poll(app, {"png-width": "758", "png-height": "1024"}) == 200
    before = _panel_file(app, "trmnl_kindle").read_bytes()
    assert _poll(app, {"Width": "800", "Height": "480"}) == 200
    assert _panel_file(app, "trmnl_kindle").read_bytes() == before


# -- callers from outside the local network (#622 follow-up) --------------
#
# The BYOS contract trusts a MAC on its own. That holds on a LAN; from a
# public address a MAC is a guessable identifier, so those callers must hold
# the device's access token and never get a device created for them.

_PUBLIC = {"REMOTE_ADDR": "203.0.113.10"}  # TEST-NET-3, a non-private address
_MAC = "AA:BB:CC:58:FF:84"


def _paired_on_lan(app: Flask) -> str:
    """Pair ``_MAC`` from the LAN (auto-provision); return its access token."""
    resp = app.test_client().get("/api/setup", headers={"Id": _MAC, "Model": "og"})
    assert resp.status_code == 200
    key = resp.get_json()["api_key"]
    assert key
    return str(key)


def _device_count(app: Flask) -> int:
    return len(list(app.config["DEVICE_REGISTRY"].all()))


def test_lan_pairing_and_mac_only_polling_are_unchanged(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    key = _paired_on_lan(app)
    c = app.test_client()
    # Asking again hands the same credentials back, and a MAC is enough to poll.
    assert c.get("/api/setup", headers={"Id": _MAC}).get_json()["api_key"] == key
    assert c.get("/api/display", headers={"Id": _MAC}).status_code == 200
    # A new MAC on the LAN still provisions itself on its first poll.
    before = _device_count(app)
    assert c.get("/api/display", headers={"Id": "AA:BB:CC:00:00:01"}).status_code == 200
    assert _device_count(app) == before + 1


def test_public_setup_does_not_hand_out_a_known_devices_token(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    key = _paired_on_lan(app)
    c = app.test_client()
    resp = c.get("/api/setup", headers={"Id": _MAC}, environ_base=_PUBLIC)
    assert resp.status_code == 403
    assert key not in resp.get_data(as_text=True)
    resp = c.get("/api/setup", headers={"Id": _MAC, "Access-Token": "nope"}, environ_base=_PUBLIC)
    assert resp.status_code == 403
    # A device that already holds its token may ask again from anywhere.
    resp = c.get("/api/setup", headers={"Id": _MAC, "Access-Token": key}, environ_base=_PUBLIC)
    assert resp.status_code == 200 and resp.get_json()["api_key"] == key


@pytest.mark.parametrize("path", ["/api/setup", "/api/display"])
def test_public_caller_with_a_new_mac_creates_no_device(app_with_trmnl: Flask, path: str) -> None:
    app = app_with_trmnl
    before = _device_count(app)
    resp = app.test_client().get(
        path, headers={"Id": "DE:AD:BE:EF:00:01", "Access-Token": "tok12345"}, environ_base=_PUBLIC
    )
    assert _device_count(app) == before
    # It waits in the Discovered strip for the operator instead.
    assert len(app.config["DISCOVERY_CACHE"]) == 1
    assert resp.status_code == (200 if path == "/api/setup" else 404)


def test_public_poll_needs_the_devices_own_token(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    key = _paired_on_lan(app)
    c = app.test_client()
    status_before = dict(app.config["DEVICE_STATUS"].get("trmnl_58ff84") or {})
    for headers in (
        {"Id": _MAC},
        {"Id": _MAC, "Access-Token": "nope"},
        # Another device's valid token does not vouch for this MAC.
        {"Id": _MAC, "Access-Token": "abcde"},
    ):
        resp = c.get(
            "/api/display", headers={**headers, "Battery-Voltage": "1.0"}, environ_base=_PUBLIC
        )
        assert resp.status_code == 403, headers
        assert "image_url" not in resp.get_json()
    # A refused caller left no mark on the device's reported status.
    assert dict(app.config["DEVICE_STATUS"].get("trmnl_58ff84") or {}) == status_before
    resp = c.get("/api/display", headers={"Id": _MAC, "Access-Token": key}, environ_base=_PUBLIC)
    assert resp.status_code == 200 and resp.get_json()["image_url"]


def test_public_callers_cannot_flood_the_discovered_strip(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    c = app.test_client()
    for i in range(trmnl_api._PUBLIC_DISCOVERY_CAP + 8):
        c.get("/api/setup", headers={"Id": f"DE:AD:BE:EF:{i:02X}:01"}, environ_base=_PUBLIC)
    assert len(app.config["DISCOVERY_CACHE"]) == trmnl_api._PUBLIC_DISCOVERY_CAP
    # The LAN is not capped by what strangers left there.
    c.get("/api/display", headers={"Access-Token": "kindle-typed-token"})
    assert len(app.config["DISCOVERY_CACHE"]) == trmnl_api._PUBLIC_DISCOVERY_CAP + 1


def test_public_poll_says_why_the_image_will_be_refused(
    app_with_trmnl: Flask, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    app = app_with_trmnl
    monkeypatch.setattr(
        app.config["PUSH_MANAGER"], "latest_render_for", lambda device_id: {"filename": "f.png"}
    )
    c = app.test_client()
    poll = {"headers": {"Access-Token": "abcde"}, "environ_base": _PUBLIC}
    with caplog.at_level("WARNING", logger="app.trmnl_api"):
        assert c.get("/api/display", **poll).status_code == 200
    assert "Allow REST clients on public networks" in caplog.text
    caplog.clear()
    app.config["SETTINGS_STORE"].patch_section("app", {"public_rest_clients_enabled": True})
    with caplog.at_level("WARNING", logger="app.trmnl_api"):
        assert c.get("/api/display", **poll).status_code == 200
        assert c.get("/api/display", headers={"Access-Token": "abcde"}).status_code == 200
    assert "Allow REST clients" not in caplog.text


class _StepRecorder:
    def __init__(self, delay_s: float = 0.0) -> None:
        self.calls: list[dict] = []
        self.delay_s = delay_s

    def step(self, **kwargs) -> None:
        self.calls.append(kwargs)
        time.sleep(self.delay_s)


def test_button_wake_steps_to_the_next_page(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    app.config["BUTTON_SERVICE"] = steps = _StepRecorder()
    assert _poll(app, {"Update-Source": "EXT0"}) == 200
    assert [(c["device_id"], c["forward"]) for c in steps.calls] == [("trmnl_kindle", True)]


def test_timer_wake_leaves_the_page_alone(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    app.config["BUTTON_SERVICE"] = steps = _StepRecorder()
    assert _poll(app, {"Update-Source": "timer"}) == 200
    assert _poll(app, {}) == 200
    assert steps.calls == []


def test_unknown_token_cannot_step(app_with_trmnl: Flask) -> None:
    app = app_with_trmnl
    app.config["BUTTON_SERVICE"] = steps = _StepRecorder()
    resp = app.test_client().get(
        "/api/display", headers={"Access-Token": "nope", "Update-Source": "EXT0"}
    )
    assert resp.status_code == 404
    assert steps.calls == []


def test_slow_step_answers_in_time_and_a_retry_joins_it(
    app_with_trmnl: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import trmnl_api

    monkeypatch.setattr(trmnl_api, "BUTTON_STEP_WAIT_S", 0.05)
    app = app_with_trmnl
    app.config["BUTTON_SERVICE"] = steps = _StepRecorder(delay_s=1.0)
    headers = {"Access-Token": "abcde", "Update-Source": "EXT0"}
    for _ in range(2):
        body = app.test_client().get("/api/display", headers=headers).get_json()
        assert body["refresh_rate"] == trmnl_api.BUTTON_RETRY_S
    assert len(steps.calls) == 1
