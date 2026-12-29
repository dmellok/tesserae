"""REST API endpoint tests: frame fetch, status post, register, log.

Covers the wire contract Phase 1 ships:
- Bearer-token auth, including the URL-id mismatch case
- Frame: ETag, 304 on If-None-Match, 204 when no frame rendered yet
- Status: parse + merge, response piggybacks config + next_poll_s
- Register: pairing code flow, idempotent on existing device id,
  refuses bad codes / unknown kinds
- Log: persists into the EventLog with the right shape
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from flask import Flask

from app.device_service import AWAKE_POLL_MIN_S
from app.main import REPO_ROOT, create_app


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
    return a


def _sign_in(client) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


def _register_via_api(client, *, code: str, device_id: str, kind: str = "pico_bin_client"):
    """Drive the register endpoint to set up an instance with a token
    we can then reuse in subsequent tests. Returns the response."""
    return client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": device_id,
                "kind": kind,
                "panel_w": 1600,
                "panel_h": 1200,
                "fw_version": "0.1.0",
            }
        ),
    )


def _issue_pairing(app) -> str:
    return app.config["PAIRING_STORE"].issue(note="test").code


# -- register ----------------------------------------------------------


def test_avalue_epd_42s_registers_with_native_gray16_png(app: Flask) -> None:
    """The Android client uses the generic REST flow but needs a grey PNG."""
    client = app.test_client()
    _sign_in(client)
    response = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": _issue_pairing(app)},
        json={"device_id": "sign", "kind": "avalue_epd_42s", "format": "png"},
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    device = app.config["DEVICE_REGISTRY"].get("sign")
    assert device.renderer_ids == ["trmnl_png_gray16__sign"]
    panel = device.panel
    assert panel is not None
    assert (panel["w"], panel["h"]) == (2880, 2160)
    assert (panel["native_w"], panel["native_h"]) == (2880, 2160)
    assert panel["orientation"] == "landscape"
    assert panel["gamut"] == "gray_16"


def test_register_with_dims_and_gamut_persists_panel_override(app: Flask) -> None:
    """v0.69.1 (issue #41): a generic CircuitPython register with
    ``panel_w`` + ``panel_h`` + ``gamut`` in the body overrides the
    kind's default panel block so the same generic kind can serve
    different-shape panels without a per-SKU manifest add."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "cp_lab",
                "kind": "circuitpython_generic",
                "panel_w": 400,
                "panel_h": 300,
                "gamut": "mono",
                "fw_version": "0.1.0",
            }
        ),
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    devices = app.config["DEVICE_REGISTRY"]
    instance = devices.get("cp_lab")
    assert instance is not None
    panel = instance.panel or {}
    assert panel.get("w") == 400
    assert panel.get("h") == 300
    assert panel.get("gamut") == "mono"


def test_register_aliases_semantic_gamut_to_canonical(app: Flask) -> None:
    """``spectra_6`` aliases to ``waveshare_e6`` so the .bin packer's
    lookup still finds a palette; ``acep_7colour`` aliases to
    ``inky_7colour`` the same way."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "cp_spectra",
                "kind": "circuitpython_generic",
                "panel_w": 800,
                "panel_h": 480,
                "gamut": "spectra_6",
                "fw_version": "0.1.0",
            }
        ),
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    devices = app.config["DEVICE_REGISTRY"]
    panel = (devices.get("cp_spectra").panel or {}) if devices.get("cp_spectra") else {}
    assert panel.get("gamut") == "waveshare_e6"


def test_register_rejects_bogus_gamut_and_falls_back_to_waveshare_e6(app: Flask) -> None:
    """Corrupt payloads (a gamut string that isn't in the allow-list)
    persist as ``waveshare_e6`` rather than stranding the device with a
    nonsense panel the .bin packer can't quantise against."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "cp_bogus",
                "kind": "circuitpython_generic",
                "panel_w": 800,
                "panel_h": 480,
                "gamut": "not-a-real-gamut",
                "fw_version": "0.1.0",
            }
        ),
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    devices = app.config["DEVICE_REGISTRY"]
    panel = (devices.get("cp_bogus").panel or {}) if devices.get("cp_bogus") else {}
    assert panel.get("gamut") == "waveshare_e6"


def test_register_accepts_rgb24_and_rgb16_as_declared(app: Flask) -> None:
    """Bernhard's suggestion from issue #41 (comment 4872979793):
    accept ``rgb24`` and ``rgb16`` for full-colour displays. Values
    persist verbatim (no alias to a .bin packer target since these
    aren't served by that path)."""
    client = app.test_client()
    _sign_in(client)
    for tag, gamut in (("rgb24", "rgb24"), ("rgb16", "rgb16")):
        code = _issue_pairing(app)
        resp = client.post(
            "/api/v1/device/register",
            headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
            data=json.dumps(
                {
                    "device_id": f"cp_{tag}",
                    "kind": "circuitpython_generic",
                    "panel_w": 320,
                    "panel_h": 240,
                    "gamut": gamut,
                    "fw_version": "0.1.0",
                }
            ),
        )
        assert resp.status_code == 201, resp.get_data(as_text=True)
    devices = app.config["DEVICE_REGISTRY"]
    assert (devices.get("cp_rgb24").panel or {}).get("gamut") == "rgb24"
    assert (devices.get("cp_rgb16").panel or {}).get("gamut") == "rgb16"


def test_register_with_valid_pairing_code_creates_device_and_returns_token(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)

    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["device_token"]
    assert isinstance(body["device_token"], str)
    assert body["reused_existing"] is False
    # Instance now lives in the registry.
    devices = app.config["DEVICE_REGISTRY"]
    instance = devices.get("bedroom_pico")
    assert instance is not None
    assert instance.kind_of == "pico_bin_client"
    assert instance.manifest.get("access_token") == body["device_token"]


def test_register_without_pairing_code_returns_400(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/api/v1/device/register",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"device_id": "x", "kind": "pico_bin_client"}),
    )
    assert resp.status_code == 400


def test_register_with_invalid_pairing_code_returns_403(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = _register_via_api(client, code="000000", device_id="bedroom_pico")
    assert resp.status_code == 403
    assert "invalid" in resp.get_json()["error"].lower()


def test_register_rejection_is_logged_server_side_without_the_code(
    app: Flask, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed pairing has to be debuggable from the server log, not
    only from the firmware's discarded HTTP body (issue #126). Rejections
    log at WARNING with the reason; the pairing code never appears."""
    client = app.test_client()
    _sign_in(client)
    with caplog.at_level(logging.WARNING, logger="app.rest_api"):
        resp = _register_via_api(client, code="135790", device_id="bedroom_pico")
    assert resp.status_code == 403
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("rejected" in r.getMessage() and "bedroom_pico" in r.getMessage() for r in warnings)
    # The pairing code must not be logged.
    assert all("135790" not in r.getMessage() for r in caplog.records)


def test_register_success_is_logged(app: Flask, caplog: pytest.LogCaptureFixture) -> None:
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    with caplog.at_level(logging.INFO, logger="app.rest_api"):
        resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    assert resp.status_code == 201
    assert any(
        "device=bedroom_pico" in r.getMessage() and "status=201" in r.getMessage()
        for r in caplog.records
    )


def test_register_with_unknown_kind_does_not_burn_pairing_code(app: Flask) -> None:
    """Validation order is load-bearing: pairing code is checked AFTER
    the kind. A typoed kind shouldn't lose the user their code."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="x", kind="nonexistent_kind")
    assert resp.status_code == 400
    # Code still consumable since unknown-kind validation happened first.
    resp2 = _register_via_api(client, code=code, device_id="bedroom_pico")
    assert resp2.status_code == 201


def test_register_is_idempotent_on_existing_device_id(app: Flask) -> None:
    """If the firmware retries register (maybe missed our response),
    second call returns the EXISTING token rather than creating a
    duplicate or failing."""
    client = app.test_client()
    _sign_in(client)
    first_code = _issue_pairing(app)
    second_code = _issue_pairing(app)

    resp1 = _register_via_api(client, code=first_code, device_id="bedroom_pico")
    token1 = resp1.get_json()["device_token"]

    resp2 = _register_via_api(client, code=second_code, device_id="bedroom_pico")
    assert resp2.status_code == 200
    body = resp2.get_json()
    assert body["reused_existing"] is True
    assert body["device_token"] == token1


def test_reregister_switches_wire_format_and_invalidates_render(app: Flask) -> None:
    """A device registered as png can switch to bmp by re-declaring the
    format on a later /register, no delete + re-create. The renderer flips
    and any stale render is invalidated so /frame won't keep serving the
    old-format frame."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]

    code = _issue_pairing(app)
    first = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": "cp_fmt", "kind": "circuitpython_generic", "panel_w": 400, "panel_h": 300}
        ),
    )
    assert first.status_code == 201
    assert devices.get("cp_fmt").renderer_ids == ["circuitpython_png__cp_fmt"]

    # Seed a stale render so we can prove it gets invalidated on switch.
    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["cp_fmt"] = {"digest": "abc", "ext": "png", "filename": "abc.png"}

    second_code = _issue_pairing(app)
    switched = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": second_code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": "cp_fmt", "kind": "circuitpython_generic", "format": "bmp"}),
    )
    assert switched.status_code == 200
    assert switched.get_json()["reused_existing"] is True
    assert devices.get("cp_fmt").renderer_ids == ["circuitpython_bmp__cp_fmt"]
    # Stale png render dropped; with no composition behind it there is
    # nothing to repaint from, so /frame waits for the next push.
    assert push_mgr.latest_render_for("cp_fmt") is None


def _register_cp(client, app, device_id: str, **extra: Any):
    code = _issue_pairing(app)
    body = {"device_id": device_id, "kind": "circuitpython_generic", **extra}
    return client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(body),
    )


def test_format_switch_repaints_the_last_composition_in_the_new_format(app: Flask) -> None:
    """A switched device used to sit on 204 until the next push, which never
    comes for a page with no schedule. The last composition is re-encoded
    for the new renderer instead."""
    import time

    client = app.test_client()
    _sign_in(client)
    assert _register_cp(client, app, "cp_rep", panel_w=400, panel_h=300).status_code == 201
    push_mgr = app.config["PUSH_MANAGER"]
    comp = "c0ffee" * 4
    push_mgr._renders_dir.mkdir(parents=True, exist_ok=True)
    (push_mgr._renders_dir / f"{comp}.png").write_bytes(_solid_png(400, 300, (0, 0, 0)))
    push_mgr._latest_renders["cp_rep"] = {
        "digest": "old",
        "ext": "png",
        "filename": "old.png",
        "composition_digest": comp,
    }
    assert _register_cp(client, app, "cp_rep", format="bmp").status_code == 200
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        latest = push_mgr.latest_render_for("cp_rep")
        if latest is not None:
            break
        time.sleep(0.05)
    assert latest is not None, "no repaint after the format switch"
    assert latest["ext"] == "bmp"


def test_format_switch_pushes_the_page_behind_the_frame(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    client = app.test_client()
    _sign_in(client)
    assert _register_cp(client, app, "cp_page", panel_w=400, panel_h=300).status_code == 201
    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["cp_page"] = {"digest": "old", "ext": "png", "page_id": "kitchen"}
    called = threading.Event()
    seen: dict[str, Any] = {}

    def fake_push(page_id: str, **kw: Any) -> None:
        seen.update(page_id=page_id, **kw)
        called.set()

    monkeypatch.setattr(push_mgr, "push", fake_push)
    assert _register_cp(client, app, "cp_page", format="bmp").status_code == 200
    assert called.wait(10)
    assert seen["page_id"] == "kitchen"
    assert seen["device_ids"] == {"cp_page"}
    assert seen["force_publish"] is True


def _register_koreader(client, app, device_id: str, *, gamut: str, w: int = 1264, h: int = 1680):
    code = _issue_pairing(app)
    return client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": device_id,
                "kind": "koreader_client",
                "panel_w": w,
                "panel_h": h,
                "gamut": gamut,
                "fw_version": "0.3.0",
                "client": "koreader",
            }
        ),
    )


def _solid_png(w: int, h: int, colour: tuple[int, int, int]) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, format="PNG")
    return buf.getvalue()


def test_register_kaleido3_pins_colour_png_and_frame_says_png(app: Flask) -> None:
    """A Kobo Libra Colour pairs as ``koreader_client`` with
    ``gamut: "kaleido3"``: the instance lands on ``kaleido_png`` rather
    than the kind's 4-bpp grey default, a real push renders a 24-bit RGB
    PNG at the reader's resolution with every channel on the 16-level
    ramp, and ``/frame`` describes it as ``format: "png"``."""
    import io

    from PIL import Image

    from app.quantizer import KALEIDO3_CHANNEL_LEVELS

    client = app.test_client()
    _sign_in(client)
    resp = _register_koreader(client, app, "kobo_libra", gamut="kaleido3", w=126, h=168)
    assert resp.status_code == 201, resp.get_data(as_text=True)
    token = resp.get_json()["device_token"]
    devices = app.config["DEVICE_REGISTRY"]
    instance = devices.get("kobo_libra")
    assert instance is not None
    assert instance.renderer_ids == ["kaleido_png__kobo_libra"]
    assert (instance.panel or {}).get("gamut") == "kaleido3"

    push_mgr = app.config["PUSH_MANAGER"]
    result = push_mgr.push_image(
        _solid_png(126, 168, (200, 40, 90)), source_label="file", device_id="kobo_libra"
    )
    assert result.status == "sent", result

    resp = client.get(
        "/api/v1/device/kobo_libra/frame", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["format"] == "png"
    assert body["renderer_id"] == "kaleido_png__kobo_libra"
    assert (body["panel_w"], body["panel_h"]) == (126, 168)
    # Signed artefact URL: the path names a .png, the query is the signature.
    assert body["url"].split("?", 1)[0].endswith(".png")

    frame = client.get(body["url"], headers={"Authorization": f"Bearer {token}"})
    assert frame.status_code == 200
    frame_bytes = frame.data
    frame.close()  # send_file's handle; left open it is a ResourceWarning
    img = Image.open(io.BytesIO(frame_bytes))
    assert img.mode == "RGB"
    assert img.size == (126, 168)
    levels = set(KALEIDO3_CHANNEL_LEVELS)
    pixels = set(img.getdata())
    assert all(set(px) <= levels for px in pixels)
    # (200, 40, 90) sits between ramp levels in every channel, so the dither
    # mixes neighbours: still colour, not a grey, and never a flat posterise.
    assert len(pixels) > 1
    assert all(not (r == g == b) for r, g, b in pixels)


def test_reregister_with_kaleido3_moves_grey_reader_to_colour_png(app: Flask) -> None:
    """A reader that first paired as gray_16 (an older plugin) and re-pairs
    declaring kaleido3 moves to the colour renderer and drops its stale
    grey render; re-pairing as gray_16 again (colour rendering turned off
    in KOReader) moves it back."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    first = _register_koreader(client, app, "kobo_clara", gamut="gray_16", w=1072, h=1448)
    assert first.status_code == 201
    assert devices.get("kobo_clara").renderer_ids == ["esp32_gray_bin__kobo_clara"]

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["kobo_clara"] = {"digest": "old", "ext": "bin", "filename": "old.bin"}

    second = _register_koreader(client, app, "kobo_clara", gamut="kaleido3", w=1072, h=1448)
    assert second.status_code == 200
    assert second.get_json()["reused_existing"] is True
    moved = devices.get("kobo_clara")
    assert moved.renderer_ids == ["kaleido_png__kobo_clara"]
    assert (moved.panel or {}).get("gamut") == "kaleido3"
    assert push_mgr.latest_render_for("kobo_clara") is None

    third = _register_koreader(client, app, "kobo_clara", gamut="gray_16", w=1072, h=1448)
    assert third.status_code == 200
    back = devices.get("kobo_clara")
    assert back.renderer_ids == ["esp32_gray_bin__kobo_clara"]
    assert (back.panel or {}).get("gamut") == "gray_16"


def test_reregister_restating_grey_gamut_leaves_panel_alone(app: Flask) -> None:
    """The idempotent re-register contract holds for gamuts without a
    dedicated renderer: a grey reader restating (or changing between)
    grey gamuts keeps the panel block and renderer it had."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    assert (
        _register_koreader(client, app, "pw3", gamut="gray_16", w=1072, h=1448).status_code == 201
    )
    assert _register_koreader(client, app, "pw3", gamut="gray_4", w=1072, h=1448).status_code == 200
    kept = devices.get("pw3")
    assert (kept.panel or {}).get("gamut") == "gray_16"
    assert kept.renderer_ids == ["esp32_gray_bin__pw3"]


def test_reregister_heals_generic_kind_to_declared_sku(app: Flask) -> None:
    """A device that first paired under the generic esp32_client kind
    later re-registers running a board build that declares its hardware
    SKU. The instance moves to the SKU kind (same wire protocol), keeps
    its token, and drops any stale render, so per-kind OTA rollouts see
    the device under the kind its firmware verifies descriptors
    against."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]

    code = _issue_pairing(app)
    first = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": "frame01", "kind": "esp32_client", "panel_w": 1200, "panel_h": 1600}
        ),
    )
    assert first.status_code == 201
    token = first.get_json()["device_token"]
    assert devices.get("frame01").kind_of == "esp32_client"

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["frame01"] = {"digest": "abc", "ext": "bin", "filename": "abc.bin"}

    second_code = _issue_pairing(app)
    healed = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": second_code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "frame01",
                "kind": "seeed_reterminal_e1004",
                "panel_w": 1200,
                "panel_h": 1600,
                "fw_version": "1.6.0",
            }
        ),
    )
    assert healed.status_code == 200
    body = healed.get_json()
    assert body["reused_existing"] is True
    assert body["device_token"] == token
    assert devices.get("frame01").kind_of == "seeed_reterminal_e1004"
    # Old-kind render dropped -> /frame will 204 until the next push.
    assert push_mgr.latest_render_for("frame01") is None


def test_reregister_ignores_cross_protocol_kind(app: Flask) -> None:
    """Kind healing only refines which board on the same wire protocol.
    A re-register declaring a kind on a different protocol keeps the
    stored kind rather than moving the device across contracts."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]

    code = _issue_pairing(app)
    first = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": "frame02", "kind": "esp32_client"}),
    )
    assert first.status_code == 201

    second_code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": second_code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": "frame02", "kind": "pico_bin_client"}),
    )
    assert resp.status_code == 200
    assert resp.get_json()["reused_existing"] is True
    assert devices.get("frame02").kind_of == "esp32_client"


def test_discover_mac_claim_heals_kind(app: Flask) -> None:
    """A re-flashed device whose NVS was wiped comes back through
    /discover with its MAC; the claim path heals a stale generic kind
    the same way /register does. This is the path the stale-kind case
    actually hits in the field (a healthy device never re-registers)."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]

    code = _issue_pairing(app)
    first = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "frame03",
                "kind": "esp32_client",
                "panel_w": 1200,
                "panel_h": 1600,
                "mac": "aa:bb:cc:dd:ee:03",
            }
        ),
    )
    assert first.status_code == 201

    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "frame03",
                "kind": "seeed_reterminal_e1004",
                "panel_w": 1200,
                "panel_h": 1600,
                "fw_version": "1.6.0",
                "mac": "aa:bb:cc:dd:ee:03",
            }
        ),
    )
    assert resp.status_code == 200
    assert resp.get_json()["registered"] is True
    assert devices.get("frame03").kind_of == "seeed_reterminal_e1004"


def _register_with_mac(app: Flask, client, device_id: str, mac: str) -> str:
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": device_id, "kind": "esp32_client", "mac": mac}),
    )
    assert resp.status_code == 201
    return resp.get_json()["device_token"]


def _announce(client, device_id: str, mac: str, token: str | None = None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(
        "/api/v1/device/discover",
        headers=headers,
        data=json.dumps({"device_id": device_id, "kind": "esp32_client", "mac": mac}),
    )


def test_discover_mac_claim_closes_once_the_device_uses_its_token(app: Flask) -> None:
    """#515: a MAC can be read off the network, so it collects the token
    only until the device has authenticated with it once."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    mac = "aa:bb:cc:dd:ee:51"
    token = _register_with_mac(app, client, "frame51", mac)

    # Not used yet: a lost response must not strand the device.
    assert _announce(client, "frame51", mac).get_json()["device_token"] == token
    assert _announce(client, "frame51", mac).get_json()["device_token"] == token

    # The device shows it holds the token.
    authed = client.get(
        "/api/v1/device/frame51/frame", headers={"Authorization": f"Bearer {token}"}
    )
    assert authed.status_code in (200, 204)
    assert devices.get("frame51").manifest.get("mac_claim_closed") is True
    on_disk = json.loads(devices.get("frame51").path.read_text(encoding="utf-8"))
    assert on_disk["mac_claim_closed"] is True

    # Now the MAC alone gets nothing, in the "keep polling" shape.
    refused = _announce(client, "frame51", mac)
    assert refused.status_code == 200
    body = refused.get_json()
    assert body["registered"] is False
    assert body["repair_required"] is True
    assert "device_token" not in body
    assert token not in refused.get_data(as_text=True)
    # A registered device is not listed as a new one to Register.
    assert all(d.id != "frame51" for d in app.config["DISCOVERY_CACHE"].all())

    # A wrong token is no better than none.
    assert "device_token" not in _announce(client, "frame51", mac, "nope").get_json()
    # The device itself, announcing with its token, is answered as before.
    assert _announce(client, "frame51", mac, token).get_json()["device_token"] == token


def test_closed_mac_claim_survives_a_reload_of_the_display(app: Flask) -> None:
    """The flag is on the instance file. A settings save reloads the display
    from that file, as a restart does: the MAC must stay refused after it."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    mac = "aa:bb:cc:dd:ee:52"
    token = _register_with_mac(app, client, "frame52", mac)
    client.get("/api/v1/device/frame52/frame", headers={"Authorization": f"Bearer {token}"})
    assert devices.get("frame52").manifest.get("mac_claim_closed") is True

    from app import device_service

    result = device_service.update_instance_locale(
        devices=devices,
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="frame52",
        locale="en-GB",
    )
    assert result.device is not None

    assert devices.get("frame52").manifest.get("mac_claim_closed") is True
    refused = _announce(client, "frame52", mac).get_json()
    assert refused["repair_required"] is True and "device_token" not in refused


def test_allow_repair_reopens_the_mac_claim_once(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    mac = "aa:bb:cc:dd:ee:52"
    token = _register_with_mac(app, client, "frame52", mac)
    auth = {"Authorization": f"Bearer {token}"}
    client.get("/api/v1/device/frame52/frame", headers=auth)
    assert "device_token" not in _announce(client, "frame52", mac).get_json()

    # The request shows on the device's page and on the devices list.
    page = client.get("/settings/devices/frame52").get_data(as_text=True)
    assert "asking to pair again" in page
    assert "/settings/devices/frame52/allow-repair" in page
    assert "asking to pair again" in client.get("/settings/devices").get_data(as_text=True)

    resp = client.post("/settings/devices/frame52/allow-repair")
    assert resp.status_code == 302
    assert "mac_claim_closed" not in devices.get("frame52").manifest
    assert "asking to pair again" not in client.get("/settings/devices/frame52").get_data(
        as_text=True
    )

    # The re-flashed device collects the same token, uses it, and the
    # claim is closed again.
    assert _announce(client, "frame52", mac).get_json()["device_token"] == token
    client.get("/api/v1/device/frame52/frame", headers=auth)
    assert "device_token" not in _announce(client, "frame52", mac).get_json()


def test_dismiss_repair_drops_the_request_and_leaves_the_device_alone(app: Flask) -> None:
    """#640: a request to pair again can be dismissed, as a new one can."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    mac = "aa:bb:cc:dd:ee:54"
    token = _register_with_mac(app, client, "frame54", mac)
    auth = {"Authorization": f"Bearer {token}"}
    client.get("/api/v1/device/frame54/frame", headers=auth)
    assert "device_token" not in _announce(client, "frame54", mac).get_json()
    on_disk_before = devices.get("frame54").path.read_text(encoding="utf-8")

    # Both places that show the request offer Dismiss before Allow re-pair.
    for url in ("/settings/devices/frame54", "/settings/devices"):
        html = client.get(url).get_data(as_text=True)
        assert "asking to pair again" in html
        dismiss_at = html.index("/settings/devices/frame54/dismiss-repair")
        assert dismiss_at < html.index("/settings/devices/frame54/allow-repair")

    resp = client.post("/settings/devices/frame54/dismiss-repair")
    assert resp.status_code == 302
    assert "/settings/devices/frame54" in resp.headers["Location"]
    for url in ("/settings/devices/frame54", "/settings/devices"):
        assert "asking to pair again" not in client.get(url).get_data(as_text=True)

    # The device is as it was: same token, claim still closed, file untouched.
    device = devices.get("frame54")
    assert device.manifest["access_token"] == token
    assert device.manifest.get("mac_claim_closed") is True
    assert device.path.read_text(encoding="utf-8") == on_disk_before
    assert client.get("/api/v1/device/frame54/frame", headers=auth).status_code in (200, 204)

    # Dismissing is not allowing, and not a block either: the MAC alone
    # still gets no token, and asking again brings the request back.
    refused = _announce(client, "frame54", mac).get_json()
    assert refused["repair_required"] is True and "device_token" not in refused
    assert "asking to pair again" in client.get("/settings/devices").get_data(as_text=True)

    # From the devices list it returns to the list.
    resp = client.post("/settings/devices/frame54/dismiss-repair", data={"back": "list"})
    assert resp.status_code == 302
    assert resp.headers["Location"].rstrip("/").endswith("/settings/devices")
    assert "asking to pair again" not in client.get("/settings/devices").get_data(as_text=True)

    # Allow re-pair still works after a dismiss.
    _announce(client, "frame54", mac)
    assert client.post("/settings/devices/frame54/allow-repair").status_code == 302
    assert _announce(client, "frame54", mac).get_json()["device_token"] == token


def test_dismiss_repair_with_nothing_pending_changes_nothing(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    mac = "aa:bb:cc:dd:ee:55"
    token = _register_with_mac(app, client, "frame55", mac)
    client.get("/api/v1/device/frame55/frame", headers={"Authorization": f"Bearer {token}"})

    assert client.post("/settings/devices/frame55/dismiss-repair").status_code == 302
    assert client.post("/settings/devices/nope/dismiss-repair").status_code == 302
    device = app.config["DEVICE_REGISTRY"].get("frame55")
    assert device.manifest["access_token"] == token
    assert device.manifest.get("mac_claim_closed") is True


def test_dismiss_repair_needs_the_admin_session(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    mac = "aa:bb:cc:dd:ee:56"
    token = _register_with_mac(app, client, "frame56", mac)
    client.get("/api/v1/device/frame56/frame", headers={"Authorization": f"Bearer {token}"})
    _announce(client, "frame56", mac)

    app.test_client().post("/settings/devices/frame56/dismiss-repair")
    from app import mac_claim

    assert mac_claim.pending_request(app, "frame56") is not None


def test_allow_repair_needs_the_admin_session(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    mac = "aa:bb:cc:dd:ee:53"
    token = _register_with_mac(app, client, "frame53", mac)
    client.get("/api/v1/device/frame53/frame", headers={"Authorization": f"Bearer {token}"})

    anon = app.test_client()
    anon.post("/settings/devices/frame53/allow-repair")
    assert app.config["DEVICE_REGISTRY"].get("frame53").manifest.get("mac_claim_closed") is True


def test_heal_between_catalog_siblings_keeps_device_identity(app: Flask) -> None:
    """A reflash switches the same physical unit between catalog
    sibling kinds (E1001 mono <-> E1001 gray, XIAO mono <-> XIAO BWR).
    The heal must move the EXISTING row, not create a duplicate: same
    device id, same token, one registry entry, and per-device state
    keyed by the id (history, pages, nav) stays attached."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]

    for device_id, mac, first_kind, second_kind in (
        (
            "hall_e1001",
            "aa:bb:cc:dd:ee:11",
            "seeed_reterminal_e1001",
            "seeed_reterminal_e1001_gray",
        ),
        ("desk_xiao", "aa:bb:cc:dd:ee:12", "xiao_epaper_75", "xiao_epaper_75_bwr"),
    ):
        code = _issue_pairing(app)
        first = client.post(
            "/api/v1/device/register",
            headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
            data=json.dumps({"device_id": device_id, "kind": first_kind, "mac": mac}),
        )
        assert first.status_code == 201
        token = first.get_json()["device_token"]

        # Reflash: wiped NVS, device re-discovers by MAC declaring the
        # sibling kind.
        resp = client.post(
            "/api/v1/device/discover",
            headers={"Content-Type": "application/json"},
            data=json.dumps(
                {"device_id": device_id, "kind": second_kind, "fw_version": "1.7.0", "mac": mac}
            ),
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["registered"] is True
        assert body["device_token"] == token  # identity kept, not re-minted

        healed = devices.get(device_id)
        assert healed is not None and healed.kind_of == second_kind
        assert healed.manifest.get("access_token") == token
        # One row, no duplicate instance under another id.
        instances = [d for d in devices.all() if d.kind_of is not None and d.id == device_id]
        assert len(instances) == 1

        # And back again (gray unit reflashed to mono firmware).
        back = client.post(
            "/api/v1/device/discover",
            headers={"Content-Type": "application/json"},
            data=json.dumps(
                {"device_id": device_id, "kind": first_kind, "fw_version": "1.7.1", "mac": mac}
            ),
        )
        assert back.status_code == 200
        assert devices.get(device_id).kind_of == first_kind


def test_heal_tracks_the_declared_e1001_grayscale_variant(app: Flask) -> None:
    """The E1001's two grayscale kinds are indistinguishable on the wire and
    exist only to separate OTA lineages, so the lineage has to follow the
    build actually flashed. Nothing the device sends identifies the glass;
    the firmware's own declaration is the sole authority, and the heal must
    honour it in both directions. Pinning that here because the alternative
    (freezing the kind) silently offers a reflashed panel the other variant's
    image, which leaves it unable to refresh until it is re-flashed by USB."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    device_id, mac = "study_e1001", "aa:bb:cc:dd:ee:13"

    code = _issue_pairing(app)
    first = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": device_id, "kind": "seeed_reterminal_e1001_gray", "mac": mac}
        ),
    )
    assert first.status_code == 201
    token = first.get_json()["device_token"]

    for declared in (
        "seeed_reterminal_e1001_gray_legacy",  # reflashed to the legacy build
        "seeed_reterminal_e1001_gray",  # and back to the default build
    ):
        resp = client.post(
            "/api/v1/device/discover",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"device_id": device_id, "kind": declared, "mac": mac}),
        )
        assert resp.status_code == 200
        healed = devices.get(device_id)
        assert healed is not None and healed.kind_of == declared
        # Same row, same credential: only the lineage moved.
        assert healed.manifest.get("access_token") == token


# -- auth --------------------------------------------------------------


def test_frame_endpoint_without_token_returns_401(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.get("/api/v1/device/bedroom_pico/frame")
    assert resp.status_code == 401


def test_frame_endpoint_with_invalid_token_returns_401(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.get(
        "/api/v1/device/bedroom_pico/frame",
        headers={"Authorization": "Bearer wrongtoken"},
    )
    assert resp.status_code == 401


def test_frame_endpoint_with_token_for_other_device_returns_403(app: Flask) -> None:
    """Bearer token is valid AND the URL id resolves to a real registered
    device, but the token belongs to a DIFFERENT device. That's the only
    genuine wrong-device auth failure; return 403 with a deliberately
    vague message so the response doesn't leak which device the token
    belongs to."""
    client = app.test_client()
    _sign_in(client)
    # Register two devices so both ids resolve. The token from the first
    # against the URL of the second is the case we're checking.
    code_a = _issue_pairing(app)
    resp_a = _register_via_api(client, code=code_a, device_id="bedroom_pico")
    token_a = resp_a.get_json()["device_token"]
    code_b = _issue_pairing(app)
    _register_via_api(client, code=code_b, device_id="kitchen_pico")

    resp = client.get(
        "/api/v1/device/kitchen_pico/frame",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp.status_code == 403
    body = resp.get_json()
    # Vague message on purpose: don't leak which device the token owns.
    assert "not valid for this device" in body["error"]


def test_frame_endpoint_with_nonexistent_device_id_returns_404(app: Flask) -> None:
    """A URL id that isn't a registered device returns 404, not 403.

    Splitting 404 (id doesn't exist) from 403 (id exists but wrong
    device) saves the firmware author five minutes of "is it me or
    the server" when their URL template forgets to substitute the id.
    Device ids are admin-chosen, not attacker-guessable, so the
    resource-existence signal isn't a meaningful leak."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    resp = client.get(
        "/api/v1/device/nonexistent_device/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["status"] == 404
    assert "no device" in body["error"].lower()


def test_register_writes_instance_file_into_device_data_root(app: Flask) -> None:
    """The manifest has to land in ``data/devices/`` where the loader
    scans, not the parent data root. Writing to the parent orphans it:
    it never loads on restart and blocks re-pair with a 400 (#127)."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    assert resp.status_code == 201

    device_data_root = Path(app.config["DEVICE_DATA_ROOT"])
    data_root = Path(app.config["DATA_ROOT"])
    assert (device_data_root / "bedroom_pico.json").is_file()
    # Not orphaned one level up in the parent data root.
    assert not (data_root / "bedroom_pico.json").exists()


def test_register_echoes_canonical_lowercased_device_id(app: Flask) -> None:
    """Register lowercases the id on write, so the success response has
    to echo the canonical id back (like /discover does) or a firmware
    that keeps its mixed-case id 404s on every frame fetch (#128)."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="Bedroom_Pico")
    assert resp.status_code == 201
    assert resp.get_json()["device_id"] == "bedroom_pico"


def test_frame_fetch_tolerates_mixed_case_device_id_in_url(app: Flask) -> None:
    """A device that paired with a mixed-case id (stored lowercased) and
    kept the mixed-case form in its URL template must still resolve, not
    404. Regression for #128: the id in the path is normalised the same
    way register normalises it on write."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="Bedroom_Pico")
    token = resp.get_json()["device_token"]

    # Mixed-case id in the URL, canonical instance stored as bedroom_pico.
    resp = client.get(
        "/api/v1/device/Bedroom_Pico/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    # No push yet, so 204 (or 304/200 if one lands) — anything but the
    # 404 the casing mismatch used to produce.
    assert resp.status_code != 404
    assert resp.status_code in (200, 204, 304)


def test_blueprint_404_returns_json_not_html(app: Flask) -> None:
    """A stray /api/v1/device/... URL that doesn't match any registered
    route must return the same {status, error} JSON envelope the
    authed 4xx paths use, not Flask's default HTML 404. Firmware
    clients don't render HTML; this is a real regression Bernhard hit
    while wiring his CircuitPython client (POST to /status missing
    the id landed on Flask's 404 page)."""
    client = app.test_client()
    resp = client.get("/api/v1/device/")  # no id, no route
    assert resp.status_code == 404
    assert resp.mimetype == "application/json", (
        f"expected JSON 404 body, got mimetype={resp.mimetype!r}"
    )
    body = resp.get_json()
    assert body["status"] == 404
    assert "error" in body


def test_blueprint_405_returns_json(app: Flask) -> None:
    """Same rationale as the 404 handler: a firmware POSTing to a
    GET-only route (or vice-versa) should get a JSON body it can
    decode, not an HTML page."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    # /frame is GET-only; POST returns 405.
    resp = client.post(
        "/api/v1/device/bedroom_pico/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 405
    assert resp.mimetype == "application/json"
    body = resp.get_json()
    assert body["status"] == 405


def test_status_endpoint_accepts_x_tesserae_token_header(app: Flask) -> None:
    """Some embedded HTTP libs make custom Authorization headers
    awkward; the X-Tesserae-Token fallback covers that case."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    resp = client.post(
        "/api/v1/device/bedroom_pico/status",
        headers={"X-Tesserae-Token": token, "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 72}),
    )
    assert resp.status_code == 200


def test_status_server_time_is_integer_epoch(app: Flask) -> None:
    """server_time must be an int, not a float (#143): a MicroPython /
    CircuitPython client parses a JSON float into a float32, which rounds the
    current epoch to the nearest ~2 minutes. register() carries it too."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    reg = _register_via_api(client, code=code, device_id="bedroom_pico")
    assert isinstance(reg.get_json()["server_time"], int)
    token = reg.get_json()["device_token"]

    resp = client.post(
        "/api/v1/device/bedroom_pico/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 72}),
    )
    assert resp.status_code == 200
    assert isinstance(resp.get_json()["server_time"], int)


# -- frame -------------------------------------------------------------


def test_frame_returns_204_when_nothing_rendered(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    resp = client.get(
        "/api/v1/device/bedroom_pico/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 204


def test_frame_returns_url_and_etag_when_rendered(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    # Fake a render. PushManager's latest_renders is the map the
    # endpoint reads from.
    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["bedroom_pico"] = {
        "digest": "abc123",
        "ext": "bin",
        "filename": "abc123.bin",
        "renderer_id": "pico_bin",
        "timestamp": time.time(),
        "composition_digest": "comp123",
        "preview_digest": "preview123",
    }

    resp = client.get(
        "/api/v1/device/bedroom_pico/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["render_id"] == "abc123"
    assert body["format"] == "bin"
    # The render URL carries a short-lived signature (issue #151) so a
    # device on a public host can fetch it; the path is unchanged.
    assert "/renders/abc123.bin" in body["url"]
    assert "sig=" in body["url"]
    assert resp.headers["ETag"] == '"abc123"'
    served = push_mgr.last_served_render_for("bedroom_pico")
    assert served["digest"] == "abc123"
    assert served["preview_digest"] == "preview123"
    # Stamped on handover so the Companion timeline has a start for its
    # progress interval (#232); a bare digest can't say when.
    assert served["served_at"] is not None


def test_frame_carries_button_wake_for_button_kind(app: Flask) -> None:
    """A button-capable kind (esp32) gets ``button_wake_s`` on /frame: the
    schema default, then the stored per-device value once set (#123)."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="hall_esp", kind="esp32_client")
    token = resp.get_json()["device_token"]

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["hall_esp"] = {
        "digest": "e0e0",
        "ext": "bin",
        "filename": "e0e0.bin",
        "renderer_id": "esp32_bin",
        "timestamp": time.time(),
        "composition_digest": "comp_e0",
    }

    def _frame() -> dict:
        r = client.get(
            "/api/v1/device/hall_esp/frame",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
        return r.get_json()

    # Schema default is 0 (deep-sleep immediately).
    assert _frame()["button_wake_s"] == 0

    # A stored per-device value overrides the default.
    store = app.config["SETTINGS_STORE"]
    section = store.get_section("devices") or {}
    section["hall_esp"] = {**section.get("hall_esp", {}), "button_wake_s": 5}
    store.update_section("devices", section)
    assert _frame()["button_wake_s"] == 5


def test_frame_omits_button_wake_for_non_button_kind(app: Flask) -> None:
    """A kind whose schema doesn't declare ``button_wake_s`` (pico) never
    carries the field, so the /frame envelope stays clean for it."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="desk_pico", kind="pico_bin_client")
    token = resp.get_json()["device_token"]

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["desk_pico"] = {
        "digest": "d1d1",
        "ext": "bin",
        "filename": "d1d1.bin",
        "renderer_id": "pico_bin",
        "timestamp": time.time(),
        "composition_digest": "comp_d1",
    }
    resp = client.get(
        "/api/v1/device/desk_pico/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert "button_wake_s" not in resp.get_json()


def _stage_ota(
    app: Flask, device_id: str, *, kind: str = "esp32_client", fw: str = "1.4.0", schema: int = 1
) -> dict:
    """Sign a descriptor with the test fixtures key and stage it for a device."""
    from app.ota import build_manifest, load_private_key, sign_manifest

    seed = bytes.fromhex(
        (REPO_ROOT / "tests" / "fixtures" / "ota" / "test_signing_key.hex").read_text().strip()
    )
    manifest = build_manifest(
        key_id="test-ed25519-1",
        device_kind=kind,
        fw_version=fw,
        image_url="https://cdn.example.test/app.bin",
        image=b"firmware-bytes",
    )
    descriptor = sign_manifest(manifest, load_private_key(seed))
    app.config["OTA_STAGING"].stage(
        device_id, descriptor, device_kind=kind, fw_version=fw, schema_version=schema
    )
    return descriptor


def _post_status(client, device_id: str, token: str, body: dict) -> Any:
    return client.post(
        f"/api/v1/device/{device_id}/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps(body),
    )


def _register_esp32(app: Flask, client, device_id: str) -> str:
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id=device_id, kind="esp32_client")
    return resp.get_json()["device_token"]


def test_status_delivers_staged_ota_when_device_is_capable(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    descriptor = _stage_ota(app, "hall_esp")

    resp = _post_status(client, "hall_esp", token, {"ota": {"schema": 1}, "battery_mv": 4000})
    assert resp.status_code == 200
    assert resp.get_json()["ota"] == descriptor


def test_status_omits_ota_when_device_does_not_advertise(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    _stage_ota(app, "hall_esp")

    resp = _post_status(client, "hall_esp", token, {"battery_mv": 4000})
    assert resp.status_code == 200
    assert "ota" not in resp.get_json()


def test_status_omits_ota_when_nothing_staged(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")

    resp = _post_status(client, "hall_esp", token, {"ota": {"schema": 1}})
    assert resp.status_code == 200
    assert "ota" not in resp.get_json()


def test_status_omits_ota_when_descriptor_schema_newer_than_device(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    _stage_ota(app, "hall_esp", schema=2)

    resp = _post_status(client, "hall_esp", token, {"ota": {"schema": 1}})
    assert resp.status_code == 200
    assert "ota" not in resp.get_json()


def test_status_omits_ota_when_staged_for_other_kind(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    # A descriptor mis-staged for a different kind must not reach this device.
    _stage_ota(app, "hall_esp", kind="pico_bin_client")

    resp = _post_status(client, "hall_esp", token, {"ota": {"schema": 1}})
    assert resp.status_code == 200
    assert "ota" not in resp.get_json()


def _release_descriptor(kind: str = "esp32_client", fw: str = "1.5.0") -> dict:
    from app.ota import build_manifest, load_private_key, sign_manifest

    seed = bytes.fromhex(
        (REPO_ROOT / "tests" / "fixtures" / "ota" / "test_signing_key.hex").read_text().strip()
    )
    manifest = build_manifest(
        key_id="test-ed25519-1",
        device_kind=kind,
        fw_version=fw,
        image_url="https://cdn.example.test/app.bin",
        image=b"firmware-bytes",
    )
    return sign_manifest(manifest, load_private_key(seed))


def test_status_offers_kind_release_to_canary_when_newer(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    desc = _release_descriptor(fw="1.5.0")
    app.config["OTA_RELEASE"].set_target(
        "esp32_client", desc, fw_version="1.5.0", canary_device_ids=["hall_esp"]
    )
    # Canary device, reports an older version, advertises OTA -> offered.
    resp = _post_status(client, "hall_esp", token, {"ota": {"schema": 1}, "fw_version": "1.4.0"})
    assert resp.status_code == 200
    assert resp.get_json()["ota"] == desc


def test_status_withholds_kind_release_from_non_canary_until_promoted(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    app.config["OTA_RELEASE"].set_target(
        "esp32_client",
        _release_descriptor(fw="1.5.0"),
        fw_version="1.5.0",
        canary_device_ids=["other"],
    )
    body = {"ota": {"schema": 1}, "fw_version": "1.4.0"}
    assert "ota" not in _post_status(client, "hall_esp", token, body).get_json()
    # After promote, the same device is offered it.
    app.config["OTA_RELEASE"].promote("esp32_client")
    assert "ota" in _post_status(client, "hall_esp", token, body).get_json()


def test_status_withholds_kind_release_when_not_newer(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    app.config["OTA_RELEASE"].set_target(
        "esp32_client",
        _release_descriptor(fw="1.5.0"),
        fw_version="1.5.0",
        canary_device_ids=["hall_esp"],
    )
    # Device already on 1.5.0 -> not offered.
    body = {"ota": {"schema": 1}, "fw_version": "1.5.0"}
    assert "ota" not in _post_status(client, "hall_esp", token, body).get_json()


def test_status_paused_release_offers_nothing(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    app.config["OTA_RELEASE"].set_target(
        "esp32_client",
        _release_descriptor(fw="1.5.0"),
        fw_version="1.5.0",
        canary_device_ids=["hall_esp"],
    )
    app.config["OTA_RELEASE"].pause("esp32_client")
    body = {"ota": {"schema": 1}, "fw_version": "1.4.0"}
    assert "ota" not in _post_status(client, "hall_esp", token, body).get_json()


def test_status_per_device_stage_wins_over_kind_release(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "hall_esp")
    staged = _stage_ota(app, "hall_esp", fw="1.6.0")
    app.config["OTA_RELEASE"].set_target(
        "esp32_client",
        _release_descriptor(fw="1.5.0"),
        fw_version="1.5.0",
        canary_device_ids=["hall_esp"],
    )
    # Explicit per-device stage takes precedence over the kind release.
    resp = _post_status(client, "hall_esp", token, {"ota": {"schema": 1}, "fw_version": "1.4.0"})
    assert resp.get_json()["ota"] == staged


def test_frame_response_carries_renderer_payload_fields(app: Flask) -> None:
    """REST /frame must return the renderer-specific fields its MQTT-
    subscribed cousins receive (rotate / scale / bg / saturation for
    pi_png, etc.), not just the REST-shape envelope. A real pi_png
    client logs ``payload missing 'rotate'`` and skips the paint
    otherwise."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="lounge_pi", kind="pi_png_client")
    token = resp.get_json()["device_token"]

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["lounge_pi"] = {
        "digest": "ab9dbd3be",
        "ext": "png",
        "filename": "ab9dbd3be.png",
        "renderer_id": "pi_png",
        "timestamp": time.time(),
        "composition_digest": "comp_ab9",
    }

    resp = client.get(
        "/api/v1/device/lounge_pi/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    # REST-shape envelope still present.
    assert body["render_id"] == "ab9dbd3be"
    assert body["format"] == "png"
    # Renderer-specific fields (the v3-frozen pi_png payload) merged in.
    assert "rotate" in body, body
    assert "scale" in body
    assert "bg" in body
    assert "saturation" in body


def test_frame_returns_304_when_if_none_match_matches(app: Flask) -> None:
    """The save-the-firmware-a-fetch-and-paint path. A deep-sleep
    client whose last-seen ETag matches the current frame can skip
    everything except the status post."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["bedroom_pico"] = {
        "digest": "abc123",
        "ext": "bin",
        "filename": "abc123.bin",
        "renderer_id": "pico_bin",
        "timestamp": time.time(),
        "composition_digest": "comp123",
        "preview_digest": "preview123",
    }

    resp = client.get(
        "/api/v1/device/bedroom_pico/frame",
        headers={
            "Authorization": f"Bearer {token}",
            "If-None-Match": '"abc123"',
        },
    )
    assert resp.status_code == 304
    assert resp.headers["ETag"] == '"abc123"'
    # Content-Location echoes the canonical frame URL on 304 too so a
    # client that boots without a cached URL (non-e-ink panels, factory
    # reset, etc.) can still re-fetch the image. RFC 7231 §3.1.4.2
    # explicitly permits Content-Location on 304.
    assert "/renders/abc123.bin" in resp.headers["Content-Location"]
    assert push_mgr.last_served_render_for("bedroom_pico")["digest"] == "abc123"
    assert push_mgr.last_served_render_for("bedroom_pico")["preview_digest"] == "preview123"
    assert push_mgr.has_pending_render("bedroom_pico") is False


def test_fetch_latest_action_bypasses_matching_etag_without_rendering(app: Flask) -> None:
    """``fetch_latest`` returns the existing artefact with 200 while
    leaving the render pipeline and latest-render content untouched."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    settings = app.config["SETTINGS_STORE"]
    devices = settings.get_section("devices") or {}
    devices["bedroom_pico"] = {
        **devices.get("bedroom_pico", {}),
        "button_map": {"custom": "fetch_latest"},
    }
    settings.update_section("devices", devices)

    push_mgr = app.config["PUSH_MANAGER"]
    latest = {
        "digest": "abc123",
        "ext": "bin",
        "filename": "abc123.bin",
        "renderer_id": "pico_bin",
        "timestamp": time.time(),
        "composition_digest": "comp123",
    }
    push_mgr._latest_renders["bedroom_pico"] = latest.copy()

    resp = client.get(
        "/api/v1/device/bedroom_pico/frame?button=custom&button_event_id=1",
        headers={
            "Authorization": f"Bearer {token}",
            "If-None-Match": '"abc123"',
        },
    )

    assert resp.status_code == 200
    assert resp.get_json()["render_id"] == "abc123"
    stored = push_mgr._latest_renders["bedroom_pico"]
    assert {key: stored[key] for key in latest} == latest
    assert stored["last_served_digest"] == "abc123"


def test_frame_accepts_legacy_event_alias_and_prefers_canonical_id(app: Flask) -> None:
    """Firmware through v1.5.0 sent ``event`` on /frame. Accept it as
    an alias, but let an explicitly supplied ``button_event_id`` win."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    settings = app.config["SETTINGS_STORE"]
    devices = settings.get_section("devices") or {}
    devices["bedroom_pico"] = {
        **devices.get("bedroom_pico", {}),
        "button_map": {"custom": "fetch_latest"},
    }
    settings.update_section("devices", devices)
    app.config["PUSH_MANAGER"]._latest_renders["bedroom_pico"] = {
        "digest": "abc123",
        "ext": "bin",
        "filename": "abc123.bin",
        "renderer_id": "pico_bin",
        "timestamp": time.time(),
        "composition_digest": "comp123",
    }
    headers = {"Authorization": f"Bearer {token}"}

    first = client.get(
        "/api/v1/device/bedroom_pico/frame?button=custom&button_event_id=7&event=6",
        headers=headers,
    )
    retry = client.get(
        "/api/v1/device/bedroom_pico/frame?button=custom&event=7",
        headers=headers,
    )

    assert first.status_code == 200
    assert retry.status_code == 200
    rows = [
        row
        for row in app.config["EVENT_LOG"].list(type="push")
        if row.source == "button" and row.target == "bedroom_pico"
    ]
    assert [row.status for row in rows[:2]] == ["deduped", "fetched"]
    assert [row.extra["button_event_id"] for row in rows[:2]] == [7, 7]


def test_resend_forces_one_200_then_reverts_to_304(app: Flask) -> None:
    """Resend from History (#119): a frame flagged ``force_refetch`` serves
    one 200 to a REST client even when its ETag matches (so an explicit
    resend re-paints identical content, matching MQTT's force_publish),
    then clears the flag so the next unchanged poll is 304 again."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["bedroom_pico"] = {
        "digest": "abc123",
        "ext": "bin",
        "filename": "abc123.bin",
        "renderer_id": "pico_bin",
        "timestamp": time.time(),
        "composition_digest": "comp123",
        "force_refetch": True,
    }

    headers = {"Authorization": f"Bearer {token}", "If-None-Match": '"abc123"'}
    # First poll: matching ETag would normally 304, but the resend flag
    # forces a 200 so the panel re-paints.
    first = client.get("/api/v1/device/bedroom_pico/frame", headers=headers)
    assert first.status_code == 200
    assert first.headers["ETag"] == '"abc123"'
    # Flag consumed: the next unchanged poll is back to 304.
    second = client.get("/api/v1/device/bedroom_pico/frame", headers=headers)
    assert second.status_code == 304


def test_frame_returns_content_location_on_200(app: Flask) -> None:
    """The Content-Location header ships on 200 too so caching clients
    that don't parse the JSON body still have the canonical URL."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._latest_renders["bedroom_pico"] = {
        "digest": "def456",
        "ext": "png",
        "filename": "def456.png",
        "renderer_id": "circuitpython_png",
        "timestamp": time.time(),
        "composition_digest": "comp456",
    }

    resp = client.get(
        "/api/v1/device/bedroom_pico/frame",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert "/renders/def456.png" in resp.headers["Content-Location"]
    # And matches the body's ``url`` field.
    assert resp.get_json()["url"] == resp.headers["Content-Location"]


def _frame_url_with_public_url(app: Flask, host: str | None) -> str:
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]
    app.config["SETTINGS_STORE"].patch_section(
        "app", {"public_url": "https://tesserae.example.org"}
    )
    app.config["PUSH_MANAGER"]._latest_renders["bedroom_pico"] = {
        "digest": "def456",
        "ext": "png",
        "filename": "def456.png",
        "renderer_id": "circuitpython_png",
        "timestamp": time.time(),
        "composition_digest": "comp456",
    }
    resp = client.get(
        "/api/v1/device/bedroom_pico/frame",
        headers={"Authorization": f"Bearer {token}"},
        base_url=f"http://{host}" if host else None,
    )
    assert resp.status_code == 200
    assert resp.get_json()["url"] == resp.headers["Content-Location"]
    return str(resp.get_json()["url"])


def test_frame_url_is_the_polled_address_when_public_url_names_a_proxy(app: Flask) -> None:
    """A display that polls the server's own address is sent back to that
    address for its picture, not to the Public URL: the proxy there may
    answer with a sign-in page."""
    url = _frame_url_with_public_url(app, "192.168.1.50:8765")
    assert url.startswith("http://192.168.1.50:8765/renders/def456.png")


def test_frame_url_keeps_public_url_for_a_device_that_polls_it(app: Flask) -> None:
    """A device that came in on the Public URL's host keeps the Public URL,
    scheme and port included, as before."""
    url = _frame_url_with_public_url(app, "tesserae.example.org")
    assert url.startswith("https://tesserae.example.org/renders/def456.png")


# -- status ------------------------------------------------------------


def test_status_response_includes_config_and_next_poll(app: Flask) -> None:
    """One round-trip per wake: status post returns the latest config
    + when to poll again. Firmware doesn't need a separate poll."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    resp = client.post(
        "/api/v1/device/bedroom_pico/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_mv": 3850, "battery_pct": 72, "rssi": -64}),
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "config" in body
    assert "next_poll_s" in body
    # Default for pico_bin_client is 60s per device.json schema (every
    # device kind now defaults to a tight cadence so newly-paired
    # devices stay responsive until the user picks a longer one).
    assert body["next_poll_s"] == 60
    # The merged status is now in the cache, in the same shape the MQTT
    # path uses ({"received_at": ts, "parsed": {...}}) so the Devices
    # UI's _status_view reads it correctly.
    cache = app.config["DEVICE_STATUS"]
    record = cache["bedroom_pico"]
    assert record["parsed"]["battery_pct"] == 72
    assert record["received_at"] > 0


def test_status_response_carries_local_time_fields(app: Flask) -> None:
    """The ``/status`` response carries resolved local-time fields so
    memory-constrained clients (CircuitPython, MicroPython) don't have
    to ship the IANA tz database. ``tz`` in the heartbeat body picks
    the resolution zone; absent / invalid → server's setting / system.

    Four fields are always present in the response: ``local_time`` (ISO
    8601 with offset), ``tz`` (echo of what was actually used),
    ``tz_offset_seconds`` (so RTC-equipped clients can derive without
    round-trips), and ``dst_active`` (informational)."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="tz_pico")
    token = resp.get_json()["device_token"]

    # Heartbeat-sent IANA tz wins. The expected offset is Berlin's right
    # now: +02:00 with DST in summer, +01:00 without in winter.
    berlin = datetime.now(ZoneInfo("Europe/Berlin"))
    offset = int(berlin.utcoffset().total_seconds())
    resp = client.post(
        "/api/v1/device/tz_pico/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 50, "tz": "Europe/Berlin"}),
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["tz"] == "Europe/Berlin"
    assert body["tz_offset_seconds"] == offset
    assert body["dst_active"] is bool(berlin.dst())
    # ISO 8601 with offset suffix.
    assert berlin.isoformat()[-6:] in body["local_time"]


def test_status_response_falls_back_when_tz_is_invalid(app: Flask) -> None:
    """A garbled IANA name in the heartbeat doesn't break the response
    or surface as an error; it silently falls through to the server's
    settings / system tz, and the response echoes what was used."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="badtz_pico")
    token = resp.get_json()["device_token"]

    resp = client.post(
        "/api/v1/device/badtz_pico/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 50, "tz": "Not/A_Real_Zone"}),
    )
    assert resp.status_code == 200
    body = resp.get_json()
    # tz field always present + always a real IANA name (or UTC).
    assert isinstance(body["tz"], str) and body["tz"]
    assert isinstance(body["tz_offset_seconds"], int)
    assert isinstance(body["dst_active"], bool)
    # local_time is a parseable ISO 8601 string.
    from datetime import datetime

    datetime.fromisoformat(body["local_time"])  # raises if malformed


def test_status_response_local_time_fields_optional_request(app: Flask) -> None:
    """A heartbeat that doesn't send ``tz`` still gets the four
    local-time fields back; server falls back to its own setting /
    system tz. Existing clients that pre-date the addition pay nothing."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="notz_pico")
    token = resp.get_json()["device_token"]

    resp = client.post(
        "/api/v1/device/notz_pico/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 50}),
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "local_time" in body
    assert "tz" in body and isinstance(body["tz"], str) and body["tz"]
    assert "tz_offset_seconds" in body
    assert "dst_active" in body


def test_rest_status_updates_received_at_so_last_seen_is_fresh(app: Flask) -> None:
    """v0.53 regression: a REST device heartbeat must write
    ``received_at`` to the status cache so the Devices admin page's
    "last seen" / freshness dot updates instead of reading 0 (epoch).

    Pre-v0.53.1 the REST handler wrote a flat dict with ``last_seen``;
    the UI reads ``received_at``, so REST devices appeared stuck at
    "20624 days ago" in the admin UI. This test pins the field
    contract so a future refactor can't reintroduce the drift."""
    import time as _t

    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="freshness_pico")
    token = resp.get_json()["device_token"]

    before = _t.time()
    resp = client.post(
        "/api/v1/device/freshness_pico/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 50, "rssi": -55}),
    )
    after = _t.time()
    assert resp.status_code == 200

    cache = app.config["DEVICE_STATUS"]["freshness_pico"]
    # The Devices UI's _status_view reads cache.get("received_at", 0)
    # then computes ``age = now - received_at``. If this returns 0 the
    # UI shows "20624 days ago".
    assert "received_at" in cache, "received_at must be set on REST heartbeats"
    assert before <= cache["received_at"] <= after + 1
    # Parsed dict lives nested under "parsed", same as the MQTT path,
    # so _status_view's cache.get("parsed", {}) finds the diagnostic
    # fields instead of returning empty.
    assert cache["parsed"]["battery_pct"] == 50
    assert cache["parsed"]["rssi"] == -55


def test_rest_status_records_battery_history(app: Flask) -> None:
    """The device_battery widget plots heartbeats from the
    BATTERY_HISTORY store. Pre-v0.53.1 the REST handler skipped this
    side effect, so REST devices never showed up on the battery
    page. After the fix, a heartbeat with battery_pct lands a sample."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="batt_pico")
    token = resp.get_json()["device_token"]

    history = app.config.get("BATTERY_HISTORY")
    assert history is not None
    # Drive a status post with a battery reading.
    resp = client.post(
        "/api/v1/device/batt_pico/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 80, "battery_mv": 3900, "rssi": -50}),
    )
    assert resp.status_code == 200
    samples = list(history.recent("batt_pico", limit=10))
    assert samples, "REST heartbeat must record into battery history"
    assert samples[0].pct == 80


# -- log ---------------------------------------------------------------


def test_discover_endpoint_adds_to_discovery_cache(app: Flask) -> None:
    """REST discovery announce: a firmware without a pairing code POSTs
    to /discover, the entry shows up in the DiscoveryCache, and the
    Settings -> Devices page picks it up alongside MQTT-discovered
    devices."""
    client = app.test_client()
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "fresh_pico",
                "kind": "pico_bin_client",
                "panel_w": 1600,
                "panel_h": 1200,
                "fw_version": "0.0.1",
                "mac": "aabbccddeeff",
            }
        ),
    )
    assert resp.status_code == 200
    cache = app.config["DISCOVERY_CACHE"]
    discovered = {d.id: d for d in cache.all()}
    assert "fresh_pico" in discovered
    assert discovered["fresh_pico"].parsed.get("kind") == "pico_bin_client"


def test_discover_under_an_unknown_kind_recovers_once_the_catalog_entry_lands(
    app: Flask,
) -> None:
    """A panel whose firmware declares a kind the server has never heard
    of (a SKU that shipped in firmware before its catalog entry did) is
    still cached by /discover, because /discover deliberately doesn't
    validate the kind. What fails is the admin's Register click, which
    goes through create_instance and can't resolve the kind.

    The recovery must not need a factory reset or a re-flash: once the
    catalog entry exists, the SAME cached announce registers cleanly.
    That's the path out for the XIAO 7.5" C3 panel, whose firmware
    support (device-firmware v1.16.0) landed before this entry did.
    """
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    kind_id = "xiao_epaper_panel_75_c3"
    announce = {
        "device_id": "xiao_epaper_panel_75_a1b2c3",
        "kind": kind_id,
        "panel_w": 800,
        "panel_h": 480,
        "fw_version": "1.16.0",
        "mac": "aa:bb:cc:11:22:33",
    }

    # Rewind to the broken state: the firmware exists, the entry doesn't.
    entry = devices.devices.pop(kind_id)

    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(announce),
    )
    assert resp.status_code == 200
    assert resp.get_json()["registered"] is False
    cached = app.config["DISCOVERY_CACHE"].get(announce["device_id"])
    assert cached is not None and cached.parsed.get("kind") == kind_id

    # Admin clicks Register: this is where it dead-ends today.
    blocked = client.post(
        f"/settings/devices/discovery/{announce['device_id']}/register",
        data={},
        follow_redirects=True,
    )
    assert blocked.status_code == 200
    assert devices.get(announce["device_id"]) is None
    # The announce stays cached, so nothing is lost while the entry is missing.
    assert app.config["DISCOVERY_CACHE"].get(announce["device_id"]) is not None

    # Entry ships. No re-flash, no factory reset, no second announce:
    # the cached row registers on the admin's next Register click.
    devices.devices[kind_id] = entry
    ok = client.post(
        f"/settings/devices/discovery/{announce['device_id']}/register",
        data={},
        follow_redirects=True,
    )
    assert ok.status_code == 200
    created = devices.get(announce["device_id"])
    assert created is not None
    assert created.kind_of == kind_id
    assert created.manifest.get("transport") == "rest"
    assert created.panel is not None
    assert (created.panel["w"], created.panel["h"]) == (800, 480)


def test_c3_panel_registered_against_the_s3_kit_heals_on_rediscover(app: Flask) -> None:
    """The other way a tester gets unstuck while the entry is missing:
    pick the visually-closest kind from the picker (the S3 DIY kit, same
    glass, same frame) and carry on. That leaves the panel on the wrong
    OTA lineage, so once the C3 entry lands the device has to move.

    It does, via the same-protocol kind heal, keeping its id and token.
    The heal fires on /discover and /register, NOT on the /status
    heartbeat, so a device already holding a token only moves when it
    re-announces (a reflash, a wiped NVS, or a firmware that
    re-discovers on boot)."""
    client = app.test_client()
    _sign_in(client)
    devices = app.config["DEVICE_REGISTRY"]
    device_id = "study_xiao_c3"
    mac = "aa:bb:cc:44:55:66"

    code = _issue_pairing(app)
    first = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": device_id, "kind": "xiao_epaper_75", "mac": mac}),
    )
    assert first.status_code == 201
    token = first.get_json()["device_token"]

    # A heartbeat is not a heal: /status leaves the kind alone even when
    # the body declares one.
    beat = client.post(
        f"/api/v1/device/{device_id}/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"kind": "xiao_epaper_panel_75_c3", "rssi": -60}),
    )
    assert beat.status_code == 200
    assert devices.get(device_id).kind_of == "xiao_epaper_75"

    # The device has used its token, so a tokenless re-announce (the
    # reflash) waits for the owner to allow the re-pair (#515).
    assert client.post(f"/settings/devices/{device_id}/allow-repair").status_code == 302

    # Re-announcing does heal it, and the identity survives.
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": device_id,
                "kind": "xiao_epaper_panel_75_c3",
                "fw_version": "1.16.0",
                "mac": mac,
            }
        ),
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["registered"] is True
    assert body["device_token"] == token

    healed = devices.get(device_id)
    assert healed is not None and healed.kind_of == "xiao_epaper_panel_75_c3"
    assert healed.manifest.get("access_token") == token
    assert len([d for d in devices.all() if d.kind_of is not None and d.id == device_id]) == 1


def test_discover_endpoint_rejects_missing_device_id(app: Flask) -> None:
    client = app.test_client()
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"kind": "pico_bin_client"}),
    )
    assert resp.status_code == 400


def test_discover_endpoint_tags_cache_entry_as_rest(app: Flask) -> None:
    """The cache entry needs a ``transport: "rest"`` hint so the
    admin's Register click on Settings -> Devices creates a REST-
    mode instance (not an MQTT one)."""
    client = app.test_client()
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "fresh_pico_2",
                "kind": "pico_bin_client",
                "mac": "aabbccddeeff",
            }
        ),
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["registered"] is False
    cache = app.config["DISCOVERY_CACHE"]
    entry = cache.get("fresh_pico_2")
    assert entry is not None
    assert entry.parsed.get("transport") == "rest"


def test_discover_returns_token_when_mac_matches_registered_instance(app: Flask) -> None:
    """Discover-then-claim flow: admin clicked Register on a previous
    Discovered entry, the resulting instance has the firmware's MAC
    on its manifest. On the firmware's next discover POST the MAC
    matches and the server returns the device's access token. No
    pairing code involved."""
    # Pre-register an instance with the MAC that the firmware will
    # present next. Mirrors what devices_register_discovered would
    # have done after the admin clicked Register.
    from app import device_service

    devices_registry = app.config["DEVICE_REGISTRY"]
    renderers = app.config["RENDERER_REGISTRY"]
    result = device_service.create_instance(
        devices=devices_registry,
        renderers=renderers,
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="claimed_pico",
        kind_id="pico_bin_client",
        mac="aa:bb:cc:dd:ee:ff",
        transport="rest",
    )
    assert result.device is not None
    expected_token = result.device.manifest["access_token"]

    # Firmware does its discover POST with the matching MAC.
    client = app.test_client()
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "claimed_pico",
                "kind": "pico_bin_client",
                "mac": "AABBCCDDEEFF",  # different format, same MAC
            }
        ),
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["registered"] is True
    assert body["device_token"] == expected_token
    assert body["device_id"] == "claimed_pico"
    assert "config" in body
    # Announced id matched the stored one, so nothing changed. The
    # headers are still present, so a client can tell this apart from a
    # server too old to report it.
    assert body["device_id_changed"] is False
    assert "announced_device_id" not in body
    assert resp.headers["X-Tesserae-Device-Id"] == "claimed_pico"
    assert resp.headers["X-Tesserae-Device-Id-Changed"] == "false"


def test_discover_flags_a_device_id_the_server_did_not_keep(app: Flask) -> None:
    """The MAC is the identity on this path, so announcing a different
    device_id still claims the matched instance and returns the stored
    id. That's deliberate (a re-flash with wiped settings re-acquires
    this way), but the response has to say so, or a client keeps using
    an id the server doesn't have and only notices by diffing the echo
    (issue #239)."""
    from app import device_service

    result = device_service.create_instance(
        devices=app.config["DEVICE_REGISTRY"],
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="device_a",
        kind_id="pico_bin_client",
        mac="aa:bb:cc:dd:ee:ff",
        transport="rest",
    )
    assert result.device is not None
    expected_token = result.device.manifest["access_token"]

    resp = app.test_client().post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": "device_b",
                "kind": "pico_bin_client",
                "mac": "aa:bb:cc:dd:ee:ff",
            }
        ),
    )

    # Still a success: the client is paired and the token works. An
    # error here would strand the re-flash case this path exists for.
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["registered"] is True
    assert body["device_token"] == expected_token
    assert body["device_id"] == "device_a"
    assert body["device_id_changed"] is True
    assert body["announced_device_id"] == "device_b"
    assert resp.headers["X-Tesserae-Device-Id"] == "device_a"
    assert resp.headers["X-Tesserae-Device-Id-Changed"] == "true"

    # The announced id is reported, not adopted: no second instance, and
    # the matched one keeps its id.
    assert app.config["DEVICE_REGISTRY"].get("device_b") is None
    assert app.config["DEVICE_REGISTRY"].get("device_a") is not None


def test_discover_rejects_missing_mac(app: Flask) -> None:
    """A discover POST without a MAC has nothing for the claim path to
    match on later: the announce would land in the Discovered strip,
    register cleanly, and then poll forever on ``registered: false``
    (issue #226). Reject it with a reason instead, and keep it out of
    the cache so no admin registers a pairing that can't complete."""
    client = app.test_client()
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"device_id": "no_mac_pico", "kind": "pico_bin_client"}),
    )
    assert resp.status_code == 400
    assert "mac" in resp.get_json()["error"].lower()
    assert app.config["DISCOVERY_CACHE"].get("no_mac_pico") is None


def test_discover_rejects_blank_or_placeholder_mac(app: Flask) -> None:
    """``mac: null`` and the placeholders that reach the wire as strings
    are all treated as "no MAC". A client formatting its own null into
    the body sends ``"None"``; a driver polled before the radio is up
    reports the all-zero or broadcast MAC. Taking any of them at face
    value is worse than rejecting: see the collision test below."""
    client = app.test_client()
    for value in (
        None,
        "",
        "   ",
        "None",
        "none",
        "null",
        "n/a",
        "undefined",
        "00:00:00:00:00:00",
        "FF-FF-FF-FF-FF-FF",
    ):
        resp = client.post(
            "/api/v1/device/discover",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"device_id": "blank_mac_pico", "mac": value}),
        )
        assert resp.status_code == 400, f"{value!r} should not pair"
        assert app.config["DISCOVERY_CACHE"].get("blank_mac_pico") is None


def test_discover_never_claims_a_token_via_a_placeholder_mac(app: Flask) -> None:
    """Two clients sending the same placeholder are not the same device.
    Before #226 the second one matched the first one's instance and was
    handed its access token, so a placeholder has to stay unclaimable
    even when an older install already persisted one (no migration: the
    stored value simply stops matching)."""
    from app import device_service

    result = device_service.create_instance(
        devices=app.config["DEVICE_REGISTRY"],
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="legacy_panel",
        kind_id="pico_bin_client",
        mac="None",  # what a pre-fix install persisted
        transport="rest",
    )
    assert result.device is not None
    victim_token = result.device.manifest["access_token"]

    client = app.test_client()
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"device_id": "other_panel", "kind": "pico_bin_client", "mac": "None"}),
    )
    assert resp.status_code == 400
    assert victim_token not in resp.get_data(as_text=True)


def test_register_does_not_persist_a_placeholder_mac(app: Flask) -> None:
    """The pairing-code path stores whatever MAC it's given. A stored
    placeholder would be claimable by any client sending the same string
    on /discover, so it's dropped: pairing still succeeds, the device
    just has no MAC to auto-claim with (issue #226)."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": "coded_pico", "kind": "pico_bin_client", "mac": "None"}),
    )
    assert resp.status_code == 201
    stored = app.config["DEVICE_REGISTRY"].get("coded_pico").manifest.get("mac")
    assert not stored, f"placeholder MAC persisted as {stored!r}"


def test_discover_endpoint_rate_limited(app: Flask) -> None:
    """Discovery shares the register endpoint's rate limiter; an
    attacker spamming discoveries gets 429 after the cap."""
    from app.state.rate_limiter import RateLimiter

    app.config["REGISTER_RATE_LIMITER"] = RateLimiter(max_attempts=2, window_s=60)
    client = app.test_client()
    body = json.dumps(
        {"device_id": "spam_pico", "kind": "pico_bin_client", "mac": "aa:bb:cc:00:00:01"}
    )
    for _ in range(2):
        resp = client.post(
            "/api/v1/device/discover",
            headers={"Content-Type": "application/json"},
            data=body,
        )
        assert resp.status_code == 200
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=body,
    )
    assert resp.status_code == 429


def test_admin_pairing_issue_requires_session(app: Flask) -> None:
    """Admin endpoints are session-gated despite living under /api/v1/
    (which is otherwise auth-bypassed). Unauth'd callers get 401."""
    client = app.test_client()
    # No /setup call -> no session.
    resp = client.post("/api/v1/device/admin/pairing/issue")
    assert resp.status_code == 401


def test_admin_pairing_issue_returns_code_when_authed(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post("/api/v1/device/admin/pairing/issue")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["code"].isdigit() and len(body["code"]) == 6
    # Code is consumable by the register endpoint.
    code = body["code"]
    reg = _register_via_api(client, code=code, device_id="just_for_test")
    assert reg.status_code == 201


def test_register_marks_instance_as_rest_transport(app: Flask) -> None:
    """Phase 1b: a REST-registered instance carries ``transport: "rest"``
    on its manifest so the push pipeline knows to skip MQTT publish."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    _register_via_api(client, code=code, device_id="bedroom_pico")
    devices = app.config["DEVICE_REGISTRY"]
    instance = devices.get("bedroom_pico")
    assert instance is not None
    assert instance.transport == "rest"
    assert instance.manifest.get("transport") == "rest"


def test_existing_mqtt_instances_default_to_mqtt_transport(app: Flask) -> None:
    """Backward compat: a pre-0.52 instance manifest with no ``transport``
    field reads as MQTT, which keeps the push pipeline behaving as before."""
    devices = app.config["DEVICE_REGISTRY"]
    # Pi BIN client kinds ship without a transport field on the kind
    # manifest (transport is per-instance). The kind itself, being
    # treated as a Device, should default to mqtt.
    pi_kind = devices.get("pi_bin_client")
    assert pi_kind is not None
    assert pi_kind.transport == "mqtt"


def test_push_pipeline_skips_publish_for_rest_devices(app: Flask) -> None:
    """End-to-end: a REST-mode instance's renderer clone is detected as
    http-polled, so ``_renderer_is_http_polled`` short-circuits the MQTT
    publish in ``_publish_artifact``. The transport mock would otherwise
    record a publish call we don't want."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    _register_via_api(client, code=code, device_id="bedroom_pico")
    push_mgr = app.config["PUSH_MANAGER"]
    renderers = app.config["RENDERER_REGISTRY"]
    # The cloned renderer for our REST device.
    clone = renderers.get("pico_bin__bedroom_pico")
    assert clone is not None
    assert push_mgr._renderer_is_http_polled(clone) is True
    # And the base mqtt-bound renderer is NOT marked http-polled, so
    # existing MQTT clients still publish normally.
    base = renderers.get("pi_bin")
    assert base is not None
    assert push_mgr._renderer_is_http_polled(base) is False


def test_admin_pairing_pending_lists_unredeemed_codes(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    a = client.post("/api/v1/device/admin/pairing/issue").get_json()["code"]
    b = client.post("/api/v1/device/admin/pairing/issue").get_json()["code"]
    resp = client.get("/api/v1/device/admin/pairing/pending")
    assert resp.status_code == 200
    codes = [p["code"] for p in resp.get_json()["pending"]]
    assert a in codes and b in codes


def test_log_endpoint_appends_to_event_log(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    resp = client.post(
        "/api/v1/device/bedroom_pico/log",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"level": "warn", "msg": "panel busy timeout"}),
    )
    assert resp.status_code == 200
    events = app.config["EVENT_LOG"]
    rows = events.list(type="device", limit=10)
    matches = [r for r in rows if r.target == "client_log" and r.source == "bedroom_pico"]
    assert matches, "no client_log event recorded"
    assert matches[0].status == "warn"
    assert matches[0].extra.get("msg") == "panel busy timeout"


def test_log_endpoint_accepts_list_msg_and_joins_with_newlines(app: Flask) -> None:
    """Memory-constrained MicroPython / CircuitPython clients can
    POST ``msg`` as a list of strings (typically
    ``traceback.format_exception()`` output) instead of joining
    them on-device, which would force an extra heap allocation at
    exactly the moment they most want to log, mid-exception."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    lines = [
        "Traceback (most recent call last):",
        '  File "main.py", line 42, in <module>',
        "    paint(frame)",
        "RuntimeError: panel busy",
    ]
    resp = client.post(
        "/api/v1/device/bedroom_pico/log",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"level": "error", "msg": lines}),
    )
    assert resp.status_code == 200
    events = app.config["EVENT_LOG"]
    rows = events.list(type="device", limit=10)
    matches = [r for r in rows if r.target == "client_log" and r.source == "bedroom_pico"]
    assert matches, "no client_log event recorded"
    assert matches[0].extra.get("msg") == "\n".join(lines)
    # Error-level entries also flow into the row's ``error`` slot.
    assert matches[0].error == "\n".join(lines)


def test_log_endpoint_strips_per_line_trailing_newlines_before_joining(app: Flask) -> None:
    """``traceback.format_exception()`` returns lines already
    terminated with ``\\n``. A naive ``"\\n".join(...)`` would emit
    double newlines and surface as blank lines between every
    traceback row on the Events page. ``_coerce_log_msg`` strips
    one trailing newline per line before joining so both shapes
    (pre-newlined and hand-crafted) produce clean output."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    # Mirrors ``traceback.format_exception()``: each entry ends in
    # ``\n``. Expected joined output has SINGLE newlines between
    # rows and no trailing newline; not the doubled-newline gunk a
    # naive join would produce.
    pre_newlined = [
        "Traceback (most recent call last):\n",
        '  File "main.py", line 42, in <module>\n',
        "    paint(frame)\n",
        "RuntimeError: panel busy\n",
    ]
    resp = client.post(
        "/api/v1/device/bedroom_pico/log",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"level": "error", "msg": pre_newlined}),
    )
    assert resp.status_code == 200
    events = app.config["EVENT_LOG"]
    rows = events.list(type="device", limit=10)
    matches = [r for r in rows if r.target == "client_log" and r.source == "bedroom_pico"]
    expected = (
        "Traceback (most recent call last):\n"
        '  File "main.py", line 42, in <module>\n'
        "    paint(frame)\n"
        "RuntimeError: panel busy"
    )
    assert matches[0].extra.get("msg") == expected
    # Defensive: confirm no double-newlines snuck in.
    assert "\n\n" not in matches[0].extra.get("msg")


def test_log_endpoint_caps_oversized_msg_at_4kb(app: Flask) -> None:
    """A noisy client can't flood the EventLog one entry at a time:
    msg is capped at 4 KB (post-join for list inputs)."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    huge = "x" * 10_000
    resp = client.post(
        "/api/v1/device/bedroom_pico/log",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"level": "info", "msg": huge}),
    )
    assert resp.status_code == 200
    events = app.config["EVENT_LOG"]
    rows = events.list(type="device", limit=10)
    matches = [r for r in rows if r.target == "client_log" and r.source == "bedroom_pico"]
    assert matches
    assert len(matches[0].extra.get("msg")) == 4096


# -- CORS ---------------------------------------------------------------


def test_cors_headers_present_on_normal_response(app: Flask) -> None:
    """Browser-based callers (the device emulator at
    emulator.tesserae.ink, future in-browser test-push UI) need the
    Access-Control-Allow-* headers on every REST API response."""
    client = app.test_client()
    resp = client.get("/api/v1/device/nonexistent/frame")
    # Auth fails before frame logic, but the after_request hook still
    # paints the headers — that's what we're verifying.
    assert resp.headers.get("Access-Control-Allow-Origin") == "*"
    assert "GET" in resp.headers.get("Access-Control-Allow-Methods", "")
    assert "POST" in resp.headers.get("Access-Control-Allow-Methods", "")
    assert "Authorization" in resp.headers.get("Access-Control-Allow-Headers", "")
    expose = resp.headers.get("Access-Control-Expose-Headers", "")
    assert "ETag" in expose
    assert "Content-Location" in expose


def test_cors_preflight_returns_204(app: Flask) -> None:
    """OPTIONS preflight short-circuits to 204 with the CORS headers
    attached, instead of falling through to the route handlers
    (which would 405 on an OPTIONS request)."""
    client = app.test_client()
    resp = client.options(
        "/api/v1/device/bedroom_pico/frame",
        headers={
            "Origin": "https://emulator.tesserae.ink",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert resp.status_code == 204
    assert resp.headers.get("Access-Control-Allow-Origin") == "*"
    assert "Authorization" in resp.headers.get("Access-Control-Allow-Headers", "")


def test_cors_preflight_register_allows_pairing_code_header(app: Flask) -> None:
    """The /register endpoint reads the 6-digit pair code from an
    ``X-Pairing-Code`` header (see app/rest_api.py:post_register).
    The browser sends a preflight asking whether that header is
    allowed before firing the real POST; the response must list it
    or Chrome / Safari refuse to send the request."""
    client = app.test_client()
    resp = client.options(
        "/api/v1/device/register",
        headers={
            "Origin": "http://localhost:8080",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "X-Pairing-Code, Content-Type",
        },
    )
    assert resp.status_code == 204
    allowed = resp.headers.get("Access-Control-Allow-Headers", "")
    assert "X-Pairing-Code" in allowed
    assert "Content-Type" in allowed


def test_cors_preflight_for_status_post(app: Flask) -> None:
    """The status endpoint is the POST path the emulator hits most
    often (heartbeats every poll). Confirm OPTIONS works there too."""
    client = app.test_client()
    resp = client.options("/api/v1/device/bedroom_pico/status")
    assert resp.status_code == 204
    assert "POST" in resp.headers.get("Access-Control-Allow-Methods", "")


def test_cors_headers_on_auth_failure(app: Flask) -> None:
    """A 401 from a missing/invalid token must still carry the CORS
    headers — otherwise the browser swallows the response and the
    emulator can't even surface the auth error to the user."""
    client = app.test_client()
    resp = client.get(
        "/api/v1/device/bedroom_pico/frame",
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert resp.status_code in (401, 403)
    assert resp.headers.get("Access-Control-Allow-Origin") == "*"


def test_repair_resets_event_dedup_counter(app: Flask) -> None:
    """A reflash wipes the firmware's NVS wake-event counter, and since
    the kind heal keeps the device row across reflashes, the server's
    persisted high-water mark would otherwise dedup EVERY subsequent
    button/touch (counter restarts at 1 <= old mark). Both re-pair
    paths (/register on existing id, /discover MAC claim) must forget
    the mark."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    first = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": "hall_e1003", "kind": "esp32_client", "mac": "aa:bb:cc:00:00:99"}
        ),
    )
    assert first.status_code == 201
    token = first.get_json()["device_token"]

    def post_button(event_id: int):
        return client.post(
            "/api/v1/device/hall_e1003/status",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            data=json.dumps({"button": "refresh", "button_event_id": event_id}),
        )

    assert post_button(50).status_code == 200
    store = app.config["DEVICE_ROTATION_STATE_STORE"]
    assert store.get("hall_e1003").last_button_event_id == 50
    # Pre-fix behaviour: a post-reflash event_id=1 would be swallowed.

    # Reflash path A: MAC-claim discover, once the owner allows it (#515).
    assert client.post("/settings/devices/hall_e1003/allow-repair").status_code == 302
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {"device_id": "hall_e1003", "kind": "esp32_client", "mac": "aa:bb:cc:00:00:99"}
        ),
    )
    assert resp.status_code == 200 and resp.get_json()["registered"] is True
    state = store.get("hall_e1003")
    assert state is None or state.last_button_event_id is None

    assert post_button(1).status_code == 200
    assert store.get("hall_e1003").last_button_event_id == 1

    # Reflash path B: re-register with a fresh pairing code.
    code2 = _issue_pairing(app)
    again = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code2, "Content-Type": "application/json"},
        data=json.dumps({"device_id": "hall_e1003", "kind": "esp32_client"}),
    )
    assert again.status_code == 200 and again.get_json()["reused_existing"] is True
    state = store.get("hall_e1003")
    assert state is None or state.last_button_event_id is None
    assert post_button(1).status_code == 200
    assert store.get("hall_e1003").last_button_event_id == 1


def test_counter_restart_without_repair_still_dispatches(app: Flask) -> None:
    """The firmware's wake-event counter is RTC-backed and restarts at 0
    on ANY power cycle, usually without a re-pair (the token survives in
    NVS). Dedup is therefore equality-only: a lower id is a restart (or
    an offline-queue replay), never a retry, and must dispatch."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": "desk_e1003", "kind": "esp32_client"}),
    )
    token = resp.get_json()["device_token"]
    store = app.config["DEVICE_ROTATION_STATE_STORE"]

    def post_button(event_id: int):
        return client.post(
            "/api/v1/device/desk_e1003/status",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            data=json.dumps({"button": "refresh", "button_event_id": event_id}),
        )

    assert post_button(50).status_code == 200
    assert store.get("desk_e1003").last_button_event_id == 50
    # Power cycle, no re-pair: counter restarts at 1 -> must dispatch.
    assert post_button(1).status_code == 200
    assert store.get("desk_e1003").last_button_event_id == 1
    # A true retry (same id) is still swallowed: the high-water mark
    # stays, and the dedup outcome leaves state untouched.
    assert post_button(1).status_code == 200
    assert store.get("desk_e1003").last_button_event_id == 1


def test_discover_says_the_body_is_not_json(app: Flask) -> None:
    """A client formatting a Python repr instead of serialising JSON
    (single quotes, bare ``None``) sends something Flask can't parse. The
    empty-dict fallback used to surface that as "device_id is required",
    which sends the client author looking for a field they did send
    (issue #226)."""
    client = app.test_client()
    resp = client.post(
        "/api/v1/device/discover",
        headers={"Content-Type": "application/json"},
        data="{'device_id': 'pico_repr', 'kind': 'pico_bin_client', 'mac': None}",
    )
    assert resp.status_code == 400
    assert "valid JSON" in resp.get_json()["error"]


def test_register_says_the_body_is_not_json(app: Flask) -> None:
    """Same message on the pairing-code path."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data="{'device_id': 'pico_repr'}",
    )
    assert resp.status_code == 400
    assert "valid JSON" in resp.get_json()["error"]


def test_empty_body_still_names_the_missing_field(app: Flask) -> None:
    """No body at all is a different mistake from a malformed one, and
    keeps the field-level message."""
    client = app.test_client()
    resp = client.post("/api/v1/device/discover", headers={"Content-Type": "application/json"})
    assert resp.status_code == 400
    assert "device_id" in resp.get_json()["error"]


# -- next_poll_s projection (#241) ---------------------------------------


class _StubEvent:
    """Minimal stand-in for ``app.device_upcoming.UpcomingEvent``; only the
    two fields ``_projected_poll_s`` reads."""

    def __init__(self, *, in_seconds: float, certainty: str = "scheduled") -> None:
        from datetime import UTC, datetime, timedelta

        self.scheduled_at = datetime.now(UTC) + timedelta(seconds=in_seconds)
        self.certainty = certainty


class _StubScheduler:
    def __init__(self, events: list[Any] | None = None, *, boom: bool = False) -> None:
        self._events = events or []
        self._boom = boom
        self.calls: list[dict[str, Any]] = []

    def upcoming_for_device(self, device_id: str, **kwargs: Any) -> list[Any]:
        self.calls.append({"device_id": device_id, **kwargs})
        if self._boom:
            raise RuntimeError("projection exploded")
        return self._events


def _paired_client(app: Flask, device_id: str = "poll_panel") -> tuple[Any, str]:
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id=device_id)
    return client, resp.get_json()["device_token"]


def _poll_after_status(app: Flask, client, token: str, device_id: str = "poll_panel") -> int:
    resp = client.post(
        f"/api/v1/device/{device_id}/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 80}),
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return int(resp.get_json()["next_poll_s"])


def _set_sleep_interval(app: Flask, device_id: str, seconds: int) -> None:
    store = app.config["SETTINGS_STORE"]
    section = store.get_section("devices") or {}
    entry = dict(section.get(device_id) or {})
    entry["sleep_interval_s"] = seconds
    store.patch_section("devices", {device_id: entry})


@pytest.mark.parametrize("firmware_s", [28800, 3600])
def test_status_after_quiet_hours_predicts_the_issued_sleep(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    firmware_s: int,
) -> None:
    import datetime as dt

    now = dt.datetime(2026, 1, 15, 8, 30, 0, tzinfo=ZoneInfo("UTC"))

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    client = app.test_client()
    _sign_in(client)
    device_id = "quiet_hours_panel"
    response = _register_via_api(
        client, code=_issue_pairing(app), device_id=device_id, kind="esp32_client"
    )
    assert response.status_code == 201
    token = response.get_json()["device_token"]
    _set_sleep_interval(app, device_id, 3600)
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "timezone": "UTC",
            "quiet_hours_enabled": True,
            "quiet_hours_start": "23:00",
            "quiet_hours_end": "08:00",
            "quiet_hours_sleep": True,
        },
    )
    monkeypatch.setattr(dt, "datetime", FixedDateTime)
    monkeypatch.setattr(time, "time", lambda: now.timestamp())
    response = client.post(
        f"/api/v1/device/{device_id}/status",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "next_sleep_s": firmware_s,
            "sleep_until": now.timestamp() + firmware_s,
            "battery_pct": 80,
        },
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["next_poll_s"] == 3600 and "wake_at" not in body
    entry = app.config["DEVICE_TELEMETRY"].get(device_id)
    assert entry is not None
    assert entry.predicted_next_wake_at == now.replace(hour=9).timestamp()
    assert entry.last_sleep_interval_s == 3600
    assert entry.prediction_source == ("firmware" if firmware_s == 3600 else "issued")


def test_next_poll_s_pulls_forward_to_a_projected_content_change(app: Flask) -> None:
    """#241: a dashboard change 120 s out beats the 900 s configured grid,
    plus the scheduler margin so the client doesn't race the tick and the
    compose."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 900)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=120)])

    poll = _poll_after_status(app, client, token)
    assert 185 <= poll <= 190  # 120 + 70 margin, minus a few seconds of test latency


def test_next_poll_s_never_exceeds_the_configured_interval(app: Flask) -> None:
    """The configured interval is the staleness the operator signed up for,
    and it's the only cover for manual Send / webhooks / HA events, none of
    which are projectable. A distant change must not extend the sleep."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 300)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=7200)])

    assert _poll_after_status(app, client, token) == 300


def _quiet_now_settings(app: Flask, *, sleep: bool) -> None:
    """App-level quiet hours (UTC) that started an hour ago and end two
    hours from now, so the test device is inside the window right now."""
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    start = now - timedelta(hours=1)
    end = now + timedelta(hours=2)
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "timezone": "UTC",
            "quiet_hours_enabled": True,
            "quiet_hours_start": start.strftime("%H:%M"),
            "quiet_hours_end": end.strftime("%H:%M"),
            "quiet_hours_sleep": sleep,
        },
    )


def test_next_poll_s_sleeps_through_quiet_hours_when_asked(app: Flask) -> None:
    """#299: inside a quiet window with sleep-through on, the wake is
    pushed to a minute past the window's end plus the margin, well past
    the 300 s configured interval."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 300)
    _quiet_now_settings(app, sleep=True)

    poll = _poll_after_status(app, client, token)
    assert 7200 <= poll <= 7320  # ~2 h to end, +1 min inclusive end, +30 s margin


def _quiet_ending_soon(app: Flask) -> None:
    from datetime import UTC, timedelta

    now = datetime.now(UTC)
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "timezone": "UTC",
            "quiet_hours_enabled": True,
            "quiet_hours_start": (now - timedelta(hours=9)).strftime("%H:%M"),
            "quiet_hours_end": (now + timedelta(minutes=2)).strftime("%H:%M"),
            "quiet_hours_sleep": True,
        },
    )


def test_a_frame_waking_just_before_quiet_hours_end_wakes_again_as_they_end(app: Flask) -> None:
    """A long sleep drifts: frames wake a couple of minutes before the window
    ends. With a lineup due, the next wake is the window's end, when the
    catch-up lands, not a whole interval later."""
    from app.state.deck_model import Deck, DeckPage

    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 1800)
    _quiet_ending_soon(app)
    app.config["DECK_STORE"].upsert(
        Deck(
            id="all_day",
            name="All day",
            device_ids=["poll_panel"],
            pages=[DeckPage(page_id="sky")],
            advance="timer",
            advance_interval_minutes=30,
            advance_anchor="00:00",
        )
    )
    assert 100 <= _poll_after_status(app, client, token) <= 300


def test_a_frame_with_nothing_due_keeps_its_interval_as_quiet_hours_end(app: Flask) -> None:
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 1800)
    _quiet_ending_soon(app)
    assert _poll_after_status(app, client, token) == 1800


def test_next_poll_s_keeps_the_interval_inside_quiet_hours_by_default(app: Flask) -> None:
    """Quiet hours alone only filter automation; the panel still wakes on
    its interval unless sleep-through is switched on."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 300)
    _quiet_now_settings(app, sleep=False)

    assert _poll_after_status(app, client, token) == 300


def test_next_poll_s_ignores_sleep_through_when_quiet_never_ends(app: Flask) -> None:
    """Every day quiet all day has no end to sleep to; the device keeps
    its interval rather than being told to sleep for the maximum."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 300)
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "timezone": "UTC",
            "quiet_hours_enabled": True,
            "quiet_hours_all_day": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            "quiet_hours_sleep": True,
        },
    )
    assert _poll_after_status(app, client, token) == 300


def _poll_at(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    now_iso: str,
    *,
    touch_off: bool = False,
    **config: Any,
) -> int:
    """``next_poll_s`` for a check-in at ``now_iso`` (UTC), with the quiet
    hours of #797: 21:30 to 07:55 every day, and Sunday quiet all day."""
    import datetime as dt

    now = dt.datetime.fromisoformat(now_iso).replace(tzinfo=ZoneInfo("UTC"))

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    client, token = _paired_client(app)
    _set_device_config(app, "poll_panel", **config)
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "timezone": "UTC",
            "quiet_hours_enabled": True,
            "quiet_hours_start": "21:30",
            "quiet_hours_end": "07:55",
            "quiet_hours_all_day": ["sun"],
            "quiet_hours_sleep": True,
            "quiet_hours_touch_off": touch_off,
        },
    )
    monkeypatch.setattr(dt, "datetime", FixedDateTime)
    monkeypatch.setattr(time, "time", lambda: now.timestamp())
    return _poll_after_status(app, client, token)


@pytest.mark.parametrize(
    ("now", "interval_s", "expected_s"),
    [
        # Saturday morning, a day's sleep: Monday 07:56:30, not Sunday 08:00.
        ("2026-01-17T08:00:00", 86400, 47 * 3600 + 56 * 60 + 30),
        # A quarter past nine in the evening, half an hour's sleep.
        ("2026-01-15T21:15:00", 1800, 10 * 3600 + 41 * 60 + 30),
        # Inside the window, a sleep that ends inside the next one.
        ("2026-01-15T07:00:00", 86400, 24 * 3600 + 56 * 60 + 30),
        # The wake is outside the window, before it and after it.
        ("2026-01-15T21:15:00", 600, 600),
        ("2026-01-15T21:15:00", 43200, 43200),
    ],
)
def test_next_poll_s_moves_a_wake_out_of_quiet_hours(
    app: Flask, monkeypatch: pytest.MonkeyPatch, now: str, interval_s: int, expected_s: int
) -> None:
    """#797: the display checked in before the window and was told to wake
    inside it, on a day its Wi-Fi was off."""
    assert _poll_at(app, monkeypatch, now, sleep_interval_s=interval_s) == expected_s


def test_a_change_sent_just_before_quiet_hours_is_still_collected(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lineup changes at 21:29:30 and the display is called back 70 s
    later, in the first minute of the window: it wakes for that picture."""
    from datetime import UTC, datetime

    event = _StubEvent(in_seconds=0)
    event.scheduled_at = datetime(2026, 1, 15, 21, 29, 30, tzinfo=UTC)
    app.config["SCHEDULER"] = _StubScheduler([event])
    assert _poll_at(app, monkeypatch, "2026-01-15T21:15:00", sleep_interval_s=1800) == 940


@pytest.mark.parametrize(
    ("touch_enabled", "expected_s"), [(True, 1800), (False, 10 * 3600 + 41 * 60 + 30)]
)
def test_a_touch_panel_checks_in_once_to_be_told_touch_is_off(
    app: Flask, monkeypatch: pytest.MonkeyPatch, touch_enabled: bool, expected_s: int
) -> None:
    """Touch off is delivered by a wake inside the window, so a window that
    asks for it keeps that wake, on a panel whose touch is on."""
    config = {"sleep_interval_s": 1800, "touch_enabled": touch_enabled}
    poll = _poll_at(app, monkeypatch, "2026-01-15T21:15:00", touch_off=True, **config)
    assert poll == expected_s


# -- #327: touchscreen off inside a quiet window ---------------------------


def _set_device_config(app: Flask, device_id: str, **values: Any) -> None:
    store = app.config["SETTINGS_STORE"]
    section = store.get_section("devices") or {}
    entry = dict(section.get(device_id) or {})
    entry.update(values)
    store.patch_section("devices", {device_id: entry})


def _status_config(client, token: str, device_id: str = "poll_panel") -> dict[str, Any]:
    resp = client.post(
        f"/api/v1/device/{device_id}/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({"battery_pct": 80}),
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()["config"]


def _quiet_touch_off(app: Flask, *, touch_off: bool, inside: bool = True) -> None:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    # Inside: started an hour ago, ends in two. Outside: opens in two
    # hours and closes in three, so now is before it.
    start = now - timedelta(hours=1) if inside else now + timedelta(hours=2)
    end = now + timedelta(hours=2) if inside else now + timedelta(hours=3)
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "timezone": "UTC",
            "quiet_hours_enabled": True,
            "quiet_hours_start": start.strftime("%H:%M"),
            "quiet_hours_end": end.strftime("%H:%M"),
            "quiet_hours_touch_off": touch_off,
        },
    )


def test_status_reports_touch_off_inside_a_quiet_window_that_asks(app: Flask) -> None:
    """The panel is told touch is off for this wake, so its firmware parks
    the digitiser for the sleep; the operator's stored setting is untouched,
    so the first wake after the window turns it back on."""
    client, token = _paired_client(app)
    _set_device_config(app, "poll_panel", touch_enabled=True)
    _quiet_touch_off(app, touch_off=True)

    config = _status_config(client, token)
    assert config["touch_enabled"] is False
    assert config["touch_quiet"] is True
    stored = app.config["SETTINGS_STORE"].get_section("devices")["poll_panel"]
    assert stored["touch_enabled"] is True


def test_status_keeps_touch_on_in_quiet_hours_by_default(app: Flask) -> None:
    """Opt-in: a tap can still wake a sleeping panel at night (a bedside
    light switch) unless the operator asks otherwise."""
    client, token = _paired_client(app)
    _set_device_config(app, "poll_panel", touch_enabled=True)
    _quiet_touch_off(app, touch_off=False)

    assert _status_config(client, token)["touch_enabled"] is True


def test_status_keeps_touch_on_outside_the_quiet_window(app: Flask) -> None:
    client, token = _paired_client(app)
    _set_device_config(app, "poll_panel", touch_enabled=True)
    _quiet_touch_off(app, touch_off=True, inside=False)

    config = _status_config(client, token)
    assert config["touch_enabled"] is True
    assert "touch_quiet" not in config


def test_status_leaves_touch_alone_on_an_always_on_panel(app: Flask) -> None:
    """An always-on panel never sleeps, so parking saves nothing and touch
    is how it is used."""
    client, token = _paired_client(app)
    _set_device_config(app, "poll_panel", touch_enabled=True, always_on=True)
    _quiet_touch_off(app, touch_off=True)

    assert _status_config(client, token)["touch_enabled"] is True


def test_status_does_not_add_touch_config_to_a_panel_without_it(app: Flask) -> None:
    client, token = _paired_client(app)
    _quiet_touch_off(app, touch_off=True)

    assert "touch_enabled" not in _status_config(client, token)


def test_next_poll_s_wakes_for_a_send_just_before_wake_lineup(app: Flask) -> None:
    """A lineup that sends just before the display wakes projects its
    changes as ``estimated``. They pull the wake earlier like any other
    change, or a display on a long interval never falls into step with its
    lineup (#625)."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 600)
    app.config["SCHEDULER"] = _StubScheduler(
        [_StubEvent(in_seconds=45, certainty="estimated")],
    )

    assert 110 <= _poll_after_status(app, client, token) <= 116  # 45 + 70 margin


def test_next_poll_s_takes_the_soonest_change_whatever_its_certainty(app: Flask) -> None:
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 900)
    app.config["SCHEDULER"] = _StubScheduler(
        [
            _StubEvent(in_seconds=45, certainty="estimated"),
            _StubEvent(in_seconds=200, certainty="conditional"),
        ],
    )

    assert 110 <= _poll_after_status(app, client, token) <= 116


def test_next_poll_s_floors_an_imminent_change(app: Flask) -> None:
    """A change one second away lands at the scheduler margin, never below
    the content floor."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 900)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=1)])

    poll = _poll_after_status(app, client, token)
    assert 69 <= poll <= 71  # ~1 s out + 70 s scheduler margin


def test_next_poll_s_retries_a_change_the_next_tick_will_fire(app: Flask) -> None:
    """A daily lineup whose target has just passed but which the 30 s tick
    has not fired yet is projected at "now", which lands here a fraction of
    a second in the past once ``scheduled_at`` is truncated to the second.
    It used to be skipped as stale, so a device that polled a moment before
    the tick (its own wake was projected from the same target) was told to
    sleep its whole interval on the old frame. It is imminent: poll again
    after the margin."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 21600)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=-0.5)])

    poll = _poll_after_status(app, client, token)
    assert 67 <= poll <= 70  # overdue clamps to 0 + 70 s scheduler margin


def test_next_poll_s_still_ignores_a_stale_projection(app: Flask) -> None:
    """Overdue by more than a tick is not "about to fire", it is a
    projection the engine has moved past; the configured interval stands."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 900)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=-120)])

    assert _poll_after_status(app, client, token) == 900


def test_next_poll_s_floor_never_slows_a_hot_polling_panel(app: Flask) -> None:
    """A panel deliberately configured below the floor keeps its cadence;
    the floor is clamped by the configured interval, not applied over it."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 10)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=1)])

    assert _poll_after_status(app, client, token) == 10


def _set_always_on(app: Flask, device_id: str, awake_poll_s: int) -> None:
    store = app.config["SETTINGS_STORE"]
    section = store.get_section("devices") or {}
    entry = dict(section.get(device_id) or {})
    entry["always_on"] = True
    entry["awake_poll_s"] = awake_poll_s
    store.patch_section("devices", {device_id: entry})


def test_next_poll_s_floor_does_not_hold_back_an_always_on_panel(app: Flask) -> None:
    """The content floor stops a SLEEPING device spinning its radio up for
    a change it could have waited for. An always-on panel is already
    associated, so an early poll costs one conditional GET, and holding it
    at the content floor would discard the pull-forward this exists to
    deliver."""
    client, token = _paired_client(app)
    _set_always_on(app, "poll_panel", 60)
    app.config["SCHEDULER"] = None
    _set_widget_change(app, "poll_panel", time.time() + 1)

    poll = _poll_after_status(app, client, token)
    # An imminent widget change resolves to the render margin (~20 s). The
    # old floor would have rounded that up to 30; the awake floor leaves it
    # alone.
    assert AWAKE_POLL_MIN_S <= poll < 30


def test_next_poll_s_still_pulls_forward_for_an_always_on_panel(app: Flask) -> None:
    """Pull-forward survives the floor change: a change 25 s out beats the
    120 s awake cadence rather than being rounded up to it."""
    client, token = _paired_client(app)
    _set_always_on(app, "poll_panel", 120)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=25)])

    poll = _poll_after_status(app, client, token)
    assert 91 <= poll <= 95  # 25 + 70 margin, under the 120 s cadence


def test_next_poll_s_falls_back_when_the_projection_raises(app: Flask) -> None:
    """A heartbeat is a hot device path; a projection fault must degrade to
    the configured interval, not 500 the client."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 240)
    app.config["SCHEDULER"] = _StubScheduler(boom=True)

    assert _poll_after_status(app, client, token) == 240


def test_next_poll_s_without_a_scheduler_is_the_configured_interval(app: Flask) -> None:
    """No scheduler (MQTT-only deployments, tests) means no projection."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 120)
    app.config["SCHEDULER"] = None

    assert _poll_after_status(app, client, token) == 120


def test_next_poll_s_only_projects_as_far_as_the_configured_interval(app: Flask) -> None:
    """Anything past the ceiling is capped to it anyway, so the record walk
    is bounded to the configured window rather than the 24 h default."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 600)
    sched = _StubScheduler([])
    app.config["SCHEDULER"] = sched

    _poll_after_status(app, client, token)
    assert sched.calls[0]["hours"] == 1


# -- widget-declared next change (#243) ----------------------------------


def _set_widget_change(app: Flask, device_id: str, when: float) -> None:
    from app import widget_next_change

    widget_next_change.record(app, device_id, [when], now=when - 1)


def test_widget_declared_change_pulls_the_poll_forward(app: Flask) -> None:
    """A meeting ending is neither a schedule nor a rotation step, so the
    projection cannot see it; only the widget can say."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 3600)
    app.config["SCHEDULER"] = None
    _set_widget_change(app, "poll_panel", time.time() + 300)

    poll = _poll_after_status(app, client, token)
    assert 310 <= poll <= 321  # 300 + 20 margin, minus test latency


def test_widget_hint_never_exceeds_the_configured_ceiling(app: Flask) -> None:
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 120)
    app.config["SCHEDULER"] = None
    _set_widget_change(app, "poll_panel", time.time() + 9000)

    assert _poll_after_status(app, client, token) == 120


def test_soonest_of_schedule_and_widget_wins(app: Flask) -> None:
    """Both sources feed one answer; whichever comes first decides."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 3600)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=900)])
    _set_widget_change(app, "poll_panel", time.time() + 200)

    assert 210 <= _poll_after_status(app, client, token) <= 221


def test_schedule_still_wins_when_it_is_sooner(app: Flask) -> None:
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 3600)
    app.config["SCHEDULER"] = _StubScheduler([_StubEvent(in_seconds=100)])
    _set_widget_change(app, "poll_panel", time.time() + 2000)

    assert 166 <= _poll_after_status(app, client, token) <= 171


def test_a_broken_projection_does_not_lose_the_widget_hint(app: Flask) -> None:
    """The two sources are gathered independently on purpose: a scheduler
    fault used to return the configured interval and drop everything."""
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 3600)
    app.config["SCHEDULER"] = _StubScheduler(boom=True)
    _set_widget_change(app, "poll_panel", time.time() + 240)

    assert 250 <= _poll_after_status(app, client, token) <= 261


def test_an_elapsed_widget_hint_is_ignored(app: Flask) -> None:
    client, token = _paired_client(app)
    _set_sleep_interval(app, "poll_panel", 600)
    app.config["SCHEDULER"] = None
    _set_widget_change(app, "poll_panel", time.time() - 60)

    assert _poll_after_status(app, client, token) == 600


def test_next_change_parsing_accepts_the_shapes_widgets_use() -> None:
    from app.widget_next_change import parse_next_change

    assert parse_next_change("2026-08-21T15:00:00+00:00") is not None
    assert parse_next_change("2026-08-21T15:00:00Z") is not None
    assert parse_next_change(1_800_000_000) == 1_800_000_000.0
    assert parse_next_change(None) is None
    assert parse_next_change("not a date") is None
    assert parse_next_change("") is None
    # True is an int in Python; a boolean is never a timestamp.
    assert parse_next_change(True) is None


def test_record_keeps_only_the_soonest_future_hint(app: Flask) -> None:
    from app import widget_next_change

    now = time.time()
    got = widget_next_change.record(app, "poll_panel", [now + 900, now + 120, now - 30], now=now)
    assert got == now + 120


def test_record_replaces_rather_than_merges(app: Flask) -> None:
    """A re-render supersedes the last one, including a hint that has gone
    because the page was edited or the widget swapped out."""
    from app import widget_next_change

    now = time.time()
    widget_next_change.record(app, "poll_panel", [now + 60], now=now)
    widget_next_change.record(app, "poll_panel", [], now=now)
    assert widget_next_change.peek(app, "poll_panel") is None


def test_absurdly_distant_hints_are_dropped(app: Flask) -> None:
    from app import widget_next_change

    now = time.time()
    assert widget_next_change.record(app, "poll_panel", [now + 40 * 86400], now=now) is None


class _StubPush:
    """Minimal PushManager stand-in for the widget-change refresh path."""

    def __init__(self, latest: dict[str, Any] | None):
        self.latest = latest
        self.pushes: list[dict[str, Any]] = []

    def latest_render_for(self, device_id: str) -> dict[str, Any] | None:
        return self.latest

    def push(self, page_id: str, *, device_ids=None, source: str = "page", **kw: Any) -> Any:
        self.pushes.append({"page_id": page_id, "device_ids": device_ids, "source": source})
        return None

    def record_frame_served(self, *a: Any, **k: Any) -> None:
        return None


def _refresh(app: Flask, *, rendered_at: float, change_at: float, page_id: str | None = "morning"):
    from app import widget_next_change
    from app.rest_api import _refresh_if_widget_change_elapsed

    device = _devices_registry_device(app)
    latest: dict[str, Any] = {"digest": "d", "ext": "bin", "timestamp": rendered_at}
    if page_id is not None:
        latest["page_id"] = page_id
    pm = _StubPush(latest)
    widget_next_change.record(app, device.id, [change_at], now=change_at - 1)
    with app.test_request_context():
        _refresh_if_widget_change_elapsed(device, pm)
    return pm, widget_next_change.peek(app, device.id)


def _devices_registry_device(app: Flask):
    reg = app.config["DEVICE_REGISTRY"]
    for dev in reg.devices.values():
        if dev.kind_of is None:
            return dev
    raise AssertionError("no device kind available")


def test_frame_rerenders_when_the_change_invalidated_the_frame(app: Flask) -> None:
    """Waking at the right moment is pointless if /frame hands back the
    artefact composed before the change."""
    now = time.time()
    pm, remaining = _refresh(app, rendered_at=now - 600, change_at=now - 60)
    assert [p["page_id"] for p in pm.pushes] == ["morning"]
    assert remaining is None  # consumed, so it cannot fire twice


def test_frame_does_not_rerender_a_frame_newer_than_the_change(app: Flask) -> None:
    now = time.time()
    pm, _ = _refresh(app, rendered_at=now - 10, change_at=now - 60)
    assert pm.pushes == []


def test_frame_does_not_rerender_before_the_change(app: Flask) -> None:
    now = time.time()
    pm, remaining = _refresh(app, rendered_at=now - 600, change_at=now + 300)
    assert pm.pushes == []
    assert remaining is not None  # still pending, not consumed


def test_frame_refresh_needs_a_timestamp_to_prove_staleness(app: Flask) -> None:
    """Without one we cannot show the frame is old, and re-rendering on
    every poll would be worse than one stale wake."""
    from app import widget_next_change
    from app.rest_api import _refresh_if_widget_change_elapsed

    now = time.time()
    device = _devices_registry_device(app)
    pm = _StubPush({"digest": "d", "ext": "bin", "page_id": "morning"})
    widget_next_change.record(app, device.id, [now - 60], now=now - 61)
    with app.test_request_context():
        _refresh_if_widget_change_elapsed(device, pm)
    assert pm.pushes == []


def test_frame_refresh_survives_a_render_without_a_page(app: Flask) -> None:
    now = time.time()
    pm, remaining = _refresh(app, rendered_at=now - 600, change_at=now - 60, page_id=None)
    assert pm.pushes == []
    assert remaining is None


def test_a_button_key_on_frame_and_status_selects_its_own_binding(app: Flask) -> None:
    """``button_key`` (the physical button) rides beside ``button`` on the
    frame GET and the status POST, and a map entry for it wins."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    token = resp.get_json()["device_token"]

    settings = app.config["SETTINGS_STORE"]
    devices = settings.get_section("devices") or {}
    devices["bedroom_pico"] = {
        **devices.get("bedroom_pico", {}),
        "button_map": {"a": "fetch_latest", "d": "fetch_latest"},
    }
    settings.update_section("devices", devices)
    app.config["PUSH_MANAGER"]._latest_renders["bedroom_pico"] = {
        "digest": "abc123",
        "ext": "bin",
        "filename": "abc123.bin",
        "renderer_id": "pico_bin",
        "timestamp": time.time(),
        "composition_digest": "comp123",
    }
    headers = {"Authorization": f"Bearer {token}"}

    frame = client.get(
        "/api/v1/device/bedroom_pico/frame?button=left&button_key=A&button_event_id=20",
        headers=headers,
    )
    status = client.post(
        "/api/v1/device/bedroom_pico/status",
        json={"button": "d", "button_key": "d", "button_event_id": 21},
        headers=headers,
    )

    assert frame.status_code == 200
    assert status.status_code == 200
    rows = [
        row
        for row in app.config["EVENT_LOG"].list(type="push")
        if row.source == "button" and row.target == "bedroom_pico"
    ]
    # Both presses ran the key's binding (fetch_latest), not left's default
    # rotate_prev or an unmapped "d".
    assert sorted(row.extra["button_event_id"] for row in rows if row.status == "fetched") == [
        20,
        21,
    ]


# -- PaperS3 portrait heal (firmware #21) --------------------------------


def _register_papers3(app: Flask, client, device_id: str) -> str:
    """Register the way firmware before 1.63.0 did: the 960x540 buffer,
    no rotation, so the server stores a landscape canvas."""
    _sign_in(client)
    code = _issue_pairing(app)
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": device_id,
                "kind": "m5stack_papers3",
                "panel_w": 960,
                "panel_h": 540,
                "fw_version": "1.62.3",
            }
        ),
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return resp.get_json()["device_token"]


def _panel(app: Flask, device_id: str) -> dict:
    return dict(app.config["DEVICE_REGISTRY"].get(device_id).manifest.get("panel") or {})


def test_papers3_on_old_firmware_keeps_its_canvas(app: Flask) -> None:
    client = app.test_client()
    token = _register_papers3(app, client, "paper_s3")
    assert (_panel(app, "paper_s3")["w"], _panel(app, "paper_s3")["h"]) == (960, 540)
    _post_status(client, "paper_s3", token, {"fw_version": "1.62.3"})
    assert (_panel(app, "paper_s3")["w"], _panel(app, "paper_s3")["h"]) == (960, 540)


def test_papers3_moves_to_portrait_once_it_runs_1_63(app: Flask) -> None:
    client = app.test_client()
    token = _register_papers3(app, client, "paper_s3")
    _post_status(client, "paper_s3", token, {"fw_version": "1.63.0"})
    panel = _panel(app, "paper_s3")
    assert (panel["w"], panel["h"], panel["orientation"]) == (540, 960, "portrait")
    assert (panel["native_w"], panel["native_h"]) == (960, 540)
    device = app.config["DEVICE_REGISTRY"].get("paper_s3")
    assert json.loads(device.path.read_text(encoding="utf-8"))["papers3_portrait_healed"] is True


def test_papers3_heal_runs_once_so_a_later_landscape_choice_sticks(app: Flask) -> None:
    from app.device_service import heal_papers3_portrait

    client = app.test_client()
    token = _register_papers3(app, client, "paper_s3")
    _post_status(client, "paper_s3", token, {"fw_version": "1.63.1"})
    # The owner turns it back to landscape on the device page.
    device = app.config["DEVICE_REGISTRY"].get("paper_s3")
    raw = json.loads(device.path.read_text(encoding="utf-8"))
    raw["panel"].update({"w": 960, "h": 540, "orientation": "landscape"})
    device.path.write_text(json.dumps(raw), encoding="utf-8")
    device.manifest["panel"].update({"w": 960, "h": 540, "orientation": "landscape"})
    assert raw["papers3_portrait_healed"] is True
    assert not heal_papers3_portrait(
        devices=app.config["DEVICE_REGISTRY"],
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=device.path.parent.parent,
        instance_id="paper_s3",
        fw_version="1.64.0",
    )


@pytest.mark.parametrize("fw", ["1.65.0", "1.66.2"])
def test_papers3_heal_leaves_firmware_with_framebuffer_touch_alone(app: Flask, fw: str) -> None:
    # 1.65.0 maps touch for any orientation, so a landscape PaperS3 stays
    # landscape: moving it would only override the owner (firmware #21).
    client = app.test_client()
    token = _register_papers3(app, client, "paper_s3")
    _post_status(client, "paper_s3", token, {"fw_version": fw})
    assert (_panel(app, "paper_s3")["w"], _panel(app, "paper_s3")["h"]) == (960, 540)


@pytest.mark.parametrize("fw", ["", "99.0.0-bench", "1.63.0-3-gabc", None])
def test_papers3_heal_ignores_unparseable_versions(app: Flask, fw: Any) -> None:
    client = app.test_client()
    token = _register_papers3(app, client, "paper_s3")
    _post_status(client, "paper_s3", token, {"fw_version": fw} if fw is not None else {})
    assert (_panel(app, "paper_s3")["w"], _panel(app, "paper_s3")["h"]) == (960, 540)


def test_other_kinds_are_never_touched(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "esp_any")
    before = _panel(app, "esp_any")
    _post_status(client, "esp_any", token, {"fw_version": "1.63.0"})
    assert _panel(app, "esp_any") == before


def test_a_button_frame_request_marks_the_wake_for_smart_sync(app: Flask) -> None:
    """Stock firmware reports a press as ``GET /frame?button=…`` before the wake's
    heartbeat. The route stamps telemetry so that wake is not scored against the
    sleep timer; a plain timer-wake frame request leaves the stamp alone."""
    client = app.test_client()
    _sign_in(client)
    code = _issue_pairing(app)
    resp = _register_via_api(client, code=code, device_id="bedroom_pico")
    headers = {"Authorization": f"Bearer {resp.get_json()['device_token']}"}
    telemetry = app.config["DEVICE_TELEMETRY"]

    status = client.post(
        "/api/v1/device/bedroom_pico/status", json={"next_sleep_s": 3600}, headers=headers
    )
    assert status.status_code == 200
    client.get("/api/v1/device/bedroom_pico/frame", headers=headers)
    assert telemetry.get("bedroom_pico").button_wake_at is None

    before = time.time()
    client.get(
        "/api/v1/device/bedroom_pico/frame?button=refresh&button_event_id=3", headers=headers
    )
    stamped = telemetry.get("bedroom_pico").button_wake_at
    assert stamped is not None and before <= stamped <= time.time()


_USB = "/settings/devices/usb"
_BOARD = {"kind": "seeed_reterminal_e1002", "mac": "02:11:22:bb:cc:ee"}


def _usb_register(client, code, **fields):
    return client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={
            **_BOARD,
            "device_id": "reTerminal_E1002_bbccee",
            "panel_w": 800,
            "panel_h": 480,
            **fields,
        },
    )


@pytest.mark.parametrize("welcome,success", [(True, True), (True, False), (False, True)])
def test_usb_first_wake(app, monkeypatch, welcome, success):
    from types import SimpleNamespace

    client = app.test_client()
    _sign_in(client)
    app.config["BASE_URL_FN"] = lambda: "http://192.168.1.22:8765"
    html = client.get(_USB + "?from=onboarding", follow_redirects=True).get_data(as_text=True)
    assert "192.168.1.22:8765" in html and "onboarding/agent" in html
    calls = []

    def send(page_id, *, device_ids):
        calls.append((page_id, device_ids))
        if not success:
            raise RuntimeError("render failure")
        return SimpleNamespace(status="sent", composition_digest="a" * 64)

    monkeypatch.setattr(app.config["PUSH_MANAGER"], "push", send)
    issued = client.post(_USB + "/pair", json={**_BOARD, "welcome": welcome})
    assert issued.status_code == 200, issued.json
    assert issued.cache_control.no_store
    code = issued.json["code"]
    ticket = issued.json["ticket"]

    def status():
        response = client.post(_USB + "/status", json={"ticket": ticket})
        assert response.status_code == 200
        assert "code" not in response.json and "ticket" not in response.json
        return response.json

    assert not status()["registered"]
    assert not app.config["PAIRING_STORE"].list_pending()
    assert _usb_register(client, code, mac="021122bbccef").status_code == 403
    assert _usb_register(client, code, kind="esp32_client").status_code == 403
    response = _usb_register(client, code, mac="021122BBCCEE")
    assert response.status_code == 201, response.json
    assert status()["registered"] and not status()["connected"]
    assert _usb_register(client, code).status_code == 403
    assert client.post(_USB + "/pair", json=_BOARD).status_code == 409
    device = response.json["device_id"]
    url = f"/api/v1/device/{device}/frame"
    assert client.get(url).status_code == 401
    assert not calls
    for _ in range(2):
        assert (
            client.get(
                url, headers={"Authorization": "Bearer " + response.json["device_token"]}
            ).status_code
            == 204
        )
    state = status()
    assert state["connected"] and state["display"]
    assert state["frame"] == ("off" if not welcome else "sent" if success else "failed")
    assert len(calls) == int(welcome)
    if welcome:
        page_id, targets = calls[0]
        assert targets == {device}
        assert page_id in state["dashboard"]
        page = app.config["PAGE_STORE"].get(page_id)
        assert page.device_ids == [device] and any(
            cell.plugin == "date_scenic" for cell in page.cells
        )
    else:
        assert state["dashboard"] is None


def test_usb_setup_guardrails(app):
    client = app.test_client()
    _sign_in(client)
    other = app.test_client()
    assert other.post(_USB + "/pair", json=_BOARD).status_code in (302, 401, 403)
    for body in [
        {**_BOARD, "kind": "pico_bin_client"},
        {**_BOARD, "mac": "00:00:00:00:00:00"},
        {},
        None,
    ]:
        assert client.post(_USB + "/pair", json=body).status_code in (400, 422)
    pair = client.post(_USB + "/pair", json=_BOARD).json
    newer = client.post(_USB + "/pair", json=_BOARD).json
    assert client.post(_USB + "/status", json={"ticket": pair["ticket"]}).status_code == 410
    assert _usb_register(client, pair["code"]).status_code == 403
    assert (
        client.post(_USB + "/status", json={"ticket": newer["ticket"], "cancel": True}).status_code
        == 410
    )
    assert _usb_register(client, newer["code"]).status_code == 403
    pair = client.post(_USB + "/pair", json=_BOARD).json
    assert (
        _register_via_api(client, code=_issue_pairing(app), device_id="kitchen").status_code == 201
    )
    assert _usb_register(client, pair["code"], device_id="kitchen").status_code == 409
    assert (
        client.post(_USB + "/status", json={"ticket": pair["ticket"]}).json["frame"] == "conflict"
    )


_CONTINUE = "/api/v1/usb/continue"
_LAN = "http://192.168.1.23:8765"


def test_usb_link_pairs_one_display_without_sharing_admin_session(app):
    admin = app.test_client()
    _sign_in(admin)
    guest = app.test_client()
    assert guest.post(_USB + "/link", json={"server": _LAN}).status_code in (302, 401, 403)
    for server in (
        "http://a b",
        "http://user@host",
        _LAN + "/other",
        "ftp://host",
        "http://host:99999",
        None,
    ):
        assert admin.post(_USB + "/link", json={"server": server}).status_code == 400
    landing = guest.get(_CONTINUE)
    assert landing.status_code == 200 and landing.cache_control.no_store
    issued = admin.post(_USB + "/link", json={"server": _LAN, "welcome": False})
    assert issued.cache_control.no_store and issued.json["path"] == _CONTINUE
    ticket = {"ticket": issued.json["ticket"]}
    assert guest.post(_USB + "/status", json=ticket).status_code in (302, 401, 403)

    def progress():
        return admin.post(_USB + "/status", json=ticket).json

    assert progress()["frame"] == "link"
    claim = {"key": issued.json["token"], "action": "claim"}
    assert (
        guest.post(_CONTINUE, json=claim, headers={"Origin": "https://elsewhere.test"}).status_code
        == 403
    )
    assert guest.post(_CONTINUE, json={**claim, "action": "pair", **_BOARD}).status_code == 410
    result = guest.post(_CONTINUE, json=claim)
    assert result.cache_control.no_store
    assert set(result.json) == {"grant", "server"} and result.json["server"] == _LAN
    assert progress()["frame"] == "claimed"
    assert guest.post(_CONTINUE, json=claim).status_code == 410
    pair = {"action": "pair", "key": result.json["grant"], "welcome": True, **_BOARD}
    assert guest.post(_CONTINUE, json={**pair, "kind": "missing"}).status_code == 422
    paired = guest.post(_CONTINUE, json=pair)
    assert set(paired.json) == {"name", "code"}
    assert guest.post(_CONTINUE, json=pair).status_code == 410
    assert progress()["mac"] == "021122bbccee"
    assert _usb_register(guest, paired.json["code"], kind="esp32_client").status_code == 403
    assert _usb_register(guest, paired.json["code"]).status_code == 201
    assert progress()["registered"] and progress()["frame"] == "off"


def test_usb_link_ingress_and_cancellation(app):
    client = app.test_client()
    _sign_in(client)
    app.config["BASE_URL_FN"] = lambda: _LAN
    for claimed in (True, False):
        link = client.post(
            _USB + "/link",
            json={"server": "http://board.local"},
            environ_overrides={"SCRIPT_NAME": "/api/hassio_ingress/private"},
        ).json
        assert link["path"] == _LAN + _CONTINUE
        key = link["token"]
        if claimed:
            key = client.post(_CONTINUE, json={"key": key, "action": "claim"}).json["grant"]
        assert (
            client.post(
                _USB + "/status", json={"ticket": link["ticket"], "cancel": True}
            ).status_code
            == 410
        )
        assert (
            client.post(
                _CONTINUE, json={"key": key, "action": "pair" if claimed else "claim", **_BOARD}
            ).status_code
            == 410
        )
