"""Canvas editor: locking an element, and deselecting from the space around the canvas."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from app.main import REPO_ROOT, create_app

_EXE = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None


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


@pytest.fixture(scope="module")
def live(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Any]]:
    from werkzeug.serving import make_server

    app = create_app(
        testing=False,
        data_root=tmp_path_factory.mktemp("canvas-lock"),
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    app.config["TESTING"] = True
    app.config["SETTINGS_STORE"].patch_section("app", {"onboarded": True})
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    app.config["SETTINGS_STORE"].patch_section("auth", {"disabled": True})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", client
    finally:
        server.shutdown()
        thread.join(timeout=10)


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=_EXE) if _EXE else p.chromium.launch()
        yield browser
        browser.close()


def _els(client: Any, cid: str) -> dict[str, dict[str, Any]]:
    doc = client.get(f"/pages/canvas/c/{cid}/doc.json").get_json()
    return {e["id"]: e for e in doc["els"]}


@contextmanager
def _editor(live: tuple[str, Any], browser: Any) -> Iterator[tuple[Any, str]]:
    """An editor whose canvas is fully covered by a background element."""
    base, client = live
    cid = client.post("/pages/canvas/new").location.rsplit("/", 1)[-1]
    doc = client.get(f"/pages/canvas/c/{cid}/doc.json").get_json()
    saved = client.post(
        f"/pages/canvas/c/{cid}/save",
        json={
            "els": [
                {"id": "bg", "kind": "rect", "x": 0, "y": 0, "w": doc["w"], "h": doc["h"]},
                {"id": "top", "kind": "rect", "x": 100, "y": 100, "w": 120, "h": 80},
            ]
        },
    )
    assert saved.status_code == 200
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.set_default_timeout(5000)
    try:
        page.goto(f"{base}/pages/canvas/c/{cid}", wait_until="load")
        page.wait_for_selector('.el[data-id="top"]')
        yield page, cid
    finally:
        page.close()


def _drag(page: Any, el_id: str, dx: int, dy: int) -> None:
    # Grab near the corner so the background is hit, not the element above it.
    box = page.locator(f'.el[data-id="{el_id}"]').bounding_box()
    x, y = box["x"] + 20, box["y"] + 20
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=5)
    page.mouse.up()


def _save(page: Any) -> None:
    with page.expect_response(lambda r: r.url.endswith("/save")) as resp:
        page.keyboard.press("Control+s")
    assert resp.value.ok


def _click_desk(page: Any, modifiers: list[str] | None = None) -> None:
    page.locator("#panels-scroll").click(position={"x": 12, "y": 12}, modifiers=modifiers or [])


def test_locked_element_selects_but_does_not_move(live: tuple[str, Any], browser: Any) -> None:
    client = live[1]
    with _editor(live, browser) as (page, cid):
        assert _els(client, cid)["bg"]["locked"] is False
        title = page.locator("#panels-insp-title")
        page.locator('.el[data-id="bg"]').click(position={"x": 20, "y": 20})
        lock = page.get_by_role("checkbox", name="Lock")
        assert not lock.is_checked()
        lock.check()
        assert lock.is_checked()
        assert page.locator(".ed-lock i.ph-lock-simple").count() == 1

        # Selectable again after being deselected, with no resize handles.
        _click_desk(page)
        assert title.inner_text() == "Page"
        _drag(page, "bg", 60, 40)
        assert title.inner_text() != "Page"
        assert page.locator(".el .hd").count() == 0
        page.keyboard.press("ArrowRight")

        position = page.locator('.isec[data-sec="position"]')
        geometry = position.locator(".ed-num")  # X, Y, W, H
        assert geometry.count() == 4
        for i in range(4):
            assert geometry.nth(i).is_disabled()
        assert position.locator('input[type="range"]').is_disabled()
        assert position.get_by_title("left", exact=True).is_disabled()
        assert lock.is_enabled()

        _save(page)
        bg = _els(client, cid)["bg"]
        assert (bg["x"], bg["y"], bg["locked"]) == (0, 0, True)

        # The lock survives a reload, and unlocking lets it move again.
        page.reload(wait_until="load")
        page.wait_for_selector('.el[data-id="top"]')
        page.locator('.el[data-id="bg"]').click(position={"x": 20, "y": 20})
        assert lock.is_checked()
        lock.uncheck()
        assert geometry.first.is_enabled()
        _drag(page, "bg", 60, 40)
        _save(page)
        bg = _els(client, cid)["bg"]
        assert bg["locked"] is False
        assert bg["x"] > 0 and bg["y"] > 0


def test_clicking_outside_the_canvas_deselects(live: tuple[str, Any], browser: Any) -> None:
    client = live[1]
    with _editor(live, browser) as (page, cid):
        title = page.locator("#panels-insp-title")
        page.locator('.el[data-id="top"]').click()
        assert title.inner_text() != "Page"
        # Shift adds to a selection, so a shift-click that misses keeps it.
        _click_desk(page, ["Shift"])
        assert title.inner_text() != "Page"

        # A field still being edited commits before the selection clears.
        page.locator('.isec[data-sec="position"] .ed-num').first.fill("150")
        _click_desk(page)
        assert title.inner_text() == "Page"
        assert page.locator(".el .ring").count() == 0
        _save(page)
        assert _els(client, cid)["top"]["x"] == 150

        # Several at once, and a drag that ends off the canvas is not a click there.
        page.keyboard.press("Control+a")
        assert title.inner_text() == "2 selected"
        _click_desk(page)
        assert title.inner_text() == "Page"
        desk = page.locator("#panels-scroll").bounding_box()
        box = page.locator('.el[data-id="top"]').bounding_box()
        page.mouse.move(box["x"] + 20, box["y"] + 20)
        page.mouse.down()
        page.mouse.move(desk["x"] + 12, desk["y"] + 12, steps=5)
        page.mouse.up()
        assert title.inner_text() != "Page"
