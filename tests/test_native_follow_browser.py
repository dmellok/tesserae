"""An agent building a control panel over MCP, followed in a live Chromium:
the follow toast names the panel and goes to its editor from another page,
an open editor takes the agent's save without a reload, and when the agent
moves on to a new panel the editor goes there with it."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from tests.test_native_routes import SCENE, _register
from tests.test_native_routes import app as app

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


@pytest.fixture
def live(app: Flask) -> Iterator[tuple[str, Flask, Any]]:
    from werkzeug.serving import make_server

    agent = app.test_client()
    _register(app, agent)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", app, agent
    finally:
        server.shutdown()
        thread.join(timeout=10)


def _signed_in(browser: Any, base: str) -> Any:
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.goto(base + "/login")
    page.fill('input[type="password"]', "abcdefgh")
    page.keyboard.press("Enter")
    page.wait_for_load_state("networkidle")
    return page


def test_an_agent_building_a_control_panel_is_followed(live: tuple[str, Flask, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, _app, agent = live
    assert agent.put("/api/mcp/native/sticky/scene", json={"scene": SCENE}).status_code == 200
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=_EXE)
        try:
            # From a page of the admin shell: the toast names the panel and
            # goes to its editor.
            page = _signed_in(browser, base)
            page.wait_for_function("document.getElementById('agent-follow') !== null")
            page.wait_for_timeout(500)  # its first look, which only takes stock
            changed = {**SCENE, "data": {"lamp": True, "note": "from the agent"}}
            agent.put("/api/mcp/native/sticky/scene", json={"scene": changed})
            toast = page.locator("#agent-follow .af-name")
            expect(toast).to_contain_text("Control panel on", timeout=15000)
            page.wait_for_url("**/devices/native/sticky?panel=main", timeout=15000)

            # In the editor: the agent's next save is taken without a reload.
            page.wait_for_function(
                "document.querySelector('[data-ne]')?.dataset.panelId === 'main'"
            )
            expect(page.locator("#agent-follow")).to_be_attached()
            page.wait_for_timeout(3500)  # the editor has read the scene and its mark
            again = {**SCENE, "data": {"lamp": False, "note": "a second save"}}
            agent.put("/api/mcp/native/sticky/scene", json={"scene": again})
            expect(
                page.get_by_text("Updated: the page was saved from somewhere else.")
            ).to_be_visible(timeout=15000)

            # The agent makes another panel: the editor goes there with it.
            made = agent.put(
                "/api/mcp/native/sticky/scene", json={"scene": SCENE, "new_panel": "Hall"}
            ).get_json()
            page.wait_for_url(f"**/devices/native/sticky?panel={made['panel']}", timeout=20000)
            assert page.locator("[data-ne]").get_attribute("data-panel-id") == made["panel"]
        finally:
            browser.close()
