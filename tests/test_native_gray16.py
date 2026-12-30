"""The native glass profile follows hardware, including a mono-only partial controller."""

import io
import json
from dataclasses import replace
from typing import Any

from flask import Flask
from PIL import Image

from app import native_pictures, native_routes
from app.device_loader import Device
from app.main import REPO_ROOT
from app.native_lint import scene_warnings
from tests.test_native_routes import _register
from tests.test_native_routes import app as app


def example(name: str) -> dict[str, Any]:
    return json.loads((REPO_ROOT / "examples/native" / f"{name}.json").read_text())


def test_examples_and_hex_validation() -> None:
    for name in ("gray16-diagnostic", "willow-house"):
        doc = example(name)
        assert native_routes.scene_problem(doc) is None
        assert not scene_warnings(doc)
    doc["pages"][0]["root"]["fill"] = "#7788ZZ"
    doc["palette"] = {"card": "#12345"}
    doc["glass"] = "fast"
    doc["pages"][0]["root"]["children"].append(
        {"type": "toggle", "track_style": {"on": {"border": "#XX0"}}}
    )
    warnings = scene_warnings(doc)
    for problem in ("invalid fill", "invalid card", "invalid border", 'unknown "glass"'):
        assert any(problem in warning for warning in warnings)


def test_picture_luma_is_not_autocontrasted_or_quantised() -> None:
    pixels = [(v, v, v) for v in range(256)] + [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    img = Image.new("RGB", (len(pixels), 1))
    img.putdata(pixels)
    out = io.BytesIO()
    img.save(out, "PNG")
    expected = bytes((77 * r + 151 * g + 28 * b) >> 8 for r, g, b in pixels)
    for inks in (4, 16):
        assert native_pictures.to_glass(out.getvalue(), *img.size, inks, cover=False) == expected


def use_e1003(app: Flask) -> Device:
    registry = app.config["DEVICE_REGISTRY"]
    model = "seeed_reterminal_e1003"
    device = replace(registry.get("sticky"), kind_of=model)
    device.manifest.update(touch=True, panel=dict(registry.get(model).panel))
    registry.devices[device.id] = device
    return device


def test_glass_and_mcp_discovery(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    device = use_e1003(app)
    assert native_routes._glass(device) == (1872, 1404, 4)
    got = client.get("/api/mcp/native/sticky/scene").get_json()["capabilities"]
    assert got["grayscale_levels"] == 16 and got["bits_per_pixel"] == 4
    assert got["palette"] == ["#" + f"{i:X}" * 6 for i in range(16)]
    assert "GC16 partial" in got["refresh_modes"]
    assert "ellipse" in got["drawing_primitives"]
    devices = client.get("/api/mcp/devices").get_json()["devices"]
    assert next(d for d in devices if d["id"] == "sticky")["native"]["preview"] == "ink16"
    with app.app_context():
        for gamut, kind in (
            ("mono", 2),
            ("gray_4", 1),
            ("grey_16", 4),
            ("spectra_6", 3),
            ("rgb16", 0),
        ):
            device.manifest["panel"]["gamut"] = gamut
            assert native_routes._glass(device)[2] == kind
        device.manifest["panel"]["gamut"] = "spectra_6"
        assert "grayscale_levels" not in native_routes.display_capabilities(device)
        device.manifest["panel"]["gamut"] = "gray_4"
        native_routes.note_heartbeat(device.id, {"native": 0, "native_grayscale_levels": 2})
        assert native_routes.display_capabilities(device)["bits_per_pixel"] == 1
        native_routes.note_heartbeat(device.id, {"native": 0})
        assert native_routes.display_capabilities(device)["grayscale_levels"] == 4
