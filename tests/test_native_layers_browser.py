"""A page drawn freely, in a live Chromium: its parts are listed under Layers
by what they are, a click on the stage passes through a tap area to what is
drawn under it, and a picture picked there has a picture's own settings."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from flask import Flask

from app import native_routes
from tests.test_native_routes import _register
from tests.test_native_routes import app as app
from tests.test_native_share_browser import _EXE, _HAS_CHROMIUM, _Ha

pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")

SCENE: dict[str, Any] = {
    "scene": 0,
    "pad": 0,
    "pages": [
        {
            "id": "view",
            "root": {
                "type": "box",
                "fill": "#000000",
                "children": [
                    {
                        "type": "image",
                        "bind": "live_drive",
                        "frame": False,
                        "live": 15,
                        "x": 0,
                        "y": 0,
                        "w": "100%",
                        "h": "100%",
                    },
                    {"type": "box", "x": 0, "y": 0, "w": "100%", "h": "100%", "opens": "home"},
                ],
            },
        },
        {"id": "home", "root": {"type": "grid", "cols": 2, "rows": 2, "children": []}},
    ],
    "data": {},
    "sources": {"live_drive": {"picture": {"ha": "camera.drive"}}},
    "actions": {},
}


@pytest.fixture
def live(app: Flask, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Any]]:
    from werkzeug.serving import make_server

    monkeypatch.setattr(native_routes, "_ha_module", lambda _app: _Ha)
    client = app.test_client()
    _register(app, client)
    assert client.put("/devices/native/sticky/scene.json", json=SCENE).status_code == 200
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", client
    finally:
        server.shutdown()
        thread.join(timeout=10)


def test_a_camera_under_a_tap_area_is_picked_and_set(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=_EXE)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.goto(base + "/login")
        page.fill('input[type="password"]', "abcdefgh")
        page.keyboard.press("Enter")
        page.wait_for_load_state("networkidle")
        page.goto(f"{base}/devices/native/sticky")
        page.wait_for_function("document.querySelector('[data-ne-device]')?.textContent")
        page.wait_for_function("document.querySelector('[data-ne-overlay]')?.clientWidth > 0")
        page.wait_for_timeout(500)

        # A click in the middle of the stage lands on the tap area, which
        # cannot be seen: the camera under it is what is picked.
        box = page.locator("[data-ne-overlay]").bounding_box()
        assert box is not None
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

        # The parts are listed, by what they are, and the list is in view.
        rows = page.locator(".ne-tree button")
        expect(rows).to_have_count(2)
        expect(rows.nth(0)).to_have_text("Picture · Drive")
        expect(rows.nth(1)).to_have_text("Tap area · opens home")
        expect(rows.nth(0)).to_have_attribute("aria-current", "true")
        expect(page.locator(".ne-tree")).to_be_visible()

        # The picture has its own settings: what it shows, and how it plays.
        inspector = page.locator("[data-ne-inspector]")
        expect(inspector.get_by_text("camera.drive")).to_be_visible()
        video = inspector.locator("label", has_text="Video").locator("select")
        video.select_option("low")
        page.locator("[data-ne-save]").click()
        page.wait_for_timeout(600)
        saved = json.loads(client.get("/devices/native/sticky/scene.json").data)
        assert saved["pages"][0]["root"]["children"][0]["quality"] == "low"

        # The tap area is reached from the list, and says where it leads.
        page.locator(".ne-tree button").nth(1).click()
        opens = inspector.locator("label", has_text="A tap opens").locator("select")
        expect(opens).to_have_value("home")
        browser.close()
