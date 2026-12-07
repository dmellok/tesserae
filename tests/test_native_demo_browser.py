"""Demo in the control panel editor, in a live Chromium: turned on, a click
on the preview presses the real screen, clicks are written into the script,
and the script is played."""

from __future__ import annotations

import os
import queue
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import native_routes
from tests.test_native_routes import SCENE, _parse, _register
from tests.test_native_routes import app as app

_EXE = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
_SHOT = os.environ.get("TESSERAE_DEMO_SHOT") or ""


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(_EXE or p.chromium.executable_path).exists()
    except Exception:
        return False


_HAS_CHROMIUM = _chromium_available()
if not _HAS_CHROMIUM and os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
    raise RuntimeError(
        "Playwright Chromium is required; run playwright install --with-deps chromium"
    )
pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")


@pytest.fixture
def live(app: Flask) -> Iterator[tuple[str, queue.Queue[tuple[str, Any]]]]:
    from werkzeug.serving import make_server

    client = app.test_client()
    _register(app, client)
    assert client.put("/devices/native/sticky/scene.json", json=SCENE).status_code == 200
    # The screen: something listening on the stream, as a connected one is.
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    events = native_routes._events(app, device)
    heard: queue.Queue[tuple[str, Any]] = queue.Queue()

    def listen() -> None:
        for chunk in events:
            if not chunk.startswith(":"):
                heard.put(_parse(chunk))

    threading.Thread(target=listen, daemon=True).start()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", heard
    finally:
        server.shutdown()
        thread.join(timeout=10)


def _touch(heard: queue.Queue[tuple[str, Any]]) -> dict[str, Any]:
    while True:
        event, data = heard.get(timeout=15)
        if event == "touch":
            return dict(data)


def test_the_editor_presses_the_screen(live: tuple[str, queue.Queue[tuple[str, Any]]]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, heard = live
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=_EXE)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 860})
            page.goto(base + "/login")
            page.fill('input[type="password"]', "abcdefgh")
            page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle")
            page.goto(base + "/devices/native/sticky")
            page.wait_for_function("document.querySelector('[data-ne-device]')?.textContent")
            page.click("[data-ne-demo]")
            dialog = page.locator("[data-ne-demo-dialog]")
            expect(dialog).to_be_visible()
            # Off until it is turned on, and then for an hour.
            expect(page.locator("[data-ne-demo-play]")).to_be_disabled()
            page.check("[data-ne-demo-on]")
            expect(page.locator("[data-ne-demo-left]")).to_have_text("on for 60 more minutes")
            expect(page.locator("[data-ne-demo-size]")).to_have_text("800 by 480")

            # A click on the preview presses the screen, and is written down.
            page.check("[data-ne-demo-live]")
            page.check("[data-ne-demo-record]")
            assert page.locator("[data-ne-try]").is_checked()
            box = page.locator("canvas").first.bounding_box()
            assert box is not None
            page.mouse.click(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.5)
            sent = _touch(heard)
            assert sent["mark"] is True and len(sent["touches"]) == 1
            assert (
                abs(sent["touches"][0]["x"] - 200) <= 4 and abs(sent["touches"][0]["y"] - 240) <= 4
            )
            expect(page.locator("[data-ne-demo-said]")).to_have_text("Pressed the screen.")
            script = page.locator("[data-ne-demo-script]")
            expect(script).to_have_value(__import__("re").compile(r"^0\.0 tap \d+ \d+\n$"))

            # The script, played whole, without the ring.
            page.uncheck("[data-ne-demo-live]")
            page.uncheck("[data-ne-demo-mark]")
            script.fill("0.5 tap 100 100\n1.5 swipe 700 240 100 240 0.4\n")
            if _SHOT:
                page.screenshot(path=_SHOT)
            page.click("[data-ne-demo-play]")
            played = _touch(heard)
            assert played["mark"] is False and [t["at"] for t in played["touches"]] == [500, 1500]
            expect(page.locator("[data-ne-demo-said]")).to_have_text(
                "Playing 2 presses over 1.9 s."
            )
            # A slip is said, in the script's own terms.
            script.fill("0 tap 9000 1")
            page.click("[data-ne-demo-play]")
            expect(page.locator("[data-ne-demo-said]")).to_contain_text("off the screen")
            # Off again: the finger is lifted and nothing more can be sent.
            page.uncheck("[data-ne-demo-on]")
            assert _touch(heard) == {"touches": []}
            expect(page.locator("[data-ne-demo-play]")).to_be_disabled()
        finally:
            browser.close()
