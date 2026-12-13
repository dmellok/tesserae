"""A code block's data source can be switched to a raw API URL in the dashboard editor."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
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

URL_SRC = "__url__"


@pytest.fixture(scope="module")
def live(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Any]]:
    from werkzeug.serving import make_server

    app = create_app(
        testing=False,
        data_root=tmp_path_factory.mktemp("code-source-url"),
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


def _sources(client: Any, cid: str) -> list[dict[str, Any]]:
    doc = client.get(f"/pages/canvas/c/{cid}/doc.json").get_json()
    return doc["els"][0]["sources"]


def test_a_new_source_can_be_set_to_an_api_url(live: tuple[str, Any], browser: Any) -> None:
    base, client = live
    cid = client.post("/pages/canvas/new").location.rsplit("/", 1)[-1]
    saved = client.post(
        f"/pages/canvas/c/{cid}/save",
        json={
            "els": [
                {
                    "id": "code",
                    "kind": "code",
                    "x": 20,
                    "y": 20,
                    "w": 300,
                    "h": 200,
                    "sources": [{"key": "", "options": {}, "name": "NotesData"}],
                }
            ]
        },
    )
    assert saved.status_code == 200

    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.set_default_timeout(5000)
    try:
        page.goto(f"{base}/pages/canvas/c/{cid}", wait_until="load")
        page.locator('.el[data-id="code"]').click()
        page.locator(".isec-h", has_text="Data").click()
        picker = page.locator(f'select.psel:has(option[value="{URL_SRC}"])')
        assert picker.input_value() == ""

        picker.select_option(URL_SRC)
        # The inspector is drawn again after the choice: the picker must still
        # say API URL, and the address box must be there to type into.
        assert picker.input_value() == URL_SRC
        address = page.locator('input[type="url"]')
        address.fill("https://api.example.com/notes.json")
        address.press("Tab")
        assert picker.input_value() == URL_SRC
        page.wait_for_function("document.getElementById('panels-status').textContent === 'saved'")
        source = _sources(client, cid)[0]
        assert source["url"] == "https://api.example.com/notes.json"
        assert source["key"] == ""
        assert source["name"] == "NotesData"

        # Going back to a widget drops the address and its box.
        widget = picker.locator("option").nth(2).get_attribute("value")
        assert widget and widget != URL_SRC
        picker.select_option(widget)
        assert picker.input_value() == widget
        assert page.locator('input[type="url"]').count() == 0
        page.wait_for_function("document.getElementById('panels-status').textContent === 'saved'")
        source = _sources(client, cid)[0]
        assert (source["key"], source["url"]) == (widget, "")
    finally:
        page.close()
