"""The control panel editor in a live Chromium. The page's layers are listed
all the time, the part in front first; a click on the stage passes through a
tap area to what is drawn under it; every part has the same sections in the
inspector, wherever it stands; a tap is chosen from a list; Simple keeps the
workings out of sight and Expert shows them; and a page can be begun from a
template."""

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


def _open(p: Any, base: str) -> Any:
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
    return page


def _saved(page: Any, client: Any) -> dict[str, Any]:
    page.locator("[data-ne-save]").click()
    page.wait_for_timeout(600)
    got: dict[str, Any] = json.loads(client.get("/devices/native/sticky/scene.json").data)
    return got


def test_a_camera_under_a_tap_area_is_picked_and_set(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)

        # The layers are there before anything is picked, the part in front
        # first, each by what it is.
        rows = page.locator(".ne-layer-main")
        expect(rows).to_have_count(2)
        expect(rows.nth(0)).to_have_text("Tap area · opens Home")
        expect(rows.nth(1)).to_have_text("Camera · Drive")
        expect(page.locator(".ne-tree")).to_be_visible()

        # A click in the middle of the stage lands on the tap area, which
        # cannot be seen: the camera under it is what is picked.
        box = page.locator("[data-ne-overlay]").bounding_box()
        assert box is not None
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        expect(page.locator(".ne-layer[aria-current=true] .ne-layer-main")).to_have_text(
            "Camera · Drive"
        )

        # The picture has its own settings: what it shows, and how it plays.
        inspector = page.locator("[data-ne-inspector]")
        expect(inspector.get_by_text("camera.drive")).to_be_visible()
        video = inspector.locator("label", has_text="Video").locator("select")
        video.select_option("low")
        saved = _saved(page, client)
        assert saved["pages"][0]["root"]["children"][0]["quality"] == "low"

        # The tap area is reached from the list, and what a tap does is chosen
        # from a list: nothing, or a page by its name.
        rows.nth(0).click()
        tap = inspector.locator("label", has_text="A tap").first.locator("select")
        expect(tap).to_have_value("opens")
        which = inspector.locator("label", has_text="Which page").locator("select")
        expect(which).to_have_value("home")
        expect(which.locator("option")).to_have_text(["Home"])
        page.context.browser.close()


def test_simple_keeps_the_workings_out_of_sight(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, _client = live
    with sync_playwright() as p:
        page = _open(p, base)
        page.locator(".ne-layer-main").nth(1).click()
        inspector = page.locator("[data-ne-inspector]")
        # Simple, as the editor opens: no places in pixels, no JSON.
        expect(page.locator("[data-ne-mode=simple]")).to_have_attribute("aria-pressed", "true")
        expect(inspector.get_by_text("Advanced")).to_be_hidden()
        expect(inspector.locator("label", has_text="X").first).to_be_hidden()
        expect(inspector.get_by_role("button", name="Fill the page")).to_be_visible()
        # Expert shows them, and the choice is kept for the next visit.
        page.locator("[data-ne-mode=expert]").click()
        expect(inspector.get_by_text("Advanced")).to_be_visible()
        expect(inspector.locator("[aria-label='This part as JSON']")).to_be_visible()
        page.reload()
        page.wait_for_function("document.querySelector('[data-ne-overlay]')?.clientWidth > 0")
        expect(page.locator("[data-ne-mode=expert]")).to_have_attribute("aria-pressed", "true")
        # The screen's settings are a step from the layers, and a step back.
        page.locator("[data-ne-setup-open]").click()
        expect(page.locator("[data-ne-wake]")).to_be_visible()
        expect(page.locator(".ne-tree")).to_be_hidden()
        page.locator("[data-pane=setup] [data-ne-pane-back]").click()
        expect(page.locator(".ne-tree")).to_be_visible()
        page.context.browser.close()


def test_a_part_is_hidden_while_working_and_put_in_another_order(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        rows = page.locator(".ne-layer[data-path]")
        # Out of sight in the editor only: what is saved still has it.
        rows.nth(0).locator(".ne-layer-eye").click()
        expect(rows.nth(0)).to_have_attribute("data-off", "1")
        assert len(_saved(page, client)["pages"][0]["root"]["children"]) == 2
        # Sent back from the inspector, the tap area is under the camera.
        rows.nth(0).locator(".ne-layer-main").click()
        page.locator("[data-ne-inspector]").get_by_role("button", name="Back").click()
        expect(page.locator(".ne-layer-main").nth(0)).to_have_text("Camera · Drive")
        kinds = [n["type"] for n in _saved(page, client)["pages"][0]["root"]["children"]]
        assert kinds == ["box", "image"]
        page.context.browser.close()


def test_a_camera_wall_is_begun_from_a_template(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        page.locator(".ne-page-add").click()
        page.locator("[data-ne-dialog-list] button", has_text="Camera wall").click()
        # The wall is the page now open, with the one camera the house has.
        expect(page.locator(".ne-layer-main")).to_have_text(["Picture · Drive"])
        saved = _saved(page, client)
        wall = next(pg for pg in saved["pages"] if pg["id"] == "cameras")
        tile = wall["root"]["children"][0]
        view = next(pg for pg in saved["pages"] if pg["id"] == tile["opens"])
        # A tap on the tile opens the camera's own page, playing on the whole
        # glass, and a tap there comes back to the wall.
        assert view["hidden"] is True and view["title"] == "Drive"
        picture, back = view["root"]["children"]
        assert picture["live"] is True and picture["w"] == "100%"
        assert saved["sources"][picture["bind"]] == {"picture": {"ha": "camera.drive"}}
        assert back["opens"] == "cameras"
        # A tile has the same sections as any other part.
        page.locator(".ne-layer-main").first.click()
        heads = page.locator("[data-ne-inspector] .isec-h:visible > span")
        expect(heads).to_have_text(["Shows", "Looks", "Show when", "Touch", "Place"])
        page.context.browser.close()


def test_a_tile_keeps_its_settings_on_a_freed_page_and_a_box_is_given_a_tap(
    live: tuple[str, Any],
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        page.locator("[data-ne-mode=expert]").click()
        # A light on the grid page, and the page then arranged freely.
        page.locator(".ne-page", has_text="Home").click()
        page.locator("[data-ne-add-open]").click()
        page.locator("[data-ne-ha-add]").click()
        page.locator(".ne-ha-row", has_text="Kitchen").first.click()
        expect(page.locator(".ne-layer-main")).to_have_text(["Light · Kitchen"])
        page.locator(".ne-layer-top").click()
        inspector = page.locator("[data-ne-inspector]")
        inspector.get_by_role("button", name="Arrange this page freely").click()
        page.locator(".ne-layer-main").first.click()
        # The tile is still a light: what it shows, its kinds, its touch.
        expect(inspector.get_by_text("light.kitchen")).to_be_visible()
        expect(inspector.locator(".isec-h:visible > span")).to_have_text(
            ["Shows", "Show it as", "Looks", "Show when", "Touch", "Place", "Advanced"]
        )
        # A box drawn by hand is told what a tap on it does, from the house.
        page.locator(".ne-layer-top").click()
        inspector.locator(".ne-adders button", has_text="Box").click()
        tap = inspector.locator("label", has_text="A tap").first.locator("select")
        tap.select_option("action")
        page.locator(".ne-ha-row", has_text="Porch").first.click()
        expect(inspector.get_by_text("Toggle · Porch")).to_be_visible()
        saved = _saved(page, client)
        home = next(pg for pg in saved["pages"] if pg["id"] == "home")
        box = home["root"]["children"][-1]
        assert saved["actions"][box["action"]] == {
            "ha": "homeassistant.toggle",
            "entity_id": "light.porch",
        }
        page.context.browser.close()


def test_a_camera_that_plays_is_a_still_until_the_page_is_tried(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Played, each frame is the whole picture in raw pixels: while the page is
    arranged the editor asks for it once and keeps it, where it used to ask
    again as each one came. Try it plays it."""
    from playwright.sync_api import sync_playwright

    from app import native_pictures

    monkeypatch.setattr(native_pictures, "picture_word", lambda _app, _source: "w")
    monkeypatch.setattr(
        native_pictures,
        "picture_bytes",
        lambda _app, _source, w, h, _inks, _dir: bytes(
            w * h * 2
        ),  # a lit glass takes two bytes a pixel
    )
    base, client = live
    with sync_playwright() as p:
        asked: list[str] = []
        browser = p.chromium.launch(executable_path=_EXE)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.on("request", lambda r: asked.append(r.url) if "/picture" in r.url else None)
        page.goto(base + "/login")
        page.fill('input[type="password"]', "abcdefgh")
        page.keyboard.press("Enter")
        page.wait_for_load_state("networkidle")
        page.goto(f"{base}/devices/native/sticky")
        page.wait_for_function("document.querySelector('[data-ne-overlay]')?.clientWidth > 0")
        # A camera plays on a lit screen only, so the preview is made one.
        page.locator("[data-ne-glass]").select_option("0")
        page.wait_for_timeout(3000)
        assert 1 <= len(asked) <= 4, len(asked)
        # Try it is the page as the screen has it: there the camera plays.
        before = len(asked)
        page.locator("label:has([data-ne-try])").click()
        page.wait_for_timeout(2000)
        assert len(asked) - before >= 6, len(asked) - before
        # And is a still again once the page is back to being arranged.
        page.locator("label:has([data-ne-try])").click()
        page.wait_for_timeout(500)
        before = len(asked)
        page.wait_for_timeout(2000)
        assert len(asked) - before <= 2, len(asked) - before
        # What is saved still plays: only the editor's own preview is a still.
        saved = _saved(page, client)
        assert saved["pages"][0]["root"]["children"][0]["live"] == 15
        browser.close()
