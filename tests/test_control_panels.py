"""Control panel navigation, the display-specific library and its inline actions."""

from __future__ import annotations

import threading
from urllib.parse import urlsplit

import pytest
from flask import Flask

from app import native_routes, whats_new
from tests.test_native_routes import SCENE, _register, _second_screen
from tests.test_native_routes import app as app

LIBRARY = "/devices/native/"


def test_library_respects_experiment_and_display_capabilities(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    settings = app.config["SETTINGS_STORE"]
    link = 'href="/devices/native/"'
    assert "Connect a compatible display" in client.get(LIBRARY).text
    assert link in client.get("/pages/library/").text
    form = {
        "layout_kind": "native",
        "native_device": "sticky",
        "name": "Hall",
        "return_to": "controls",
    }
    assert client.post("/pages/new", data=form).location == LIBRARY
    assert not native_routes.panels(app.config["DEVICE_REGISTRY"].get("sticky"))
    app.config["NATIVE_HUB"].note_firmware("sticky", True, True)
    assert "Create and edit" in client.get(LIBRARY).text
    assert "/devices/native/?device=sticky" in client.get("/settings/devices/sticky").text
    assert "/devices/native/?device=sticky" in client.get("/displays").text
    made = client.post("/pages/new", data=form)
    assert made.location == LIBRARY + "sticky?panel=main&return_to=controls"
    assert "Back to Control panels" in client.get(made.location).text
    assert "Hall" in client.get(LIBRARY).text
    assert "data-native-row" in client.get("/pages?view=groups").text

    settings.patch_section("experiments", {"native_screens": False})
    assert client.get(LIBRARY).status_code == 404
    assert link not in client.get("/pages/library/").text
    assert "/devices/native/?device=sticky" not in client.get("/settings/devices/sticky").text
    assert client.post(LIBRARY + "sticky/panels/main/show").status_code == 404


def test_library_separates_screens_and_protects_against_stale_actions(app: Flask) -> None:
    client = app.test_client()
    _register(app, client)
    _second_screen(app, client)
    device = app.config["DEVICE_REGISTRY"].get("sticky")
    wall = app.config["DEVICE_REGISTRY"].get("wall")
    native_routes.add_panel(device, "Morning")
    second = native_routes.add_panel(device, "Evening")
    native_routes.add_panel(wall, "Other room")
    path = LIBRARY + "sticky/"
    client.post(path + f"panels/{second}/show", data={"return_to": "controls"})
    stale = client.post(path + "dashboards", data={"return_to": "controls", "panel": "main"})
    assert stale.location == LIBRARY
    assert native_routes.panel_shown(device, second)
    form = {"return_to": "controls", "opened": second, "filtered": "1"}
    target = client.post(
        path + "timetable", data={**form, "at": "20:30", "days": "3", "show": second}
    )
    assert (
        target.location == f"{LIBRARY}?device=sticky&opened=sticky-{second}#panel-sticky-{second}"
    )
    html = client.get(target.location).text
    assert "20:30 · Thu" in html and "Other room" not in html
    assert "Other room" in client.get(LIBRARY).text
    assert not native_routes.timetable(wall)
    assert (
        client.post(path + "timetable", data={**form, "at": "25:01", "show": second}).location
        == target.location
    )
    assert len(native_routes.timetable(device)) == 1
    assert (
        client.post(path + f"panels/{second}/delete", data=form).location
        == LIBRARY + "?device=sticky"
    )
    assert not native_routes.timetable(device)
    assert native_routes.has_panel(wall, "main")


def test_control_panel_grid_and_expandable_list(app: Flask) -> None:
    from werkzeug.serving import make_server

    from tests.test_dashboards_view_browser import _HAS_CHROMIUM, _launch

    if not _HAS_CHROMIUM:
        pytest.skip("Playwright Chromium not installed")
    from playwright.sync_api import expect, sync_playwright

    client = app.test_client()
    _register(app, client)
    store = app.config["SETTINGS_STORE"]
    store.patch_section("app", {"onboarded": True, "ui_design": "paper"})
    store.patch_section("auth", {"disabled": True})
    whats_new.mark_new_install(store, str(app.config["APP_VERSION"]))
    client.put(LIBRARY + "sticky/scene.json", json=SCENE)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    base = f"http://127.0.0.1:{server.server_port}"
    app.config["BASE_URL_FN"] = lambda: base
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = _launch(p)
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.goto(base + LIBRARY + "?device=sticky")
            item = page.locator("#panel-sticky-main")
            quick = item.locator(".cx-quick")
            item.locator("[data-quick-toggle]").click()
            expect(quick).to_be_visible()
            page.locator('[data-layout="list"]').click()
            item.locator(".cx-disclose").click()
            expect(quick).to_be_hidden()
            item.locator(".cx-disclose").press("Enter")
            expect(quick).to_be_visible()
            for width in (320, 390, 820, 1024, 1440):
                page.set_viewport_size({"width": width, "height": 880})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            quick.locator('[name="name"]').fill("Reading lights")
            quick.get_by_role("button", name="Rename").click()
            expect(item.locator("h2")).to_have_text("Reading lights")
            expect(quick).to_be_visible()
            quick.locator('[name="at"]').fill("07:30")
            quick.get_by_text("Mon", exact=True).click()
            quick.get_by_role("button", name="Add time").click()
            expect(item.locator(".cx-next")).to_contain_text("07:30 · Mon")
            quick.get_by_role("button", name="Remove 07:30").click()
            expect(item.locator(".cx-next")).to_contain_text("Manual")
            item.get_by_role("button", name="Activate", exact=True).click()
            expect(item.locator(".cx-pill")).to_have_text("Active")
            item.get_by_role("button", name="Deactivate", exact=True).click()
            expect(item.locator(".cx-pill")).to_have_text("Inactive")
            page.locator("[data-find]").fill("missing")
            expect(item).to_be_hidden()
            page.locator("[data-find]").fill("reading")
            item.locator(".cx-stage").click()
            expect(page.locator("[data-ne-focus]")).to_be_visible()
            page.locator("[data-ne-exit]").click()
            page.get_by_role("link", name="Back to Control panels").click()
            item.get_by_role("link", name="Edit", exact=True).click()
            assert urlsplit(page.url).path == LIBRARY + "sticky"
            page.get_by_role("link", name="Back to Control panels").click()
            expect(page).to_have_url(base + LIBRARY + "?device=sticky")
            expect(item.locator(".cx-disclose")).to_be_visible()
            page.locator(".cp-create summary").click()
            page.locator('.cp-create input[name="name"]').fill("Evening")
            page.get_by_role("button", name="Create and edit").click()
            page.get_by_role("link", name="Back to Control panels").click()
            new_row = page.locator(".cx-item").filter(
                has=page.get_by_role("heading", name="Evening", exact=True)
            )
            new_row.locator(".cx-disclose").click()
            new_row.locator(".cp-delete summary").click()
            new_row.get_by_role("button", name="Delete panel").click()
            expect(new_row).to_have_count(0)
            expect(item.locator("h2")).to_have_text("Reading lights")
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=10)
