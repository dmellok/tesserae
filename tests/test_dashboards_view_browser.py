"""The Dashboards list's By display / All switch in a live Chromium: the
toggle, its memory across a plain reload, bulk select, search and the
Archived tab in the flat list, and both designs at desktop and phone width."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.main import create_app
from app.state.page_store import Page

# PLAYWRIGHT_CHROMIUM_EXECUTABLE points at another Chromium (a headless shell
# from a different Playwright release) when the bundled one is missing.
_EXE = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(_EXE or p.chromium.executable_path).exists()
    except Exception:
        return False


def _launch(p: Any) -> Any:
    return p.chromium.launch(executable_path=_EXE) if _EXE else p.chromium.launch()


_HAS_CHROMIUM = _chromium_available()
if not _HAS_CHROMIUM and os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
    raise RuntimeError(
        "Playwright Chromium is required; run playwright install --with-deps chromium"
    )
pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")


def _serve(tmp_path: Path, design: str) -> Iterator[str]:
    from werkzeug.serving import make_server

    plugins_dir = Path(__file__).resolve().parents[1] / "plugins"
    app = create_app(testing=True, data_root=tmp_path / "data", plugins_dir=plugins_dir)
    store = app.config["SETTINGS_STORE"]
    store.patch_section("app", {"onboarded": True, "ui_design": design})
    store.patch_section("auth", {"disabled": True})
    client = app.test_client()
    for did, name in (("lounge", "Lounge"), ("study", "Study")):
        client.post("/settings/devices/add", data={"id": did, "kind": "esp32_client", "name": name})
    pages = app.config["PAGE_STORE"]
    store.patch_section("devices", {"lounge": {"sleep_interval_s": 3600, "always_on": False}})
    pages.save(Page(id="both", name="Both", device_ids=["lounge", "study"], refresh_minutes=5))
    pages.save(Page(id="alpha", name="alpha", device_ids=["study"]))
    pages.save(Page(id="loose", name="Loose"))
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)


@pytest.fixture(params=["paper", "classic"])
def live(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
    yield from _serve(tmp_path, request.param)


def _names(page: Any) -> list[str]:
    return page.locator("[data-dashrow]:visible .dx-dash-name").all_inner_texts()


def _pressed(page: Any) -> dict[str, str | None]:
    return {
        v: page.locator(f'.dx-dashtb-view button[value="{v}"]').get_attribute("aria-pressed")
        for v in ("groups", "all")
    }


def test_toggle_remembers_and_lists_each_dashboard_once(live: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{live}/pages")
        assert _pressed(page) == {"groups": "true", "all": "false"}
        assert len(_names(page)) == 4  # Both is listed under each display

        page.get_by_role("button", name="All", exact=True).click()
        page.wait_for_url("**/pages?view=all")
        assert _pressed(page) == {"groups": "false", "all": "true"}
        assert _names(page) == ["alpha", "Both", "Loose"]
        both = page.locator('[data-page-id="both"] .dx-dash-chips')
        assert both.inner_text().split() == ["Lounge", "Study"]
        assert page.locator('[data-page-id="loose"] .dx-dash-chips').inner_text() == "Unbound"
        assert page.locator("[data-dashtable-count]").inner_text().startswith("3 dashboards")

        # A plain visit comes back as it was left.
        page.goto(f"{live}/pages")
        assert _pressed(page) == {"groups": "false", "all": "true"}
        assert len(_names(page)) == 3

        # Keyboard: the buttons are focusable and Enter flips back.
        page.locator('.dx-dashtb-view button[value="groups"]').focus()
        page.keyboard.press("Enter")
        page.wait_for_url("**/pages?view=groups")
        assert _pressed(page) == {"groups": "true", "all": "false"}
        assert len(_names(page)) == 4
        browser.close()


def test_all_view_bulk_select_search_and_archived_tab(live: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{live}/pages?view=all")
        page.locator('[data-page-id="both"] [data-dash-select]').check()
        page.locator('[data-page-id="loose"] [data-dash-select]').check()
        assert page.locator("#dx-bulk-count").inner_text() == "2 selected"
        page.locator("#dx-bulk-clear").click()
        page.locator("[data-dash-selall]").check()
        assert page.locator("#dx-bulk-count").inner_text() == "3 selected"
        page.locator("[data-dash-selall]").uncheck()

        page.locator("[data-dashtable-search]").fill("stud")
        assert _names(page) == ["alpha", "Both"]
        assert page.locator("[data-dashtable-count]").inner_text().startswith("2 dashboards")
        page.locator("[data-dashtable-search]").fill("")

        # The Archived tab keeps the choice and its toggle stays on All.
        page.get_by_role("tab", name="Archived").click()
        page.wait_for_url("**tab=archived")
        assert _pressed(page)["all"] == "true"
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_all_view_has_no_sideways_scroll(live: str, width: int) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.goto(f"{live}/pages?view=all")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page.locator(".dx-dashtb-view").is_visible()
        browser.close()


def test_opened_dashboard_lists_its_displays_sleep_interval_read_only(live: str) -> None:
    """#629: where the dashboard's own "Device wake-up interval" was, the
    opened row lists each display it is bound to with how often that display
    wakes and a link to its settings, and nothing there can be edited. A
    dashboard that updates more often than a display wakes says so under that
    display, in the Lineups editor's words."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{live}/pages?view=all&opened=both")
        field = page.locator("#dashq-both [data-wake-displays]")
        assert field.is_visible()
        assert "Display sleep interval" in field.inner_text()
        rows = field.locator("[data-wake-display]")
        assert rows.locator(".dx-wake-name").all_inner_texts() == ["Lounge", "Study"]
        # Lounge is set to an hour, Study left on the kind's one-minute default.
        assert rows.locator("[data-wake-every]").all_inner_texts() == [
            "every 60 min",
            "every 1 min",
        ]
        assert field.locator("input, select, button, textarea").count() == 0
        assert page.locator('[name="sleep_interval_s"]').count() == 0
        assert "Device wake-up interval" not in page.content()

        # "both" updates every 5 minutes: wasted on Lounge, fine on Study.
        warns = rows.locator("[data-wake-warn]")
        assert warns.nth(0).is_visible()
        assert warns.nth(0).inner_text() == (
            "Both updates every 5 min while shown. The Lounge wakes every 60 min, "
            "so only the last of every 12 updates is ever shown."
        )
        assert warns.nth(1).is_hidden()

        # The link is to that display's own settings, where the interval is set.
        link = rows.nth(0).get_by_role("link", name="Display settings")
        assert link.get_attribute("href") == "/settings/devices/lounge#timing"
        link.click()
        page.wait_for_url("**/settings/devices/lounge#timing")

        # A dashboard on no display has nothing to list.
        page.goto(f"{live}/pages?view=all&opened=loose")
        empty = page.locator("#dashq-loose [data-wake-displays]")
        assert "Not on a display yet" in empty.inner_text()
        assert empty.locator("[data-wake-display]").count() == 0
        browser.close()


def test_workspace_keeps_view_choices_and_send_targets_separate(live: str) -> None:
    """The two collection layouts, the old manager and Send each have their own state."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"{live}/displays")
        page.locator('[data-attention="issues"]').click()
        page.locator('[data-layout="list"]').click()
        assert page.locator('[data-attention="issues"]').get_attribute("aria-pressed") == "true"
        assert page.locator(".cx-item:visible").count() == 2
        page.reload()
        assert page.locator(".cx").get_attribute("data-view") == "list"
        page.goto(f"{live}/pages/library/")
        assert page.locator(".cx").get_attribute("data-view") == "grid"
        page.locator("[data-find]").fill("study")
        page.locator('[data-layout="list"]').click()
        assert page.locator(".cx-item:visible").count() == 2
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        page.locator("[data-find]").fill("both")
        page.locator(".cx-item:visible .cx-actions").get_by_text("Send").click()
        submit = page.locator('[data-review] button[type="submit"]')
        assert submit.is_disabled()
        page.locator('[data-review] input[value="lounge"]').check()
        assert submit.is_enabled()
        page.locator("#cx-choice").select_option("alpha")
        assert submit.is_disabled()
        page.goto(f"{live}/send?device=study")
        picker = page.locator("[data-send-preview-device]")
        assert picker.input_value() == "study"
        page.locator(".send-tile").nth(0).click()
        page.locator(".send-tile").nth(1).click()
        assert picker.input_value() == "lounge"
        picker.select_option("study")
        assert "Test preview" in page.locator("[data-send-preview-desc]").inner_text()
        assert page.locator(".send-tile input:checked").input_value() == "lounge"
        browser.close()


def test_list_rows_edit_in_place_and_keep_independent_actions(live: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(f"{live}/pages/library/")
        row = page.locator(".cx-item").filter(has_text="Both").first
        form = row.locator(".cx-quick")
        toggle = row.locator(".cx-disclose")
        expect(toggle).to_be_hidden()
        page.locator('[data-layout="list"]').click()
        toggle.click()
        expect(form).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        refresh = form.locator('[name="refresh_minutes"]')
        refresh.fill("42")
        assert form.locator('[name="sleep_interval_s"]').count() == 0
        expect(form.locator("[data-wake-display]")).to_have_count(2)
        refresh.press("Escape")
        expect(toggle).to_be_focused()
        expect(form).to_be_hidden()
        toggle.press("Enter")
        expect(refresh).to_have_value("42")
        form.get_by_text("Save changes").click()
        expect(form.get_by_role("status")).to_have_text("Saved")
        page.reload()
        toggle.press("Space")
        expect(refresh).to_have_value("42")
        expect(form.locator("[data-wake-display] a").first).to_have_attribute(
            "href", "/settings/devices/lounge#timing"
        )
        expect(row.locator(".cx-frame")).to_contain_text("Lounge")
        expect(row.locator(".cx-frame")).to_contain_text("Study")
        page.locator('[data-layout="grid"]').click()
        expect(form).to_be_visible()
        expect(row.locator("[data-quick-toggle]")).to_have_attribute("aria-expanded", "true")
        expect(toggle).to_be_hidden()
        expect(row.locator("h2 a")).to_have_attribute("href", "/pages/both")

        page.goto(f"{live}/displays?layout=list")
        form = page.locator("#quick-lounge")
        row = page.locator(".cx-item").filter(has=form)
        row.locator(".cx-frame").click()
        name = form.locator('[name="device_name"]')
        name.fill("Living room")
        # A live telemetry update must not replace the open form.
        page.route(
            "**/render-state.json", lambda route: route.fulfill(json={"devices": {"lounge": "new"}})
        )
        with page.expect_response(lambda r: r.url.endswith("/displays?layout=list")):
            page.evaluate("window.dispatchEvent(new Event('pageshow'))")
        expect(name).to_have_value("Living room")
        for width in (320, 390, 820, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        form.get_by_text("Save changes").click()
        expect(form.get_by_role("status")).to_have_text("Saved")
        expect(row.locator("h2")).to_have_text("Living room")
        page.reload()
        expect(row.locator("h2")).to_have_text("Living room")
        row.get_by_text("Manage", exact=True).click()
        page.wait_for_url("**/settings/devices/lounge", wait_until="load")
        browser.close()


def test_phone_settings_directory_and_activity_filters(live: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(f"{live}/settings/server")
        directory = page.locator(".settings-sections")
        if page.locator("html").get_attribute("data-ui") == "paper":
            expect(page.locator(".settings-nav")).to_be_hidden()
            directory.locator("summary").click()
            expect(directory.locator("[aria-current]")).to_have_text("Server")
            directory.get_by_role("link", name="System", exact=True).click()
            page.wait_for_url("**/settings/system")
            page.goto(f"{live}/history")
            for width in (390, 320):
                page.set_viewport_size({"width": width, "height": 844})
                assert page.locator(".dx-hist-toggles").evaluate(
                    "el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight"
                )
        else:
            expect(directory).to_be_hidden()
            expect(page.locator(".settings-nav")).to_be_visible()
        browser.close()


def test_new_dashboard_keeps_library_layout_and_search(tmp_path: Path) -> None:
    from contextlib import closing

    from playwright.sync_api import expect, sync_playwright

    with closing(_serve(tmp_path, "paper")) as server, sync_playwright() as p:
        live = next(server)
        browser = _launch(p)
        page = browser.new_page()
        page.goto(f"{live}/pages/library/?layout=list")
        search = page.locator("[data-find]")
        search.fill("Both")
        create = page.locator(".cx-heading .cx-primary")
        create.click()
        name = page.locator("#create-dashboard [name=name]")
        expect(name).to_be_focused()
        page.locator("[data-create-cancel]").click()
        expect(search).to_have_value("Both")
        expect(page).to_have_url(f"{live}/pages/library/?layout=list")
        create.click()
        name.fill("New display")
        page.locator("#create-dashboard button").click()
        expect(page.locator(".ev2-crumbs a").first).to_have_attribute("href", "/pages/library/")
        browser.close()
