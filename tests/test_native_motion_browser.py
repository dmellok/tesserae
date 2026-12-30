"""A control panel seen over time, drawn by the real renderer in a real Chromium:
blink, drift, spin, motion and roll each move between frames, and what stands
still is not outlined. A single frame is the picture it always was."""

from __future__ import annotations

import io
import json
import threading
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest
from flask import Flask
from PIL import Image

from app import native_motion
from tests.test_native_routes import _register
from tests.test_native_routes import app as app
from tests.test_native_share_browser import _HAS_CHROMIUM

pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")

# Each moving part in a box of its own, far enough apart that their outlines
# cannot join, and one that stands still.
PARTS: dict[str, tuple[int, int, int, int]] = {
    "blink": (40, 50, 80, 80),
    "drift": (200, 50, 140, 60),
    "spin": (420, 40, 120, 120),
    "pulse": (600, 50, 90, 90),
    "roll": (20, 270, 300, 44),
    "still": (420, 300, 120, 120),
}

SCENE: dict[str, Any] = {
    "scene": 0,
    "pad": 0,
    "dots": False,
    "pages": [
        {
            "id": "moves",
            "root": {
                "type": "box",
                "fill": "#101418",
                "children": [
                    {
                        "type": "box",
                        "x": 40,
                        "y": 50,
                        "w": 80,
                        "h": 80,
                        "fill": "#FF3030",
                        "blink": {"period": 1000, "on": 500},
                    },
                    {
                        "type": "box",
                        "x": 200,
                        "y": 50,
                        "w": 60,
                        "h": 60,
                        "fill": "#30A0FF",
                        "drift": {"x": 80, "period": 2000},
                    },
                    {
                        "type": "line",
                        "x": 420,
                        "y": 40,
                        "w": 120,
                        "h": 120,
                        "points": [[60, 10], [60, 110]],
                        "width": 8,
                        "color": "#40FF80",
                        "spin": {"bind": "always", "period": 2000, "origin": [60, 60]},
                    },
                    {
                        "type": "icon",
                        "icon": "heart",
                        "size": 72,
                        "x": 600,
                        "y": 50,
                        "w": 90,
                        "h": 90,
                        "motion": "pulse",
                    },
                    {
                        "type": "text",
                        "roll": True,
                        "style": "title",
                        "x": 20,
                        "y": 270,
                        "w": 300,
                        "h": 44,
                        "text": "A long line of text that does not fit and so it rolls round and round",
                    },
                    {"type": "box", "x": 420, "y": 300, "w": 120, "h": 120, "fill": "#808080"},
                ],
            },
        }
    ],
    "data": {"always": True},
}


@pytest.fixture
def base(app: Flask) -> Iterator[str]:
    from werkzeug.serving import make_server

    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    url = f"http://127.0.0.1:{server.server_port}"
    app.config["BASE_URL_FN"] = lambda: url
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url
    finally:
        server.shutdown()
        thread.join(timeout=10)


def _preview(base: str, **ask: Any) -> tuple[bytes, Any]:
    body = json.dumps({"scene": SCENE, "glass": "lcd", **ask}).encode()
    req = urllib.request.Request(
        f"{base}/api/mcp/native/sticky/preview.png",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read(), r.headers


def _inside(region: list[int], part: tuple[int, int, int, int]) -> bool:
    x, y, w, h = region
    px, py, pw, ph = part
    return x < px + pw and px < x + w and y < py + ph and py < y + h


def test_every_kind_of_motion_moves_and_what_is_still_does_not(base: str) -> None:
    png, headers = _preview(base, frames=4, span_ms=2000, mark=False)
    regions = json.loads(headers["X-Motion-Regions"])
    for name, part in PARTS.items():
        hit = any(_inside(r, part) for r in regions)
        assert hit is (name != "still"), (name, regions)
    sheet = Image.open(io.BytesIO(png))
    assert sheet.format == "PNG" and sheet.width <= native_motion.SHEET_MAX_W

    # The frames themselves differ where each part is.
    gif, _ = _preview(base, frames=4, span_ms=2000, animated=True)
    anim = Image.open(io.BytesIO(gif))
    frames = []
    for i in range(anim.n_frames):
        anim.seek(i)
        frames.append(anim.convert("RGB"))
    for name, (x, y, w, h) in PARTS.items():
        crops = {f.crop((x, y, x + w, y + h)).tobytes() for f in frames}
        assert (len(crops) > 1) is (name != "still"), name


def test_one_frame_is_still_the_picture_it_was(base: str) -> None:
    plain, headers = _preview(base)
    again, _ = _preview(base, frames=1)
    assert plain == again
    assert "X-Motion-Regions" not in headers
    assert Image.open(io.BytesIO(plain)).size == (800, 480)


def test_e1003_grayscale_preview(base: str, app: Flask) -> None:
    """Render through the MCP endpoint at the panel's physical resolution."""
    from tests.test_native_gray16 import example, use_e1003

    use_e1003(app)
    for glass, levels in ((None, 16), ("ink16", 16), ("ink4", 4), ("ink2", 2)):
        png, _ = _preview(base, scene=example("gray16-diagnostic"), glass=glass)
        image = Image.open(io.BytesIO(png)).convert("RGB")
        assert image.size == (1872, 1404)
        colors = image.getcolors(16)
        assert colors is not None
        assert {rgb for _, rgb in colors} == {(i * 255 // (levels - 1),) * 3 for i in range(levels)}
        row = image.crop((0, 20, 1872, 21)).convert("L").tobytes()
        assert row == b"".join(
            bytes([((i * (levels - 1) + 7) // 15) * 255 // (levels - 1)]) * 117 for i in range(16)
        )
