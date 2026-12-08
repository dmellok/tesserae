"""Sharing a control panel, in a live Chromium: the editor's Share dialog
hands the panel out as a file, and a shared file is added to the screen as a
new panel once its stand-ins are given this home's own things."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import native_routes
from tests.test_native_routes import _register
from tests.test_native_routes import app as app
from tests.test_native_share import SCENE

_EXE = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
_SHOT = os.environ.get("TESSERAE_SHARE_SHOT") or ""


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


class _Ha:
    """A Home Assistant with a few things in it, for the pickers."""

    @staticmethod
    def get_states() -> list[dict[str, Any]]:
        return [
            {
                "entity_id": "light.kitchen",
                "state": "on",
                "attributes": {"friendly_name": "Kitchen"},
            },
            {"entity_id": "light.porch", "state": "off", "attributes": {"friendly_name": "Porch"}},
            {
                "entity_id": "camera.drive",
                "state": "idle",
                "attributes": {"friendly_name": "Drive"},
            },
            {
                "entity_id": "binary_sensor.bell",
                "state": "off",
                "attributes": {"friendly_name": "Bell"},
            },
            {
                "entity_id": "lock.front",
                "state": "locked",
                "attributes": {"friendly_name": "Front lock"},
            },
        ]


@pytest.fixture
def live(app: Flask, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Flask, Any]]:
    from werkzeug.serving import make_server

    monkeypatch.setattr(native_routes, "_ha_module", lambda _app: _Ha)
    client = app.test_client()
    _register(app, client)
    assert client.put("/devices/native/sticky/scene.json", json=SCENE).status_code == 200
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", app, client
    finally:
        server.shutdown()
        thread.join(timeout=10)


def test_a_shared_panel_is_added_with_this_homes_things(
    live: tuple[str, Flask, Any], tmp_path: Path
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, app_obj, client = live
    shared = tmp_path / "office.tesserae-panel.json"
    shared.write_bytes(client.get("/devices/native/sticky/share.json").get_data())
    assert "office_desk" not in shared.read_text()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=_EXE)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            page.goto(base + "/login")
            page.fill('input[type="password"]', "abcdefgh")
            page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle")
            page.goto(base + "/devices/native/sticky")
            page.wait_for_function("document.querySelector('[data-ne-device]')?.textContent")
            page.click("[data-ne-share]")
            dialog = page.locator("[data-ne-share-dialog]")
            expect(dialog).to_be_visible()
            # Out: the file's address, with the pictures only when ticked.
            link = page.locator("[data-ne-share-download]")
            assert "pictures" not in (link.get_attribute("href") or "")
            page.check("[data-ne-share-pictures]")
            assert (link.get_attribute("href") or "").endswith("pictures=1")
            # A code to scan: a link that needs no login, drawn as a QR code.
            page.click("[data-ne-share-code]")
            expect(page.locator("[data-ne-share-qr] svg")).to_be_visible()
            expect(page.locator("[data-ne-share-code-url]")).to_contain_text(
                "/api/v1/shared-panel/"
            )
            if _SHOT:
                dialog.screenshot(path=_SHOT.replace(".png", "-code.png"))
            # In: the file is read, and each stand-in offers this home's own.
            page.set_input_files("[data-ne-share-file]", str(shared))
            expect(page.locator("[data-ne-share-name]")).to_have_text("Control panel")
            rows = page.locator(".ne-share-thing")
            expect(rows).to_have_count(3)
            expect(rows.nth(1)).to_contain_text("A light (1)")
            expect(rows.nth(1)).to_contain_text("Desk lamp")
            page.select_option('select[name="light.shared_1"]', "light.kitchen")
            page.select_option('select[name="camera.shared_1"]', "camera.drive")
            if _SHOT:
                dialog.screenshot(path=_SHOT)
            page.click("[data-ne-share-add]")
            page.wait_for_url("**/devices/native/sticky?panel=*", timeout=15000)
            new_id = page.url.rsplit("panel=", 1)[1]
        finally:
            browser.close()
    device = app_obj.config["DEVICE_REGISTRY"].get("sticky")
    scene = native_routes.load_scene(device, new_id)
    assert scene["sources"]["lamp"]["ha"] == "light.kitchen"
    assert scene["sources"]["cam"]["picture"]["ha"] == "camera.drive"
    assert scene["sources"]["hall"]["ha"] == "light.shared_2"  # left for later
    assert json.dumps(native_routes.load_scene(device, "main")).count("light.office_desk") >= 3


def test_a_doorbell_is_added_in_three_choices(live: tuple[str, Flask, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, app_obj, _client = live
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=_EXE)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            page.goto(base + "/login")
            page.fill('input[type="password"]', "abcdefgh")
            page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle")
            page.goto(base + "/devices/native/sticky")
            page.wait_for_function("document.querySelector('[data-ne-device]')?.textContent")
            page.wait_for_load_state("networkidle")  # the things in Home Assistant have come
            page.get_by_role("tab", name="Screen").click()
            page.click("[data-ne-doorbell-add]")
            picker = page.locator("[data-ne-ha]")
            for entity in ("binary_sensor.bell", "camera.drive", "lock.front"):
                picker.locator(f'.ne-ha-row[title="{entity}"]').click()
            expect(page.locator(".ne-alert-row")).to_have_count(1)
            page.click("[data-ne-save]")
            expect(page.get_by_text("Saved", exact=False).first).to_be_visible()
        finally:
            browser.close()
    device = app_obj.config["DEVICE_REGISTRY"].get("sticky")
    scene = native_routes.load_scene(device)
    alert = scene["alerts"][0]
    assert alert["kind"] == "page" and alert["close"] == "tap" and alert["for"] == 90
    assert scene["sources"][alert["while"]]["ha"] == "binary_sensor.bell"
    picture = alert["node"]["children"][0]
    assert picture["live"] == 10
    assert scene["sources"][picture["bind"]]["picture"]["ha"] == "camera.drive"
    key = alert["node"]["children"][-1]
    assert scene["actions"][key["action"]] == {"ha": "lock.unlock", "entity_id": "lock.front"}
    assert key["guard"]["yes"] == "Open"
