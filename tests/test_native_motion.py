"""A native scene over time (app/native_motion.py), and the preview route's
motion, warning and patch answers (app/mcp_api.py) with the browser stood in for."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from flask import Flask
from PIL import Image, ImageDraw

from app import native_motion, native_routes
from tests.test_native_routes import SCENE, _register
from tests.test_native_routes import app as app

W, H = 80, 48


def _frame(x: int) -> Image.Image:
    """A dark glass with a still square and one that has moved to `x`."""
    im = Image.new("RGB", (W, H), (0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle((60, 30, 70, 40), fill=(128, 128, 128))
    d.rectangle((x, 4, x + 7, 11), fill=(255, 0, 0))
    return im


def _grid(frames: list[Image.Image]) -> bytes:
    cols = native_motion.grid_cols(len(frames))
    rows = -(-len(frames) // cols)
    shot = Image.new("RGB", (W * cols, H * rows))
    for i, f in enumerate(frames):
        shot.paste(f, ((i % cols) * W, (i // cols) * H))
    out = io.BytesIO()
    shot.save(out, format="PNG")
    return out.getvalue()


def test_frames_are_spread_evenly_over_the_span() -> None:
    assert native_motion.frame_times(1, 2000) == [0]
    assert native_motion.frame_times(4, 2000) == [0, 667, 1333, 2000]
    assert native_motion.grid_cols(4) == 2 and native_motion.grid_cols(12) == 4


def test_the_grid_is_cut_back_into_its_frames() -> None:
    frames = [_frame(x) for x in (0, 10, 20, 30, 40)]
    back = native_motion.split_grid(_grid(frames), W, H, 5)
    assert [list(f.getdata()) for f in back] == [list(f.getdata()) for f in frames]


def test_only_what_moved_is_outlined() -> None:
    regions = native_motion.moving_regions([_frame(x) for x in (0, 10, 20)])
    assert regions == [(0, 0, 32, 16)]
    assert native_motion.moving_regions([_frame(5), _frame(5)]) == []


def test_the_sheet_labels_each_frame_and_the_gif_plays_them() -> None:
    frames = [_frame(x) for x in (0, 20, 40, 60)]
    times = native_motion.frame_times(4, 900)
    sheet = Image.open(io.BytesIO(native_motion.contact_sheet(frames, times, [(0, 0, 8, 8)])))
    assert sheet.width > 2 * W and sheet.height > 2 * H
    gif = Image.open(io.BytesIO(native_motion.animation(frames, times)))
    assert gif.format == "GIF" and gif.n_frames == 4
    assert gif.info["duration"] == 300


# -- the route, with the browser stood in for ------------------------------------


@pytest.fixture
def client(app: Flask, monkeypatch: pytest.MonkeyPatch) -> Any:
    c = app.test_client()
    _register(app, c)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    asked: dict[str, Any] = {}

    def fake_render(
        _app: Any, device: Any, scene: Any, *, page: int = 0, glass: Any = None, times: Any = None
    ) -> bytes:
        asked.update(page=page, glass=glass, times=times)
        w, h = native_routes.preview_size(device, scene)
        frames = [Image.new("RGB", (w, h), (i * 40, 0, 0)) for i in range(len(times or [0]))]
        if not times:
            out = io.BytesIO()
            frames[0].save(out, format="PNG")
            return out.getvalue()
        cols = native_motion.grid_cols(len(times))
        shot = Image.new("RGB", (w * cols, h * -(-len(times) // cols)))
        for i, f in enumerate(frames):
            shot.paste(f, ((i % cols) * w, (i // cols) * h))
        out = io.BytesIO()
        shot.save(out, format="PNG")
        return out.getvalue()

    monkeypatch.setattr(native_routes, "render_preview", fake_render)
    c.asked = asked
    return c


def test_one_frame_is_the_picture_it_always_was(client: Any) -> None:
    r = client.post("/api/mcp/native/sticky/preview.png", json={"scene": SCENE})
    assert r.status_code == 200 and r.mimetype == "image/png"
    assert client.asked["times"] is None
    assert Image.open(io.BytesIO(r.data)).size == (800, 480)
    assert "X-Motion-Regions" not in r.headers and "X-Scene-Warnings" not in r.headers


def test_frames_make_a_sheet_or_a_gif(client: Any) -> None:
    r = client.post("/api/mcp/native/sticky/preview.png", json={"scene": SCENE, "frames": 4})
    assert r.status_code == 200 and r.mimetype == "image/png"
    assert client.asked["times"] == [0, 667, 1333, 2000]
    assert json.loads(r.headers["X-Motion-Regions"]) == [[0, 0, 800, 480]]
    g = client.post(
        "/api/mcp/native/sticky/preview.png",
        json={"scene": SCENE, "frames": 3, "span_ms": 1000, "animated": True},
    )
    assert g.mimetype == "image/gif"
    assert client.asked["times"] == [0, 500, 1000]


@pytest.mark.parametrize(
    ("ask", "said"),
    [
        ({"frames": 13}, '"frames" is 1 to 12, not 13'),
        ({"frames": -2}, '"frames" is 1 to 12, not -2'),
        ({"frames": 3, "span_ms": 10001}, '"span_ms" is 1 to 10000, not 10001'),
        ({"frames": "many"}, '"frames" and "span_ms" are whole numbers'),
    ],
)
def test_the_limits_are_said_plainly(client: Any, ask: dict[str, Any], said: str) -> None:
    r = client.post("/api/mcp/native/sticky/preview.png", json={"scene": SCENE, **ask})
    assert r.status_code == 422
    assert r.get_json()["error"] == said


def test_warnings_ride_on_the_preview_and_the_save(client: Any) -> None:
    bad = {**SCENE, "pages": [{"id": "home", "root": {"type": "icon", "icon": "speeker"}}]}
    r = client.post("/api/mcp/native/sticky/preview.png", json={"scene": bad})
    assert r.status_code == 200
    assert r.headers["X-Scene-Warning-Count"] == "1"
    assert json.loads(r.headers["X-Scene-Warnings"])[0].startswith(
        'page[0] "home" > icon: unknown icon "speeker"'
    )
    saved = client.put("/api/mcp/native/sticky/scene", json={"scene": bad})
    assert saved.status_code == 200
    assert saved.get_json()["warnings"][0].startswith('page[0] "home" > icon: unknown icon')
    # Saved all the same.
    assert client.get("/api/mcp/native/sticky/scene").get_json()["scene"] == bad
    clean = client.put("/api/mcp/native/sticky/scene", json={"scene": SCENE})
    assert clean.get_json()["warnings"] == []


def test_a_patch_changes_one_node_or_one_page_and_nothing_else(client: Any) -> None:
    scene = {
        **SCENE,
        "pages": [
            {
                "id": "home",
                "title": "Home",
                "root": {
                    "type": "col",
                    "children": [
                        {
                            "type": "toggle",
                            "id": "lamp",
                            "bind": "lamp",
                            "action": "lamp.toggle",
                            "label": "Lamp",
                        },
                        {"type": "text", "id": "note", "bind": "note"},
                    ],
                },
            },
            {"id": "two", "title": "Two", "root": {"type": "space"}},
        ],
    }
    client.put("/api/mcp/native/sticky/scene", json={"scene": scene})
    r = client.patch(
        "/api/mcp/native/sticky/scene",
        json={"node_id": "lamp", "merge": {"label": "Hall", "action": None}},
    )
    body = r.get_json()
    assert r.status_code == 200 and body["ok"] is True
    assert body["patched"] == 'page[0] "Home" > col > toggle[0]'
    after = client.get("/api/mcp/native/sticky/scene").get_json()["scene"]
    assert after["pages"][0]["root"]["children"][0] == {
        "type": "toggle",
        "id": "lamp",
        "bind": "lamp",
        "label": "Hall",
    }
    assert after["pages"][0]["root"]["children"][1] == scene["pages"][0]["root"]["children"][1]
    assert after["pages"][1] == scene["pages"][1] and after["data"] == scene["data"]

    page = client.patch(
        "/api/mcp/native/sticky/scene",
        json={"page": "Two", "replace": {"id": "two", "root": {"type": "icon", "icon": "speeker"}}},
    )
    assert page.get_json()["patched"] == 'page[1] "two"'
    assert page.get_json()["warnings"] == [
        'page[1] "two" > icon: unknown icon "speeker" (did you mean "speaker-x"?)'
    ]


def test_a_patch_that_cannot_land_says_why_and_saves_nothing(client: Any) -> None:
    scene = {
        **SCENE,
        "pages": [
            {
                "id": "home",
                "root": {
                    "type": "col",
                    "children": [{"type": "text", "id": "x"}, {"type": "text", "id": "x"}],
                },
            },
            {"id": "two", "root": {"type": "text", "id": "x"}},
        ],
    }
    client.put("/api/mcp/native/sticky/scene", json={"scene": scene})
    missing = client.patch(
        "/api/mcp/native/sticky/scene", json={"node_id": "nope", "merge": {"text": "a"}}
    )
    assert missing.status_code == 404 and 'no node has "id": "nope"' in missing.get_json()["error"]
    twice = client.patch(
        "/api/mcp/native/sticky/scene", json={"node_id": "x", "merge": {"text": "a"}}
    )
    assert twice.status_code == 409
    assert '"id": "x" is on 3 nodes' in twice.get_json()["error"]
    assert 'give "page" to pick one' in twice.get_json()["error"]
    same_page = client.patch(
        "/api/mcp/native/sticky/scene", json={"page": 0, "node_id": "x", "merge": {"text": "a"}}
    )
    assert same_page.status_code == 409 and same_page.get_json()["error"].endswith(
        "make the ids unique"
    )
    one = client.patch(
        "/api/mcp/native/sticky/scene", json={"page": "two", "node_id": "x", "merge": {"text": "a"}}
    )
    assert one.status_code == 200
    both = client.patch(
        "/api/mcp/native/sticky/scene", json={"page": 0, "replace": {}, "merge": {}}
    )
    assert both.status_code == 422
    no_page = client.patch("/api/mcp/native/sticky/scene", json={"page": 7, "merge": {}})
    assert (
        no_page.status_code == 404
        and 'page[0] "home", page[1] "two"' in no_page.get_json()["error"]
    )
    rootless = client.patch(
        "/api/mcp/native/sticky/scene", json={"page": 1, "merge": {"root": None}}
    )
    assert rootless.status_code == 422
    after = client.get("/api/mcp/native/sticky/scene").get_json()["scene"]
    assert after["pages"][1]["root"] == {"type": "text", "id": "x", "text": "a"}


def test_list_devices_gives_a_native_screen_its_design_size(app: Flask) -> None:
    c = app.test_client()
    _register(app, c)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    c.put("/api/mcp/native/sticky/scene", json={"scene": SCENE, "enabled": True})
    app.config["DEVICE_STATUS"]["sticky"] = {"parsed": {"fw_version": "1.9.2"}}
    sticky = next(d for d in c.get("/api/mcp/devices").get_json()["devices"] if d["id"] == "sticky")
    assert sticky["firmware_version"] == "1.9.2"
    assert sticky["native"]["glass"] == {"w": 800, "h": 480}
    assert sticky["native"]["design"] == {"w": 800, "h": 480}
    assert sticky["native"]["enabled"] is True
    assert native_routes.design_size(1280, 800) == (768, 480)
    assert native_routes.design_size(800, 1280) == (480, 768)
    assert native_routes.design_size(1280, 800, 2) == (384, 240)
