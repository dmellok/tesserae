"""Dashboard editor v2, the whole page in a live Chromium.

These drive the real ``/pages/<id>`` editor (steps, preview and bottom bar
together), not the preview partial on its own, and check what ended up in the
page store: pending autosaves must survive a layout change, a widget swap and
a duplicate, and the padding preset must save.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.state.page_store import Cell, Page, Panel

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
pytestmark = [
    pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed"),
    # Closing the browser mid-request can leave a static file open in the test
    # server thread; that surfaces as a stray ResourceWarning in a later test.
    pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning"),
]

PAGE_ID = "full"


@pytest.mark.parametrize("field", ["theme", "style", "font"])
def test_single_widget_keeps_an_unavailable_saved_look_editable(
    server: tuple[str, Flask], pw: Any, field: str
) -> None:
    from playwright.sync_api import expect

    base, app = server
    store = app.config["PAGE_STORE"]
    original = store.get(PAGE_ID)
    cell = original.cells[0].model_copy(update={field: "removed-choice"})
    store.save(
        original.model_copy(
            update={"cells": [cell, original.cells[1].model_copy(update={"plugin": ""})]}
        )
    )
    browser, page, errors = _open(pw, base)
    try:
        page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
        form = page.locator('[data-ev2-cell-form][data-cell-id="c1"]')
        expect(form.locator("[data-ev2-look]")).to_be_visible()
        form.locator("[data-ev2-look] > summary").click()
        expect(form.locator(f'[name="{field}"]')).to_have_value("removed-choice")
        form.locator('[name="zoom"]').fill("1.25")
        _wait_for(lambda: _cell(app, PAGE_ID, "c1").zoom == 1.25, "zoom saved", page=page)
        assert getattr(_cell(app, PAGE_ID, "c1"), field) == "removed-choice"
        assert errors == []
    finally:
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("keep_override", [False, True])
def test_single_widget_look_tracks_live_widget_count_and_keeps_zoom(
    server: tuple[str, Flask], pw: Any, width: int, keep_override: bool
) -> None:
    from playwright.sync_api import expect

    base, app = server
    store = app.config["PAGE_STORE"]
    original = store.get(PAGE_ID)
    store.save(
        original.model_copy(
            update={
                "cells": [original.cells[0], original.cells[1].model_copy(update={"plugin": ""})]
            }
        )
    )
    browser, page, errors = _open(pw, base)
    page.set_viewport_size({"width": width, "height": 1000})
    try:
        page.evaluate("window.editorStillHere = true")
        page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
        form = page.locator('[data-ev2-cell-form][data-cell-id="c1"]')
        expect(form.locator("[data-ev2-look]")).to_be_hidden()
        form.locator('[data-ev2-adv="extras"] > summary').click()
        expect(form.locator('[name="zoom"]')).to_be_visible()
        form.locator('[name="zoom"]').fill("1.25")
        _wait_for(lambda: _cell(app, PAGE_ID, "c1").zoom == 1.25, "zoom saved", page=page)
        expect(form.locator('[data-ev2-adv="extras"] [data-ev2-adv-sum]')).to_have_text("1 changed")
        form.locator("[data-ev2-dashboard-look] a").click()
        expect(page.locator("#ev2-h-look")).to_be_focused()
        expect(page.locator("#ev2-b-look")).to_be_visible()
        page.locator('[data-ev2-toggle="widgets"]').click()
        page.locator('[data-cell-id="c2"] [data-ev2-row]').click()
        page.locator("[data-ev2-pk-q]").fill("word")
        page.locator('[data-ev2-pk] [data-widget="clock_word"]').click()
        page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
        expect(form.locator("[data-ev2-look]")).to_be_visible()
        expect(form.locator("[data-ev2-dashboard-look]")).to_be_hidden()
        form.locator("[data-ev2-look] > summary").click()
        expect(form.locator('[data-ev2-look] [name="zoom"]')).to_have_value("1.25")
        if keep_override:
            form.locator('[name="theme"]').select_option("dark")
            _wait_for(lambda: _cell(app, PAGE_ID, "c1").theme == "dark", "theme saved", page=page)
        page.locator('[data-cell-id="c2"] [data-ev2-row]').click()
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator('[data-cell-id="c2"] [data-ev2-empty]').click()
        expect(page.locator('.ev2-cl[data-cell-id="c2"]')).to_have_attribute("data-widget", "")
        page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
        if keep_override:
            expect(form.locator("[data-ev2-look]")).to_be_visible()
            expect(form.locator('[name="theme"]')).to_have_value("dark")
            page.locator('[data-ev2-toggle="look"]').click()
            page.locator("[data-ev2-resetov]").click()
            _wait_for(lambda: not _cell(app, PAGE_ID, "c1").theme, "override reset", page=page)
            page.locator('[data-ev2-toggle="widgets"]').click()
            page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
        expect(form.locator("[data-ev2-look]")).to_be_hidden()
        expect(form.locator("[data-ev2-dashboard-look]")).to_be_visible()
        form.locator('[data-ev2-adv="extras"]').evaluate("el => { el.open = true; }")
        expect(form.locator('[name="zoom"]')).to_be_visible()
        expect(form.locator('[name="zoom"]')).to_have_value("1.25")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator('[data-cell-id="c1"] [data-ev2-replace]').click()
        page.locator("[data-ev2-pk-q]").fill("webpage")
        page.locator('[data-ev2-pk] [data-widget="webpage"]').click()
        expect(page.locator("#ev2-step-look")).to_be_hidden()
        expect(form.locator("[data-ev2-look]")).to_be_visible()
        expect(form.locator("[data-ev2-dashboard-look]")).to_be_hidden()
        assert page.evaluate("window.editorStillHere") is True
        assert errors == []
    finally:
        browser.close()


@pytest.mark.parametrize("plugin", ["", "webpage"])
def test_look_returns_live_when_a_sensitive_widget_is_added(server, pw, plugin):
    from playwright.sync_api import expect

    base, app = server
    store = app.config["PAGE_STORE"]
    original = store.get(PAGE_ID)
    store.save(
        original.model_copy(
            update={
                "cells": [
                    c.model_copy(update={"plugin": plugin, "options": {}}) for c in original.cells
                ]
            }
        )
    )
    browser, page, errors = _open(pw, base)
    try:
        expect(page.locator("#ev2-step-look")).to_be_hidden()
        if plugin:
            expect(page.locator('[data-cell-id="c1"] [data-ev2-look]')).to_have_js_property(
                "hidden", False
            )
            expect(
                page.locator('[data-cell-id="c1"] [data-ev2-dashboard-look]')
            ).to_have_js_property("hidden", True)
        assert page.locator("#ev2-step-schedules .ev2-sn-n").inner_text() == "4"
        page.evaluate("window.editorStillHere = true")
        if plugin:
            page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
            page.locator('[data-cell-id="c1"] [data-ev2-replace]').click()
        else:
            page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
        page.locator("[data-ev2-pk-q]").fill("word")
        page.locator('[data-ev2-pk] [data-widget="clock_word"]').click()
        expect(page.locator("#ev2-step-look")).to_be_visible()
        assert page.evaluate("window.editorStillHere") is True
        assert page.locator("#ev2-step-schedules .ev2-sn-n").inner_text() == "5"
        page.locator('[data-ev2-toggle="look"]').click()
        page.locator("#ev2-lk-theme").select_option("dark")
        _wait_for(lambda: store.get(PAGE_ID).theme == "dark", "look saved", page=page)
        if plugin == "webpage":
            page.locator('[data-ev2-toggle="widgets"]').click()
            page.locator('[data-cell-id="c1"] [data-ev2-row]').click()
            page.locator('[data-cell-id="c1"] [data-ev2-replace]').click()
            page.locator("[data-ev2-pk-q]").fill("webpage")
            page.locator('[data-ev2-pk] [data-widget="webpage"]').click()
            expect(page.locator("#ev2-step-look")).to_be_hidden()
            assert page.evaluate("window.editorStillHere") is True
            assert page.locator("#ev2-step-schedules .ev2-sn-n").inner_text() == "4"
        assert not errors
    finally:
        browser.close()


def test_empty_dashboard_walk_skips_look_and_handles_its_hash(server, pw):
    from playwright.sync_api import expect

    base, app = server
    store = app.config["PAGE_STORE"]
    original = store.get(PAGE_ID)
    store.save(
        original.model_copy(
            update={
                "cells": [
                    c.model_copy(update={"plugin": "", "options": {}}) for c in original.cells
                ]
            }
        )
    )
    browser, page, errors = _open(pw, base)
    try:
        page.goto(f"{base}/pages/{PAGE_ID}?new=1#look", wait_until="domcontentloaded")
        expect(page.locator("#ev2-step-look")).to_be_hidden()
        expect(page.locator("#ev2-step-widgets")).to_have_attribute("data-state", "open")
        assert page.locator("[data-ev2-next=widgets]").inner_text() == "Next: add to a lineup"
        page.locator("[data-ev2-next=widgets]").click()
        expect(page.locator("#ev2-step-lineup")).to_have_attribute("data-state", "open")
        assert "Last step" in page.locator("[data-ev2-bar-st]").inner_text()
        page.locator("[data-ev2-finish]").click()
        page.wait_for_url(f"{base}/pages/{PAGE_ID}")
        assert not errors
    finally:
        browser.close()


@pytest.fixture(scope="module")
def pw() -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        yield p


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, Flask]]:
    from werkzeug.serving import make_server

    app: Flask = create_app(
        testing=False,
        data_root=tmp_path / "data",
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    app.config["TESTING"] = True
    settings = app.config["SETTINGS_STORE"]
    settings.patch_section("app", {"onboarded": True})
    settings.patch_section("auth", {"disabled": True})
    app.config["PAGE_STORE"].save(
        Page(
            id=PAGE_ID,
            name="Full editor",
            panel=Panel(w=800, h=480),
            cells=[
                Cell(
                    id="c1",
                    plugin="weather_now",
                    options={"label": "Home"},
                    x=0,
                    y=0,
                    w=400,
                    h=480,
                ),
                Cell(id="c2", plugin="clock_word", x=400, y=0, w=400, h=480),
            ],
        )
    )
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}", app
    finally:
        srv.shutdown()
        thread.join(timeout=10)


def _open(pw: Any, base: str) -> tuple[Any, Any, list[str]]:
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/pages/{PAGE_ID}", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => window.EV2 && window.EV2Preview && document.querySelector('.ev2pv-edge')"
    )
    return browser, page, errors


def _cell(app: Flask, page_id: str, cell_id: str) -> Cell:
    page = app.config["PAGE_STORE"].get(page_id)
    return next(c for c in page.cells if c.id == cell_id)


def _wait_for(
    check: Callable[[], bool], what: str, timeout: float = 15.0, page: Any = None
) -> None:
    """Poll ``check``. Pass ``page`` when the page has a route handler: that only
    runs while Playwright is being pumped (``time.sleep`` would starve it)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        if page is not None:
            page.wait_for_timeout(100)
        else:
            time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def _type_zoom(page: Any, cell_id: str, value: str) -> None:
    """A range edit: it autosaves after a short debounce, so it stays pending."""
    page.locator(f'.ev2-cl[data-cell-id="{cell_id}"] [data-ev2-row]').click()
    page.evaluate(
        """([id, v]) => {
          const el = document.getElementById('ev2-' + id + '-zoom');
          el.value = v;
          el.dispatchEvent(new Event('input', { bubbles: true }));
        }""",
        [cell_id, value],
    )


@pytest.mark.parametrize("event", ["visibilitychange", "pagehide"])
def test_leaving_keeps_latest_edit_over_in_flight_autosave(
    server: tuple[str, Flask], pw: Any, event: str
) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    try:
        page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-row]').click()
        # Hold the older request before it reaches the real server. A parallel
        # leave-save would land first and then be overwritten when we release it.
        page.evaluate(
            """() => {
              const send = window.fetch;
              window.__latestSent = false;
              window.fetch = async (url, opts) => {
                if (url.endsWith('/cells/c1') && opts?.body instanceof FormData) {
                  const label = opts.body.get('opt_label');
                  if (label === 'Older') {
                    await new Promise(resolve => { window.__releaseOlder = resolve; });
                  }
                  if (label === 'Latest') window.__latestSent = true;
                }
                return send(url, opts);
              };
              const input = document.getElementById('ev2-c1-opt-label');
              input.value = 'Older';
              EV2.saveForm(input.form, 0).catch(() => {});
            }"""
        )
        page.wait_for_function("() => !!window.__releaseOlder")
        page.evaluate(
            """event => {
              const input = document.getElementById('ev2-c1-opt-label');
              input.value = 'Latest';
              EV2.saveForm(input.form, 10000).catch(() => {});
              if (event === 'visibilitychange') {
                Object.defineProperty(document, 'visibilityState', {value: 'hidden'});
                document.dispatchEvent(new Event(event));
              } else window.dispatchEvent(new Event(event));
            }""",
            event,
        )
        if event == "pagehide":
            # A closing tab can't wait for the older save: the latest goes out
            # while that one is still pending, and the older one is called off.
            assert page.evaluate("() => window.__latestSent")
            _wait_for(
                lambda: _cell(app, PAGE_ID, "c1").options.get("label") == "Latest",
                "the leave-save to land",
                page=page,
            )
        else:
            # The page lives on, so the latest waits its turn behind the older.
            assert not page.evaluate("() => window.__latestSent")
        page.evaluate("() => window.__releaseOlder()")
        page.wait_for_function("() => window.__latestSent", timeout=5000)
        page.evaluate("() => EV2.flush()")
        assert _cell(app, PAGE_ID, "c1").options.get("label") == "Latest"
        assert not errors
    finally:
        browser.close()


def test_navigating_away_sends_a_pending_edit_once(server: tuple[str, Flask], pw: Any) -> None:
    """A navigation fires visibilitychange, then pagehide. The edit queued by
    the first goes out at once on the second (it sat behind an older save),
    and a form already being sent isn't sent again."""
    base, app = server
    browser, page, errors = _open(pw, base)
    try:
        page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-row]').click()
        page.evaluate(
            """() => {
              const send = window.fetch;
              window.__sent = [];
              window.fetch = async (url, opts) => {
                if (url.endsWith('/cells/c1') && opts?.body instanceof FormData) {
                  const label = opts.body.get('opt_label');
                  if (label === 'Older') {
                    await new Promise(resolve => { window.__releaseOlder = resolve; });
                  } else if (!opts.signal?.aborted) window.__sent.push(label);
                }
                return send(url, opts);
              };
              const input = document.getElementById('ev2-c1-opt-label');
              input.value = 'Older';
              EV2.saveForm(input.form, 0).catch(() => {});
            }"""
        )
        page.wait_for_function("() => !!window.__releaseOlder")
        sent = page.evaluate(
            """() => {
              const input = document.getElementById('ev2-c1-opt-label');
              input.value = 'Latest';
              EV2.saveForm(input.form, 10000).catch(() => {});
              Object.defineProperty(document, 'visibilityState', {value: 'hidden'});
              document.dispatchEvent(new Event('visibilitychange'));
              const queued = window.__sent.length;
              window.dispatchEvent(new Event('pagehide'));
              const atOnce = window.__sent.length;
              window.dispatchEvent(new Event('pagehide'));
              return [queued, atOnce, window.__sent.length];
            }"""
        )
        assert sent == [0, 1, 1]
        page.evaluate("() => window.__releaseOlder()")
        page.evaluate("() => EV2.flush()")
        assert page.evaluate("() => window.__sent") == ["Latest"]
        assert _cell(app, PAGE_ID, "c1").options.get("label") == "Latest"
        assert not errors
    finally:
        browser.close()


def test_pending_autosave_and_resize_both_survive(server: tuple[str, Flask], pw: Any) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    _type_zoom(page, "c1", "1.5")
    line = page.locator(".ev2pv-edge--v")
    lb = line.bounding_box()
    ob = page.locator(".ev2pv-overlay").bounding_box()
    assert lb and ob
    x0 = lb["x"] + lb["width"] / 2
    y = lb["y"] + lb["height"] / 2
    target = ob["x"] + ob["width"] * 0.25
    page.mouse.move(x0, y)
    page.mouse.down()
    for k in range(1, 11):
        page.mouse.move(x0 + (target - x0) * k / 10, y)
    page.mouse.up()
    _wait_for(
        lambda: _cell(app, PAGE_ID, "c1").w != 400 and _cell(app, PAGE_ID, "c1").zoom == 1.5,
        "the resize and the zoom edit to both be saved",
    )
    c1, c2 = _cell(app, PAGE_ID, "c1"), _cell(app, PAGE_ID, "c2")
    assert c1.w + c2.w == 800
    assert c1.zoom == 1.5
    assert not errors
    browser.close()


def test_replace_with_a_pending_edit_keeps_the_new_widgets_defaults(
    server: tuple[str, Flask], pw: Any
) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    _type_zoom(page, "c1", "1.5")
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-replace]').click()
    page.locator("[data-ev2-pk-q]").fill("clock_word")  # the list starts on Weather's category
    page.locator('[data-ev2-pk] [data-widget="clock_word"]').click()
    _wait_for(lambda: _cell(app, PAGE_ID, "c1").plugin == "clock_word", "the swap to be saved")
    page.wait_for_load_state("load")
    cell = _cell(app, PAGE_ID, "c1")
    assert cell.zoom == 1.5  # the pending edit was sent first
    # The new widget's default-on switches were not cleared by a second post.
    assert cell.options.get("show_seconds_dot") is True
    assert cell.options.get("show_tone") is True
    assert cell.options.get("show_phase_badge") is True
    assert not errors
    browser.close()


def test_copy_widget_with_pending_edit(server: tuple[str, Flask], pw: Any) -> None:
    base, app = server
    store = app.config["PAGE_STORE"]
    original = store.get(PAGE_ID)
    empty = Cell(id="c2", x=400, y=0, w=400, h=480)
    store.save(original.model_copy(update={"cells": [original.cells[0], empty]}))
    browser, page, errors = _open(pw, base)
    try:
        _type_zoom(page, "c1", "1.5")
        page.locator('.ev2-cl[data-cell-id="c2"] [data-ev2-row]').click()
        page.locator('[data-ev2-pk] [data-cat="copy"]').click()
        page.locator('[data-ev2-pk] [data-source="c1"]').click()
        page.wait_for_selector('.ev2-cl.open[data-cell-id="c2"][data-widget="weather_now"]')
        copied = _cell(app, PAGE_ID, "c2")
        assert copied.zoom == 1.5
        assert copied.options == _cell(app, PAGE_ID, "c1").options
        assert copied.x == 400
        assert not errors
    finally:
        browser.close()


def test_duplicate_copies_a_pending_edit(server: tuple[str, Flask], pw: Any) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    _type_zoom(page, "c1", "1.5")
    page.locator(
        '.ev2-bar form[data-ev2-after-save] button[aria-label="Duplicate dashboard"]'
    ).click()
    store = app.config["PAGE_STORE"]

    def copied() -> bool:
        return any(p.id != PAGE_ID for p in store.list())

    _wait_for(copied, "the duplicate to exist")
    copy = next(p for p in store.list() if p.id != PAGE_ID)
    left = next(c for c in copy.cells if c.x == 0)  # the copy's cells get new ids
    assert left.plugin == "weather_now"
    assert left.zoom == 1.5
    assert _cell(app, PAGE_ID, "c1").zoom == 1.5
    assert not errors
    browser.close()


def test_padding_preset_saves(server: tuple[str, Flask], pw: Any) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-row]').click()
    page.locator(
        '.ev2-cl[data-cell-id="c1"] details.ev2-adv:has-text("Refresh, taps") summary'
    ).click()
    select = page.locator("#ev2-c1-pad")
    select.select_option("8")
    _wait_for(lambda: _cell(app, PAGE_ID, "c1").padding_override == 8, "the 8 px preset to save")
    select.select_option("")  # back to the dashboard padding
    _wait_for(
        lambda: _cell(app, PAGE_ID, "c1").padding_override is None, "the padding reset to save"
    )
    assert not errors
    browser.close()


@pytest.mark.parametrize("is_new", [False, True])
def test_new_lineup_round_trip_keeps_dashboard_and_returns_to_open_step(
    server: tuple[str, Flask], pw: Any, is_new: bool
) -> None:
    from urllib.parse import parse_qs, urlsplit

    from app import device_service

    base, app = server
    device_service.create_instance(
        devices=app.config["DEVICE_REGISTRY"],
        renderers=app.config["RENDERER_REGISTRY"],
        data_root=app.config["DEVICE_DATA_ROOT"],
        instance_id="hall",
        kind_id="esp32_client",
    )
    store = app.config["PAGE_STORE"]
    original = store.get(PAGE_ID)
    # The new-dashboard case starts on the test display and must ask for one.
    store.save(original.model_copy(update={"device_ids": [] if is_new else ["hall"]}))
    store.save(Page(id="companion", name="Companion", device_ids=["hall"]))
    browser, page, errors = _open(pw, base)
    try:
        if is_new:
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(f"{base}/pages/{PAGE_ID}?new=1", wait_until="domcontentloaded")
            page.wait_for_function("() => window.EV2 && EV2.steps")
        step = "lineup" if is_new else "schedules"
        page.evaluate("key => EV2.steps.open(key)", step)
        page.locator("[data-ev2-lopen]").click()
        page.get_by_role("link", name="Make a new lineup", exact=True).click()
        query = parse_qs(urlsplit(page.url).query)
        assert query["page_id"] == [PAGE_ID]
        assert query.get("display") == (None if is_new else ["hall"])
        target = query["return"][0]
        assert page.locator('[data-fk="f-cancel"]').get_attribute("href") == target
        assert page.get_by_role("link", name="Back to dashboard").get_attribute("href") == target
        page.evaluate("() => sessionStorage.removeItem('ev2-step:full')")
        page.locator('[data-fk="f-cancel"]').click()
        page.wait_for_function("key => EV2.steps.current() === key", arg=step)
        page.locator("[data-ev2-lopen]").click()
        page.get_by_role("link", name="Make a new lineup", exact=True).click()
        page.locator("#dxe-title").fill("Dashboard round trip")
        if is_new:
            page.locator('[data-pick-display="hall"]').click()
        page.locator('[data-when="between"]').click()
        page.locator('[data-time="end"]').fill("16:30")
        page.locator('[data-time="end"]').dispatch_event("change")
        page.locator('[data-goto="3"]').click()
        assert page.locator(f'[data-step="{PAGE_ID}"]').count() == 1
        page.locator("[data-picker]").first.click()
        page.locator('#dxe-picker [data-add="companion"]').click()
        page.locator("[data-add-confirm]").click()
        page.evaluate("() => sessionStorage.removeItem('ev2-step:full')")
        page.locator("[data-create]").click()
        page.wait_for_url(f"**/pages/{PAGE_ID}{'?new=1' if is_new else ''}#{step}")
        page.wait_for_function("key => EV2.steps.current() === key", arg=step)
        joined = page.locator("[data-ev2-joined]")
        assert "Dashboard round trip" in joined.inner_text()
        assert joined.get_by_role("button", name="Remove").count() == 1
        assert store.get(PAGE_ID).device_ids == ["hall"]
        assert not errors
    finally:
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_look_warning_updates_and_reset_keeps_widget_options(
    server: tuple[str, Flask], pw: Any, width: int
) -> None:
    base, app = server
    store = app.config["PAGE_STORE"]
    original = store.get(PAGE_ID)
    cells = [
        c.model_copy(
            update={
                "plugin": "ha_dashboard",
                "options": {"dark_mode": True},
                "theme": "dark",
                "padding_override": 8,
            }
        )
        if c.id == "c1"
        else c
        for c in original.cells
    ]
    store.save(original.model_copy(update={"cells": cells}))
    browser, page, errors = _open(pw, base)
    try:
        page.set_viewport_size({"width": width, "height": 1000})
        page.locator('[data-ev2-toggle="look"]').click()
        box = page.locator("[data-ev2-ovbox]")
        assert "uses its own dark mode" in box.inner_text()
        assert "own padding" in box.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("[data-ev2-resetov]").click()
        _wait_for(
            lambda: (
                _cell(app, PAGE_ID, "c1").padding_override is None
                and _cell(app, PAGE_ID, "c1").theme is None
            ),
            "cell look reset",
            page=page,
        )
        assert _cell(app, PAGE_ID, "c1").options["dark_mode"] is True
        assert "uses its own dark mode" in box.inner_text()
        box.locator('[data-ev2-setting="opt_dark_mode"]').click()
        theme = page.locator('[name="opt_dark_mode"]')
        assert theme.evaluate("el => document.activeElement === el")
        page.locator('label[for="ev2-c1-opt-dark_mode"]').click()
        assert not theme.is_checked()
        _wait_for(
            lambda: _cell(app, PAGE_ID, "c1").options.get("dark_mode") is False,
            "widget dark mode cleared",
            page=page,
        )
        assert box.get_attribute("hidden") is not None
        assert "override" not in page.locator('[data-ev2-sum="look"]').inner_text()
        page.locator('label[for="ev2-c1-opt-dark_mode"]').click()
        assert theme.is_checked()
        page.locator('[data-ev2-toggle="look"]').click()
        assert "uses its own dark mode" in box.inner_text()
        assert "1 widget overrides it" in page.locator('[data-ev2-sum="look"]').inner_text()
        assert not errors
    finally:
        browser.close()


@pytest.mark.parametrize("is_new", [False, True])
def test_unified_lineups_create_return_edit_and_remove_schedule(
    server: tuple[str, Flask], pw: Any, is_new: bool
) -> None:
    from app.state.deck_model import Deck, DeckPage

    base, app = server
    app.config["PAGE_STORE"].save(Page(id="companion", name="Companion"))
    decks = app.config["DECK_STORE"]
    decks.upsert(
        Deck(
            id="rotation",
            name="Rotation",
            pages=[DeckPage(page_id=PAGE_ID), DeckPage(page_id="companion")],
        )
    )
    decks.upsert(
        Deck(
            id="morning",
            name="Morning",
            pages=[DeckPage(page_id=PAGE_ID)],
            advance="timer",
            advance_trigger="daily",
            advance_fires_at="07:00",
            advance_days_of_week=[0, 1, 2, 3, 4],
        )
    )
    browser, page, errors = _open(pw, base)
    try:
        if is_new:
            page.set_viewport_size({"width": 390, "height": 1000})
            page.goto(f"{base}/pages/{PAGE_ID}?new=1#lineup", wait_until="domcontentloaded")
            page.wait_for_function("() => EV2.steps.current() === 'lineup'")
        else:
            page.locator('[data-ev2-toggle="schedules"]').click()
        joined = page.locator("[data-ev2-joined]")
        assert joined.locator("[data-ev2-lrow]").count() == 2
        assert "Schedule · Weekdays at " in joined.locator('[data-ev2-lrow="morning"]').inner_text()
        assert "Lineup · by hand" in joined.locator('[data-ev2-lrow="rotation"]').inner_text()
        assert (
            joined.locator('[data-ev2-lrow="rotation"] a').get_attribute("href")
            == "/decks/rotation/edit"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="New scheduled lineup", exact=True).click()
        dialog = page.locator("#schedule-dialog-new")
        dialog.locator('[name="name"]').fill("Evening schedule")
        with page.expect_navigation():
            dialog.locator('button[type="submit"]').click()
        target = f"/pages/{PAGE_ID}{'?new=1#lineup' if is_new else '#schedules'}"
        assert page.url.endswith(target)
        page.wait_for_function(
            "key => EV2.steps.current() === key", arg="lineup" if is_new else "schedules"
        )
        assert joined.locator("[data-ev2-lrow]").count() == 3
        assert "Evening schedule" in joined.inner_text()
        joined.locator('[data-open-schedule-dialog="schedule-dialog-morning"]').click()
        assert page.locator("#schedule-dialog-morning").is_visible()
        page.locator("#schedule-dialog-morning [data-schedule-dialog-close]").first.click()
        messages = []

        def reject(d):
            messages.append(d.message)
            d.dismiss()

        page.once("dialog", reject)
        joined.locator('[data-ev2-lremove="morning"]').click()
        assert decks.get("morning") is not None
        assert "delete" in messages[0].lower() and "schedule" in messages[0].lower()
        page.once("dialog", lambda d: d.accept())
        with page.expect_navigation():
            joined.locator('[data-ev2-lremove="morning"]').click()
        assert joined.locator('[data-ev2-lrow="morning"]').count() == 0
        assert decks.get("morning") is None
        assert app.config["SCHEDULE_STORE"].get("morning") is None
        assert decks.get("rotation") is not None
        assert not errors
    finally:
        browser.close()


def test_replace_stops_when_the_pending_save_fails(server: tuple[str, Flask], pw: Any) -> None:
    """A failed autosave must not be papered over by Replace, a reload or "Saved"."""
    base, app = server
    browser, page, errors = _open(pw, base)
    failing = {"on": True, "hits": 0}

    def intercept(route: Any) -> None:
        if failing["on"] and route.request.method == "POST":
            failing["hits"] += 1
            time.sleep(0.4)  # still running when Replace asks to flush
            route.fulfill(
                status=500,
                content_type="application/json",
                body='{"ok": false, "message": "boom"}',
            )
        else:
            route.continue_()

    page.route(f"**/pages/{PAGE_ID}/cells/c1", intercept)
    page.evaluate("() => { window.__same_page = true; }")
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-row]').click()
    label = page.locator("#ev2-c1-opt-label")
    label.fill("Trip")
    # Replace blurs the box, which starts the (failing) save, then picks Hourly.
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-replace]').click()
    page.locator("[data-ev2-pk-q]").fill("weather_hourly")
    page.locator('[data-ev2-pk] [data-widget="weather_hourly"]').click()
    page.wait_for_function(
        "() => document.querySelector('[data-ev2-status]').dataset.state === 'error'"
    )
    page.wait_for_timeout(1500)  # a reload, if one were coming, would have happened
    assert page.evaluate("() => window.__same_page === true")  # no reload
    assert page.locator("[data-ev2-status]").get_attribute("data-state") == "error"
    cell = _cell(app, PAGE_ID, "c1")
    assert cell.plugin == "weather_now"
    assert cell.options.get("label") == "Home"
    assert label.input_value() == "Trip"  # the edit is still in the form
    assert page.locator('[data-ev2-pk] [data-widget="weather_hourly"]').is_enabled()

    # Retry once the server is back: the label and the swap both land.
    failing["on"] = False
    page.locator('[data-ev2-pk] [data-widget="weather_hourly"]').click()
    _wait_for(
        lambda: _cell(app, PAGE_ID, "c1").plugin == "weather_hourly",
        "the retry to save",
        page=page,
    )
    assert _cell(app, PAGE_ID, "c1").options.get("label") == "Trip"
    assert not [e for e in errors if "boom" in e]
    browser.close()


# ---------------------------------------------------------------------------
# Phones: real touch emulation (iPhone 15, Pixel 7, a 360px Android)
# ---------------------------------------------------------------------------

PHONES = [
    ("iPhone 15", 393, 852),
    ("Pixel 7", 412, 915),
    ("Pixel 7", 360, 800),
]


@pytest.fixture
def phone_server(tmp_path: Path) -> Iterator[tuple[str, Flask]]:
    """A new dashboard, an edited one and a grey display, with a lineup."""
    from werkzeug.serving import make_server

    from app import device_service
    from app.state.deck_model import Deck, DeckPage

    app: Flask = create_app(
        testing=False,
        data_root=tmp_path / "data",
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    app.config["TESTING"] = True
    settings = app.config["SETTINGS_STORE"]
    settings.patch_section("app", {"onboarded": True})
    settings.patch_section("auth", {"disabled": True})
    for iid, kind in (("hall", "esp32_client"), ("greyish", "visionect_place_and_play_32")):
        device_service.create_instance(
            devices=app.config["DEVICE_REGISTRY"],
            renderers=app.config["RENDERER_REGISTRY"],
            data_root=app.config["DEVICE_DATA_ROOT"],
            instance_id=iid,
            kind_id=kind,
            name=iid.title(),
            orientation="landscape" if iid == "hall" else "portrait",
        )
    store = app.config["PAGE_STORE"]
    store.save(
        Page(
            id="mnew",
            name="New one",
            cells=[Cell(id="a", x=0, y=0, w=400, h=480), Cell(id="b", x=400, y=0, w=400, h=480)],
        )
    )
    store.save(
        Page(
            id="medit",
            name="Edited",
            panel=Panel(w=800, h=480),
            cells=[
                Cell(id="c1", plugin="weather_now", x=0, y=0, w=400, h=480),
                Cell(id="c2", plugin="clock_word", x=400, y=0, w=400, h=480),
            ],
        )
    )
    store.save(
        Page(
            id="mgrey",
            name="Grey",
            device_ids=["greyish"],
            cells=[Cell(id="g1", plugin="clock_word", x=0, y=0, w=400, h=480)],
        )
    )
    app.config["DECK_STORE"].upsert(
        Deck(
            id="rot",
            name="Morning rotation",
            device_ids=["hall"],
            pages=[DeckPage(page_id="medit")],
        )
    )
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}", app
    finally:
        srv.shutdown()
        thread.join(timeout=10)


def _phone(
    pw: Any, name: str, width: int, height: int, scheme: str = "light"
) -> tuple[Any, Any, list[str]]:
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    profile = {k: v for k, v in pw.devices[name].items() if k != "screen"}
    profile["viewport"] = {"width": width, "height": height}
    context = browser.new_context(color_scheme=scheme, **profile)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    return browser, page, errors


def _no_sideways_scroll(page: Any) -> None:
    sizes = page.evaluate(
        "() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]"
    )
    assert sizes[0] <= sizes[1], f"page scrolls sideways: {sizes}"


_SMALL_TARGETS = """() => {
  const out = [];
  const shell = '.brand, .page-footer, footer, nav, [data-shell], header.topbar';
  document.querySelectorAll('button, a[href], input, select, textarea, summary').forEach((e) => {
    if (e.closest(shell) || e.closest('.ev2-sr, dialog')) return;
    if (['hidden', 'checkbox', 'radio'].includes(e.type)) return;
    for (let a = e; a; a = a.parentElement) {
      if (a.hidden || getComputedStyle(a).display === 'none' || getComputedStyle(a).visibility === 'hidden') return;
    }
    const r = e.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return;
    if (r.width < 43.5 || r.height < 43.5)
      out.push((e.className || e.tagName) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.tagName) && !['range', 'color'].includes(e.type)
        && parseFloat(getComputedStyle(e).fontSize) < 16)
      out.push('font<16: ' + (e.id || e.name));
  });
  return out;
}"""


_INPUT_FONTS = """(scope) => {
  const els = [...document.querySelectorAll(scope + ' :is(input, select, textarea)')].filter((e) =>
    !['hidden', 'checkbox', 'radio', 'range', 'color'].includes(e.type) && e.getClientRects().length);
  return {
    n: els.length,
    small: els.filter((e) => parseFloat(getComputedStyle(e).fontSize) < 16)
      .map((e) => (e.id || e.name || e.className) + ' ' + getComputedStyle(e).fontSize),
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("name", "width", "height"), PHONES)
def test_phone_layout_has_no_sideways_scroll_and_44px_targets(
    phone_server: tuple[str, Flask], pw: Any, name: str, width: int, height: int, scheme: str
) -> None:
    base, _app = phone_server
    browser, page, errors = _phone(pw, name, width, height, scheme)
    for url in ("/pages/medit", "/pages/mnew?new=1"):
        page.goto(base + url, wait_until="domcontentloaded")
        page.wait_for_function("() => window.EV2 && window.EV2Preview")
        _no_sideways_scroll(page)
        if "new=1" in url:
            page.locator("[data-ev2-size]").first.scroll_into_view_if_needed()
        small = page.evaluate(_SMALL_TARGETS)
        assert not small, f"{url}: {small}"
    # An open row (its fields come from the shared form macros, which Paper
    # styles at 14px) and the catalog search: 16px type, so iOS doesn't zoom.
    page.goto(base + "/pages/medit", wait_until="domcontentloaded")
    page.wait_for_function("() => window.EV2 && window.EV2Preview")
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-row]').tap()
    page.evaluate(
        "() => document.querySelectorAll('.ev2-cl.open details:not([hidden])')"
        ".forEach((d) => (d.open = true))"
    )
    fonts = page.evaluate(_INPUT_FONTS, ".ev2-cl.open")
    assert fonts["n"] > 3 and not fonts["small"], fonts
    assert page.evaluate(_SMALL_TARGETS) == [], "open row"
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-replace]').tap()
    fonts = page.evaluate(_INPUT_FONTS, "[data-ev2-pk]")
    assert fonts["n"] == 1 and not fonts["small"], fonts
    assert not errors
    browser.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("name", "width", "height"), PHONES)
def test_phone_panel_controls_and_device_tabs_have_touch_targets(
    phone_server: tuple[str, Flask], pw: Any, name: str, width: int, height: int, scheme: str
) -> None:
    import io

    from PIL import Image

    base, app = phone_server
    source = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(source, "PNG")
    browser, page, errors = _phone(pw, name, width, height, scheme)
    try:
        # Controlled image: test the editor's scrolling and controls, not capture timing.
        page.route(
            "**/compose/*/panel.png?*",
            lambda route: route.fulfill(
                status=200, content_type="image/png", body=source.getvalue()
            ),
        )
        page.goto(base + "/pages/mnew?new=1", wait_until="domcontentloaded")
        page.wait_for_function("() => window.EV2 && window.EV2Preview")
        # The longest panel type must stay inside the field on a narrow phone.
        page.locator("[data-ev2-test-type]").evaluate("el => el.value = 'bwry_4'")
        page.locator('[data-ev2pv-mode="panel"]').tap()
        for zoom in ("1", "2", "fit"):
            page.locator(f'[data-ev2pv-zoom="{zoom}"]').tap()
            _no_sideways_scroll(page)
            assert page.evaluate(_SMALL_TARGETS) == []
        glass = page.locator("[data-ev2pv-glass]")
        assert glass.locator("..").bounding_box()["height"] >= 44
        glass.check()
        assert glass.is_checked()

        app.config["DEVICE_REGISTRY"].get("hall").manifest["name"] = (
            "HallwayDisplayWithAnUnbrokenNameThatMustWrap"
        )
        store = app.config["PAGE_STORE"]
        dashboard = store.get("medit").model_copy(update={"device_ids": ["hall", "greyish"]})
        store.save(dashboard)
        page.goto(base + "/pages/medit", wait_until="domcontentloaded")
        page.wait_for_function("() => window.EV2Preview")
        tabs = page.locator("[data-ev2pv-tab]")
        assert tabs.count() == 2
        for tab in tabs.all():
            tab.tap()
            assert tab.locator(".ev2pv-tab-dims").evaluate("el => el.getClientRects().length") == 1
            _no_sideways_scroll(page)
            assert page.evaluate(_SMALL_TARGETS) == []
        assert not errors
    finally:
        browser.close()


def test_phone_new_dashboard_by_touch(phone_server: tuple[str, Flask], pw: Any) -> None:
    base, _app = phone_server
    browser, page, errors = _phone(pw, "iPhone 15", 393, 852)
    page.goto(f"{base}/pages/mnew?new=1", wait_until="domcontentloaded")
    page.wait_for_function("() => window.EV2 && window.EV2Preview")
    # Display: tap a card, a size, and type a custom size with the numeric keypad.
    page.locator('[data-ev2-dev="hall"]').tap()
    page.wait_for_function("() => document.querySelector('#ev2').dataset.usingTest === '0'")
    page.locator('[data-ev2-dev=""]').tap()
    page.wait_for_function("() => document.querySelector('#ev2').dataset.usingTest === '1'")
    width_box = page.locator("#ev2-tw")
    assert width_box.get_attribute("inputmode") == "numeric"
    assert page.locator('[data-ev2-size="1920x1080"]').count() == 1
    # Next: lands focus on the step, and the layout step opens.
    page.locator("[data-ev2-next=display]").tap()
    assert page.locator("#ev2-step-layout").get_attribute("data-state") == "open"
    # A layout preset.
    page.locator("[data-ev2-layout='2x2_grid']").tap()
    page.wait_for_function("() => document.querySelectorAll('.ev2-cl[data-n]').length === 4")
    # Edit on preview: scrolls up to the preview; the preview carries Done drawing.
    page.wait_for_function("() => window.EV2Preview && document.querySelector('.ev2pv-cell')")
    page.locator("[data-ev2-draw]").scroll_into_view_if_needed()
    page.locator("[data-ev2-draw]").tap()
    page.wait_for_function(
        "() => document.getElementById('ev2-preview').getBoundingClientRect().top < 300"
    )
    assert page.locator("[data-ev2pv-done]").is_visible()
    # Split a cell by touch; edit mode survives the reload.
    page.locator(".ev2pv-cell").first.tap()
    page.locator("[data-ev2pv-tool=split-v]").tap()
    page.wait_for_function("() => document.querySelectorAll('.ev2-cl[data-n]').length === 5")
    page.wait_for_function("() => document.querySelector('.ev2pv-overlay.is-edit')")
    # Remove one again.
    page.locator(".ev2pv-cell").first.tap()
    page.once("dialog", lambda d: d.accept())
    page.locator("[data-ev2pv-tool=remove]").tap()
    page.wait_for_function("() => document.querySelectorAll('.ev2-cl[data-n]').length === 4")
    page.locator("[data-ev2pv-done]").tap()
    page.wait_for_function(
        "() => document.querySelector('[data-ev2-draw]').getAttribute('aria-pressed') === 'false'"
    )
    # Widgets: an empty row opens the catalog, which fills the phone.
    page.locator("[data-ev2-next=layout]").scroll_into_view_if_needed()
    page.locator("[data-ev2-next=layout]").tap()
    page.wait_for_function(
        "() => document.querySelector('[data-ev2-pk]') && !document.querySelector('[data-ev2-pk]').hidden"
    )
    box = page.locator("[data-ev2-pk]").bounding_box()
    assert box and box["width"] >= 392 and box["height"] >= 800  # full screen
    chips = page.locator(".ev2-pk-cats")
    assert chips.evaluate("e => getComputedStyle(e).display") == "flex"  # chips, not a side rail
    page.locator("[data-ev2-pk-q]").tap()
    page.keyboard.type("word")
    page.locator('[data-ev2-pk] [data-widget="clock_word"]').tap()
    page.wait_for_function("() => document.querySelector('.ev2-cl[data-widget=\"clock_word\"]')")
    # Look and Lineup by touch.
    page.locator("[data-ev2-next=widgets]").scroll_into_view_if_needed()
    page.locator("[data-ev2-next=widgets]").tap()
    assert page.locator("#ev2-step-look").get_attribute("data-state") == "open"
    page.locator("[data-ev2-next=look]").scroll_into_view_if_needed()
    page.locator("[data-ev2-next=look]").tap()
    page.locator("[data-ev2-lopen]").tap()
    row = page.locator("[data-ev2-ladd]").first
    row.scroll_into_view_if_needed()
    row.tap()
    assert page.locator("[data-ev2-lconfirm]").is_visible()
    page.locator("[data-ev2-lcancel]").tap()
    # Done leaves for the finished editor.
    page.locator("[data-ev2-finish]").tap()
    page.wait_for_function("() => !location.search.includes('new=1')")
    assert not errors
    browser.close()


def test_phone_edge_drag_does_not_scroll_the_page(phone_server: tuple[str, Flask], pw: Any) -> None:
    base, app = phone_server
    browser, page, errors = _phone(pw, "Pixel 7", 412, 915)
    page.goto(f"{base}/pages/medit", wait_until="domcontentloaded")
    page.wait_for_function("() => window.EV2Preview && document.querySelector('.ev2pv-edge')")
    edge = page.locator(".ev2pv-edge--v")
    edge.scroll_into_view_if_needed()
    page.evaluate("() => window.scrollBy(0, 0)")
    lb = edge.bounding_box()
    ob = page.locator(".ev2pv-overlay").bounding_box()
    assert lb and ob
    x0, y = lb["x"] + lb["width"] / 2, lb["y"] + lb["height"] / 2
    x1 = ob["x"] + ob["width"] * 0.25
    scroll_before = page.evaluate("() => window.scrollY")
    cdp = page.context.new_cdp_session(page)

    def touch(kind: str, x: float, yy: float) -> None:
        points = [] if kind == "touchEnd" else [{"x": x, "y": yy}]
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    touch("touchStart", x0, y)
    for k in range(1, 11):
        touch("touchMove", x0 + (x1 - x0) * k / 10, y + 6 * k)  # a little vertical wobble
    touch("touchEnd", x1, y)
    _wait_for(lambda: _cell(app, "medit", "c1").w < 400, "the touch drag to save", page=page)
    assert abs(page.evaluate("() => window.scrollY") - scroll_before) < 3  # the page did not scroll
    assert not errors
    browser.close()


def test_phone_edit_mode_widgets_info_and_bar(phone_server: tuple[str, Flask], pw: Any) -> None:
    base, _app = phone_server
    browser, page, errors = _phone(pw, "iPhone 15", 393, 852)
    page.goto(f"{base}/pages/medit", wait_until="domcontentloaded")
    page.wait_for_function("() => window.EV2 && window.EV2Preview")
    # The tooltip opens by tap, and its button is reachable.
    page.locator("[data-ev2-info]").tap()
    assert page.locator("#ev2-info-pop").is_visible()
    assert page.locator("#ev2-info-pop button").bounding_box()["height"] >= 43.5
    page.mouse.click(20, 500)
    # A row expands, Replace opens the catalog, Look opens and its slider works.
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-row]').tap()
    assert page.locator('.ev2-cl[data-cell-id="c1"]').get_attribute("class").find("open") >= 0
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-replace]').tap()
    assert page.locator("[data-ev2-pk]").is_visible()
    page.locator("[data-ev2-pk-keep]").tap()
    # The bottom bar clears the home indicator and stays below the content it follows.
    bar = page.locator(".ev2-bar").bounding_box()
    assert bar and bar["y"] + bar["height"] <= 852
    # While a text field has the keyboard the bar steps aside.
    page.locator("[data-ev2-name]").tap()
    assert not page.locator(".ev2-bar").is_visible()
    page.locator("body").tap(position={"x": 5, "y": 5})
    assert not errors
    browser.close()


def test_grey_display_preview_is_greyed_like_the_classic_editor(
    phone_server: tuple[str, Flask], pw: Any
) -> None:
    base, _app = phone_server
    browser, page, errors = _phone(pw, "iPhone 15", 393, 852)
    page.goto(f"{base}/pages/mgrey", wait_until="domcontentloaded")
    page.wait_for_function("() => window.EV2Preview && document.querySelector('.ev2pv-canvas')")
    html = page.content()
    assert 'data-gamut="grey16" data-grey-levels="16"' in html
    canvas = page.locator(".ev2pv-canvas")
    assert canvas.get_attribute("data-gamut") == "grey16"
    assert "grayscale" in page.locator(".ev2pv-iframe").evaluate("e => getComputedStyle(e).filter")
    assert not errors
    browser.close()


def test_phone_swap_widgets_with_the_move_buttons(phone_server: tuple[str, Flask], pw: Any) -> None:
    base, app = phone_server
    browser, page, errors = _phone(pw, "iPhone 15", 393, 852)
    page.goto(f"{base}/pages/medit", wait_until="domcontentloaded")
    page.wait_for_function("() => window.EV2 && window.EV2Preview")
    page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-row]').tap()
    button = page.locator('.ev2-cl[data-cell-id="c1"] [data-ev2-move="down"]')
    button.scroll_into_view_if_needed()
    box = button.bounding_box()
    assert box and box["width"] >= 43.5 and box["height"] >= 43.5
    button.tap()
    _wait_for(
        lambda: _cell(app, "medit", "c1").plugin == "clock_word", "the swap to save", page=page
    )
    assert _cell(app, "medit", "c2").plugin == "weather_now"
    assert not errors
    browser.close()


def test_done_drawing_reads_on_its_own_background(server: tuple[str, Flask], pw: Any) -> None:
    # #607: the editor's button reset and the shell's button:hover outranked
    # the bare class, so Done drawing was black on black, and black on white
    # under the pointer.
    base, _app = server
    browser, page, errors = _open(pw, base)
    try:
        page.locator('[data-ev2-toggle="layout"]').click()
        page.locator("[data-ev2-draw]").click()
        done = page.locator("[data-ev2pv-done]")
        done.wait_for(state="visible")
        js = "el => { const s = getComputedStyle(el); return [s.color, s.backgroundColor]; }"
        idle = done.evaluate(js)
        draw = page.locator("[data-ev2-draw]").evaluate(js)
        assert idle[0] != idle[1], idle
        # The same pair as the pressed Edit on preview beside it.
        assert idle == draw, (idle, draw)
        done.hover()
        hovered = done.evaluate(js)
        assert hovered == idle, (hovered, idle)
        assert not errors, errors
    finally:
        browser.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_companion_draft_followup_and_save(server, pw, width, monkeypatch):
    from unittest.mock import Mock

    from app import ada, tess_draft

    ha = Mock()

    def task(*args, **kwargs):
        widgets = "clock_word,calendar_day"
        if "add sunrise" in kwargs["data"]["instructions"]:
            widgets += ",clock_sunrise_sunset"
        return {
            "service_response": {
                "data": {
                    "message": "The preview includes Word clock",
                    "widgets": widgets,
                    "theme": "light",
                    "style": "bento",
                    "layout": "focus",
                }
            }
        }

    ha.call_service_with_response = task
    monkeypatch.setattr(tess_draft, "home", lambda: (ha, {"ai_task.test": "Test"}))
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "")
    from playwright.sync_api import expect

    base, app = server
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
        page.set_default_timeout(7000)
        page.goto(base + "/onboarding/agent")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator("#ada-launch")).to_have_count(0)
        page.evaluate("localStorage.setItem('tesserae-chat:/agent/ada/chat:provider', 'local')")
        page.locator("[data-chat-toggle] button").click()
        tile = page.locator("#ada-launch .companion-agent")
        expect(tile).to_be_visible()
        expect(page.locator("#ada-launch")).to_have_attribute("aria-label", "Chat with Tess")
        expect(page.locator("[data-cat], .companion-cat")).to_have_count(0)
        switch = page.locator(".wizard [data-tess-cat-toggle]")
        expect(switch).to_have_attribute("aria-checked", "false")
        expect(tile.locator(".tess-cat")).to_be_hidden()
        expect(tile.locator(".tess-whiskers")).to_be_hidden()
        expect(tile.locator(".tess-mouth")).to_have_count(0)
        # Reduced motion should open on the face without starting the logo morph.
        expect(tile.locator(".agent-eyes path")).to_have_count(2)
        assert (
            tile.evaluate("svg => svg.querySelector('.agent-eyes path:last-child').getBBox().x")
            == 157
        )
        expect(tile.locator(".agent-gaze")).to_have_css("animation-name", "none")
        assert tile.evaluate("svg => getComputedStyle(svg).padding") == "0px"
        switch.click()
        expect(tile.locator(".tess-ears")).to_be_visible()
        expect(tile.locator(".tess-ears")).to_have_css("animation-name", "none")
        expect(tile.locator(".tess-tail")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator(".wizard [data-ada-open]").click()
        expect(page.locator("#ada-title")).to_have_text("Tess")
        provider = page.locator("#ada [data-provider]")
        expect(provider).to_be_visible()
        expect(provider).to_have_value("")
        expect(provider.locator("option[value=local]")).to_have_count(0)
        expect(page.locator("#ada-input")).to_be_hidden()
        provider.select_option("ha")
        page.locator("#ada [data-task]").select_option("ai_task.test")
        page.locator("#ada-return").click()
        entry = page.locator("#ada-input")
        entry.fill("Word clock and agenda")
        entry.press("Enter")
        frame = page.frame_locator("#ada-stage iframe")
        expect(frame.locator('[data-plugin="clock_word"]')).to_be_visible()
        expect(page.locator(".ada-assistant")).to_contain_text("The preview includes Word clock")
        page.locator("#ada-config").click()
        expect(page.locator("#ada [data-tess-cat-toggle]")).to_have_attribute(
            "aria-checked", "true"
        )
        expect(page.locator("#ada-title")).to_have_text("Tess")
        page.locator("#ada-return").click()
        entry.fill("add sunrise")
        entry.press("Enter")
        expect(frame.locator('[data-plugin="clock_sunrise_sunset"]')).to_be_visible()
        expect(frame.locator('[data-plugin="clock_word"]')).to_be_visible()
        store = app.config["PAGE_STORE"]
        assert len(store.list()) == 1
        if width == 1280:
            page.evaluate("localStorage.setItem('tesserae-agent-follow', 'off')")
        page.locator("#ada-save").click()
        if width == 1280:
            expect(page.locator("#ada-edit")).to_be_visible()
            expect(page.locator("#ada-canvas")).to_have_count(0)
            page.locator("#ada-edit").click()
        expect(page.locator("#ada-canvas")).to_have_class("is-ready")
        expect(page.locator("#ada-draft")).to_be_hidden()
        expect(page.locator("#ada-window")).to_be_visible()
        saved = store.get(page.locator("#ada-edit").get_attribute("href").split("/")[-1])
        assert saved.layout_kind == "canvas" and len(saved.canvas.els) == 3 and not saved.cells
        assert len(store.list()) == 2
        assert store.get(PAGE_ID).name == "Full editor"
        page.locator("#ada-config").click()
        page.locator("#ada [data-provider]").select_option("openai")
        expect(page.locator("#ada-log p")).to_have_count(0)
        expect(page.locator("#ada-draft")).to_be_hidden()
        page.locator("#ada [data-provider]").select_option("anthropic")
        field = page.locator("#ada").get_by_label("Anthropic API key")
        expect(field).to_have_attribute("type", "password")
        expect(page.locator("#ada [data-privacy]")).to_contain_text("Anthropic receives")
        field.fill("sk-ant-test")
        page.locator("#ada [data-provider]").select_option("openai")
        expect(page.locator("#ada").get_by_label("OpenAI API key")).to_have_value("")
        page.locator("#ada [data-provider]").select_option("anthropic")
        expect(field).to_have_value("")
        expect(page.locator(".wizard [data-provider]")).to_have_value("anthropic")
        page.locator("#ada [data-provider]").select_option("ha")
        page.locator("#ada [data-task]").select_option("ai_task.test")
        page.keyboard.press("Escape")
        page.goto(base + "/displays")
        expect(page.locator("#ada-launch")).to_have_attribute("aria-label", "Chat with Tess")
        expect(tile.locator(".tess-ears")).to_be_visible()
        page.locator("#ada-launch").click()
        page.locator("#ada-config").click()
        page.locator("#ada [data-tess-cat-toggle]").click()
        expect(page.locator("#ada header .tess-cat")).to_be_hidden()
        expect(tile.locator(".tess-whiskers")).to_be_hidden()
        expect(tile.locator(".agent-eyes path").first).to_have_css("fill", "rgb(255, 253, 248)")
    finally:
        browser.close()


def test_companion_agent_expressions(server, pw, monkeypatch):
    from app import ada

    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "fake")
    monkeypatch.setattr(ada, "_openai", lambda *args: {"message": "Ready.", "widgets": ""})
    from playwright.sync_api import expect

    base, _ = server
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(reduced_motion="no-preference")
        page.goto(base + "/onboarding/agent")
        page.locator("[data-chat-toggle] button").click()
        tile = page.locator("#ada-launch .companion-agent")
        expect(tile).to_be_visible()
        # Sample the real morph without relying on wall-clock frame timing.
        start = tile.evaluate("""svg => {
          svg.pauseAnimations();
          return svg.querySelector("animate").getStartTime();
        }""")
        frames = tile.evaluate(
            """(svg, start) => {
          return [0, 1.3, 3.1].map(t => {
            svg.setCurrentTime(start + t);
            const outline = svg.querySelector(".agent-shell");
            const view = svg.viewBox.animVal;
            const box = outline.getBBox();
            return [view.width, outline.rx.animVal.value,
                    box.x + box.width / 2 - (view.x + view.width / 2),
                    box.y + box.height / 2 - (view.y + view.height / 2)];
          });
        }""",
            start,
        )
        assert [frame[0] for frame in frames] == [256, 316, 316]
        assert [frame[1] for frame in frames] == [72, 128, 128]
        for _, _, dx, dy in frames:
            assert (dx, dy) == pytest.approx((0, 0), abs=0.01)
        # The two tiles retain their colours, and the face turns toward the pointer.
        eyes = tile.locator(".agent-eyes path")
        expect(eyes.first).to_have_css("fill", "rgb(255, 253, 248)")
        expect(eyes.last).to_have_css("fill", "rgb(255, 85, 69)")
        button = page.locator("#ada-launch")
        page.mouse.move(40, 40)
        expect(button).to_have_attribute("data-tracking", "")
        page.wait_for_function("""() => {
          const gaze = document.querySelector('#ada-launch .agent-gaze');
          const turn = new DOMMatrix(getComputedStyle(gaze).transform);
          return turn.m41 < -10 && turn.m42 < -5;
        }""")
        page.locator(".wizard [data-tess-cat-toggle]").click()
        expect(page.locator("[data-expression-picker]")).to_have_count(0)
        preview = page.locator(".wizard .tess-appearance svg")
        for cat in (preview, tile):
            expect(cat.locator(".tess-mouth, .tess-tail")).to_have_count(0)
            expect(cat.locator(".tess-ears path:visible")).to_have_count(2)
            expect(cat.locator(".agent-gaze .tess-whiskers")).to_be_visible()
            expect(cat.locator(".tess-whiskers")).to_have_css("stroke", "rgb(255, 253, 248)")
            expect(cat.locator(".agent-eyes path").first).to_have_css("fill", "rgb(255, 85, 69)")
            expect(cat.locator(".agent-eyes path").last).to_have_css("fill", "rgb(255, 85, 69)")
        # Cat mode still starts with the two original logo tiles before the blink.
        tile.evaluate("(svg, t) => svg.setCurrentTime(t)", start + 0.2)
        expect(eyes.first).to_have_css("fill", "rgb(255, 253, 248)")
        expect(eyes.last).to_have_css("fill", "rgb(208, 73, 60)")
        expect(tile.locator(".tess-whiskers")).to_have_css("opacity", "0")
        tile.evaluate("(svg, t) => svg.setCurrentTime(t)", start + 1.3)
        expect(eyes.first).to_have_css("fill", "rgb(255, 85, 69)")
        expect(tile.locator(".tess-whiskers")).to_have_css("opacity", "1")
        # The ears follow behind the eyes.
        page.mouse.move(55, 80)
        page.wait_for_function("""() => {
          const svg = document.querySelector('#ada-launch svg');
          const x = part => new DOMMatrix(getComputedStyle(svg.querySelector(part)).transform).m41;
          return x('.agent-gaze') < x('.tess-ears') && x('.tess-ears') < -2;
        }""")
        reaction = preview.get_attribute("data-expression")
        expect(preview).not_to_have_attribute("data-expression", reaction)
        page.emulate_media(reduced_motion="reduce")
        expect(button).not_to_have_attribute("data-tracking", "")
        expect(tile.locator(".agent-gaze")).to_have_css("transform", "none")
        expect(tile.locator(".tess-ears")).to_have_css("transform", "none")
        expect(preview).to_have_attribute("data-expression", "neutral")
        expect(tile.locator(".agent-eyes")).to_have_css("animation-name", "none")
        button.click()
        expect(page.locator("#ada-title")).to_have_text("Tess")
        expect(page.locator("#ada-greeting")).to_contain_text("I’m Tess")
        expect(page.locator("#ada-source")).to_have_text("Provider setup")
        page.locator("#ada [data-provider]").select_option("openai")
        page.locator("#ada-return").click()
        expect(page.locator("#ada-source")).to_have_text("GPT-4.1 mini · Canvas drafts")
        face = page.locator("#ada-window header .companion-agent")
        entry = page.locator("#ada-input")
        for sample, mood in [
            ("Weather?", "confused"),
            ("Hey!", "excited"),
            ("😂", "laughing"),
            ("❤️", "shy"),
            ("Weather", "curious"),
        ]:
            entry.fill(sample)
            expect(face).to_have_attribute("data-expression", mood)
            expect(face.locator(".agent-eyes path:visible")).to_have_count(2)
        page.evaluate("""() => {
          const send = window.fetch;
          window.fetch = () => {
            window.fetch = send;
            return new Promise(resolve => { window.reply = resolve; });
          };
        }""")
        entry.press("Enter")
        expect(face).to_have_attribute("data-expression", "thinking")
        expect(face.locator(".agent-eyes path:visible")).to_have_count(2)
        page.evaluate("reply(Response.json({error: 'Try again'}, {status: 503}))")
        expect(face).to_have_attribute("data-expression", "sad")
        expect(entry).to_have_value("Weather")
        entry.press("Enter")
        expect(face).to_have_attribute("data-expression", "happy")
        expect(face.locator(".agent-eyes path:visible")).to_have_count(2)
        page.locator("#ada-close").click()
        expect(tile.locator(".agent-gaze > g:visible")).to_have_count(1)
        expect(tile.locator(".agent-eyes path:visible")).to_have_count(2)
        button.click()
        page.locator("#ada-new").click()
        expect(face.locator(".agent-eyes")).to_be_visible()
    finally:
        browser.close()


def test_companion_local_models_setup_and_chat(server, pw, monkeypatch):
    import json

    from playwright.sync_api import expect

    from app import tess_local

    def local(url, key, payload=None):
        assert url == "http://127.0.0.1:11434/v1"
        assert key == "fixture-only"
        if payload is None:
            return {"data": [{"id": "first"}, {"id": "second:8b"}]}
        assert payload["model"] == "second:8b"
        prompt = json.loads(payload["messages"][-1]["content"])["request"]
        assert prompt in ("Connection test", "Hello")
        text = json.dumps(
            {
                "message": "Local model connected.",
                "widgets": "",
                "layout": "",
                "theme": "",
                "style": "",
            }
        )
        return {"choices": [{"message": {"role": "assistant", "content": text}}]}

    monkeypatch.setattr(tess_local, "_request", local)
    base, _ = server
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(base + "/onboarding/agent")
        page.locator("[data-chat-toggle] button").click()
        wizard = page.locator(".wizard")
        wizard.locator("[data-provider]").select_option("local_model")
        expect(wizard.locator("[data-key-form]")).to_be_hidden()
        preset = wizard.locator("[data-local-preset]")
        preset.select_option(label="LM Studio")
        expect(wizard.locator("[data-local-url]")).to_have_value("http://127.0.0.1:1234")
        preset.select_option(label="Ollama")
        wizard.locator("[data-local-key]").fill("fixture-only")
        wizard.get_by_role("button", name="Connect and save").click()
        models = wizard.get_by_label("Local chat model")
        expect(models).to_have_value("first")
        models.select_option("second:8b")
        wizard.locator("[data-local-test]").click()
        expect(wizard.locator("[data-settings-status]")).to_contain_text(
            "structured reply from second:8b"
        )
        expect(page.locator("#ada [data-local-model]")).to_have_value("second:8b")
        assert "fixture-only" not in page.evaluate("JSON.stringify(localStorage)")
        page.reload()
        expect(models).to_have_value("second:8b")
        wizard.locator("[data-ada-open]").click()
        expect(page.locator("#ada-source")).to_have_text("second:8b · Canvas drafts")
        page.locator("#ada-input").fill("Hello")
        page.locator("#ada-input").press("Enter")
        expect(page.locator(".ada-assistant")).to_have_text("Local model connected.")
        page.locator("#ada-config").click()
        expect(page.locator("#ada [data-local-host]")).to_have_text("http://127.0.0.1:11434/v1")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#ada [data-local-remove]").click()
        expect(page.locator("#ada [data-local-form]")).to_be_visible()
        expect(page.locator("#ada [data-local-key]")).to_have_value("")
        page.locator("#ada [data-provider]").select_option("anthropic")
        expect(page.locator("#ada [data-key-form]")).to_be_visible()
        expect(page.locator("#ada [data-local-form]")).to_be_hidden()
    finally:
        browser.close()


def test_companion_anthropic_setup_and_chat(server, pw, monkeypatch):
    import json

    from playwright.sync_api import expect

    from app import ada

    def claude(key, payload=None):
        assert key == "sk-ant-fixture"
        if payload is None:
            return {
                "data": [
                    {"id": "claude-fable-5-2", "display_name": "Claude Fable 5.2"},
                    {"id": ada.ANTHROPIC_MODEL, "display_name": "Claude Haiku 5.5"},
                    {"id": "claude-sonnet-4-6", "display_name": "Claude Sonnet 4.6"},
                ]
            }
        assert payload["model"] == "claude-fable-5-2"
        prompt = json.loads(payload["messages"][0]["content"])["request"]
        if prompt == "Try again":
            return {
                "type": "error",
                "error": {"type": "rate_limit_error", "message": "private details"},
            }
        assert prompt == "Hello"
        return {
            "stop_reason": "end_turn",
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({"message": "Hello from Claude.", "widgets": ""}),
                }
            ],
        }

    monkeypatch.setattr(ada, "_anthropic_request", claude)
    base, _ = server
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(base + "/onboarding/agent")
        page.locator("[data-chat-toggle] button").click()
        wizard = page.locator(".wizard")
        wizard.locator("[data-provider]").select_option("anthropic")
        wizard.get_by_label("Anthropic API key").fill("sk-ant-fixture")
        wizard.get_by_role("button", name="Verify and save").click()
        expect(wizard.locator("[data-settings-status]")).to_have_text("Key verified and saved.")
        picker = wizard.get_by_label("Claude model")
        expect(picker).to_have_value(ada.ANTHROPIC_MODEL)
        picker.select_option(label="Claude Fable 5.2")
        expect(page.locator("#ada [data-claude-model]")).to_have_value("claude-fable-5-2")
        assert "sk-ant-fixture" not in page.evaluate("JSON.stringify(localStorage)")
        page.reload()
        expect(wizard.locator("[data-remove-key]")).to_be_visible()
        wizard.locator("[data-ada-open]").click()
        expect(picker).to_have_value("claude-fable-5-2")
        expect(page.locator("#ada-source")).to_have_text("Claude Fable 5.2 · Canvas drafts")
        page.locator("#ada-input").fill("Hello")
        page.locator("#ada-input").press("Enter")
        expect(page.locator(".ada-assistant")).to_have_text("Hello from Claude.")
        page.locator("#ada-input").fill("Try again")
        page.locator("#ada-input").press("Enter")
        expect(page.locator("#ada-status")).to_contain_text("rate limit")
        expect(page.locator("#ada")).not_to_contain_text("private details")
        page.locator("#ada-config").click()
        page.locator("#ada [data-remove-key]").click()
        expect(page.locator("#ada").get_by_label("Anthropic API key")).to_have_value("")
        expect(wizard.locator("[data-remove-key]")).to_be_hidden()
    finally:
        browser.close()


def test_companion_openai_test_pair_and_mcp_confirmation(server, pw, monkeypatch):
    import json

    from playwright.sync_api import expect

    from app import ada

    base, app = server
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "")
    requests = []

    def openai(payload, *, key=None):
        requests.append(payload)
        if "tools" not in payload:
            assert json.loads(payload["input"]) == {"request": "Connection test"}
            output = {k: "" for k in ada.FIELDS}
            output["message"] = "OK"
            return {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(output)}],
                    }
                ]
            }
        if payload["input"][-1].get("content", "").endswith("What is open?"):
            return {
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {"type": "output_text", "text": payload["input"][-1]["content"]}
                        ],
                    }
                ]
            }
        if payload["input"][-1].get("type") == "function_call_output":
            result = json.loads(payload["input"][-1]["output"])
            if payload["input"][-2]["name"] == "create_canvas_page":
                assert result["name"] == "Kitchen"
                element = {
                    "id": "hello",
                    "kind": "text",
                    "text": "Breakfast",
                    "x": 10,
                    "y": 20,
                    "w": 300,
                    "h": 80,
                }
                return {
                    "output": [
                        {
                            "type": "function_call",
                            "name": "add_element",
                            "arguments": json.dumps({"page_id": result["id"], "element": element}),
                            "call_id": "def",
                        }
                    ]
                }
            assert result["element_id"] == "hello"
            return {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "Created Kitchen."}],
                    }
                ]
            }
        return {
            "output": [
                {
                    "type": "function_call",
                    "name": "create_canvas_page",
                    "arguments": json.dumps({"name": "Kitchen"}),
                    "call_id": "abc",
                }
            ]
        }

    monkeypatch.setattr(ada, "openai_request", openai)
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_default_timeout(8000)
        page.goto(base + "/onboarding/agent")
        page.locator("[data-chat-toggle] button").click()
        wizard = page.locator(".wizard")
        wizard.locator("[data-provider]").select_option("openai")
        picker = wizard.get_by_label("OpenAI model")
        expect(picker).to_have_value("gpt-4.1-mini")
        picker.select_option("gpt-5.4-mini")
        expect(wizard.locator("[data-astra-cost]")).to_be_hidden()
        picker.select_option(label="GPT-6.3 Astra")
        expect(wizard.locator("[data-astra-cost]")).to_be_visible()
        wizard.get_by_label("OpenAI API key").fill("sk-fixture")
        wizard.get_by_role("button", name="Test chat and save").click()
        status = wizard.locator("[data-settings-status]")
        expect(status).to_contain_text("Key saved")
        expect(wizard.locator("[data-tool-token]")).to_have_value("")
        wizard.locator("[data-test-chat]").click()
        expect(status).to_have_text("Tess received a reply from GPT-6.3 Astra.")
        page.reload()
        expect(picker).to_have_value("gpt-6.3-astra")
        assert len(requests) == 2
        wizard.locator("[data-ada-open]").click()
        page.get_by_role("button", name="How do I pair a display?").click()
        expect(page.locator(".ada-assistant")).to_contain_text("USB setup")
        assert len(requests) == 2
        entry = page.locator("#ada-input")
        prompt = "Build a dynamic horizon on the left, weather and agenda on the right"
        entry.fill(prompt)
        entry.press("Enter")
        expect(page.locator("#ada-setup-tools")).to_be_visible()
        expect(page.locator("#ada-draft")).to_be_hidden()
        correction = "No, build this in the Canvas editor using an HTML element"
        entry.fill(correction)
        entry.press("Enter")
        expect(page.locator(".ada-assistant").last).to_contain_text("Code element")
        expect(page.locator(".ada-assistant")).to_have_count(3)
        page.locator("#ada-setup-tools").click()
        page.locator("#ada [data-tool-token]").select_option("new")
        expect(page.locator("#ada-source")).to_have_text("GPT-6.3 Astra · MCP")
        expect(page.locator(".ada-assistant")).to_have_count(0)
        expect(entry).to_have_value(prompt + "\n" + correction)
        assert len(requests) == 2
        for action in ("deny", "approve"):
            entry.fill("Create a canvas named Kitchen")
            entry.press("Enter")
            expect(page.locator("#ada-review")).to_be_visible()
            expect(page.locator("#ada-args")).to_contain_text("Kitchen")
            assert len(app.config["PAGE_STORE"].list()) == 1
            page.locator("#ada-" + action).click()
            if action == "approve":
                expect(page.locator("#ada-operation")).to_have_text("Add element")
                expect(page.locator("#ada-canvas")).to_have_class("is-ready")
                editor = page.frame_locator("#ada-canvas")
                expect(editor.locator("#panels-title")).to_have_text("Kitchen")
                expect(editor.locator("#ada-launch")).to_have_count(0)
                page.locator("#ada-approve").click()
                expect(editor.locator("#panels-artboard")).to_contain_text("Breakfast")
            else:
                expect(page.locator("#ada-canvas")).to_have_count(0)
            expect(page.locator("#ada-review")).to_be_hidden()
            expect(page.locator("#ada-new")).to_be_enabled()
        expect(page.locator(".ada-assistant")).to_have_text("Created Kitchen.")
        link = page.locator("#ada-log a")
        expect(link).to_have_text("Open in Canvas")
        assert "/canvas/c/" in link.get_attribute("href")
        expect(page).to_have_url(base + link.get_attribute("href"))
        assert len(page.context.pages) == 1
        expect(link).to_be_hidden()
        editor.locator("#panels-back").click()
        expect(page).to_have_url(base + "/onboarding/agent")
        expect(link).to_be_visible()
        page.go_forward()
        expect(page.locator("#ada-canvas")).to_have_class("is-ready")
        expect(page.locator(".ada-assistant")).to_have_text("Created Kitchen.")
        entry.press("Escape")
        expect(page.locator("#ada-window")).to_be_hidden()
        expect(page.locator("#ada-canvas")).to_be_visible()
        page.locator("#ada-launch").click()
        expect(page.locator(".ada-assistant")).to_have_text("Created Kitchen.")
        entry.fill("What is open?")
        entry.press("Enter")
        expect(page.locator(".ada-assistant").last).to_contain_text(page.url.split("/")[-1])
        page.reload()
        expect(page.locator("#ada-launch")).to_be_visible()
        expect(page.locator("#ada-canvas")).to_have_count(0)
        page.locator("#ada-launch").click()
        entry.fill("What is open?")
        entry.press("Enter")
        expect(page.locator(".ada-assistant")).to_contain_text(page.url.split("/")[-1])
        assert len(app.config["PAGE_STORE"].list()) == 2
        assert all(r["model"] == "gpt-6.3-astra" for r in requests)
        assert "sk-fixture" not in page.evaluate("JSON.stringify(localStorage)")
    finally:
        browser.close()


def test_companion_auto_approve_is_scoped_to_one_open_chat(server, pw, monkeypatch):
    import json

    from playwright.sync_api import expect

    from app import ada, tess_tools

    base, app = server
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True})
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "fake")
    actions = [
        ("set_canvas_background", {"page_id": "demo", "prompt": "Mountains"}),
        ("push_to_device", {"page_id": "demo", "device_ids": ["hall"]}),
        ("delete_canvas_page", {"page_id": "demo"}),
        ("delete_canvas_page", {"page_id": "second"}),
    ]
    performed = []
    release = threading.Event()

    def openai(payload, **kwargs):
        if len(performed) == 3:
            assert release.wait(12)
        name, args = actions[len(performed)]
        return {
            "output": [
                {
                    "type": "function_call",
                    "call_id": str(len(performed)),
                    "name": name,
                    "arguments": json.dumps(args),
                }
            ]
        }

    def fake_tool(name, args):
        performed.append((name, args))
        return '{"ok":true}', ""

    monkeypatch.setattr(ada, "openai_request", openai)
    monkeypatch.setattr(tess_tools, "run", fake_tool)
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": 375, "height": 750})
        page.set_default_timeout(7000)
        page.goto(base + "/onboarding/agent")
        page.locator("[data-chat-toggle] button").click()
        page.locator(".wizard [data-provider]").select_option("openai")
        page.locator(".wizard [data-tool-token]").select_option("new")
        expect(page.locator(".wizard [data-settings-status]")).to_contain_text("MCP tools enabled")
        page.locator(".wizard [data-ada-open]").click()
        switch = page.locator("#ada-auto")
        expect(switch).to_have_attribute("aria-checked", "false")
        page.locator("#ada-input").fill("Test the background, send and delete tools")
        page.locator("#ada-input").press("Enter")
        expect(page.locator("#ada-review")).to_be_visible()
        switch.click()
        expect(page.locator("#ada-warning")).to_contain_text("incurring charges")
        page.locator("#ada-manual").click()
        assert not performed
        switch.click()
        page.locator("#ada-allow").click()
        expect(switch).to_have_attribute("aria-checked", "true")
        expect(page.locator(".ada-step").filter(has_text="auto-approved")).to_have_count(3)
        assert performed == actions[:3]
        switch.click()
        release.set()
        expect(page.locator("#ada-args")).to_contain_text("second")
        page.locator("#ada-deny").click()
        expect(page.locator("#ada-new")).to_be_enabled()
        assert performed == actions[:3]
        for reset in ("new", "close", "reload"):
            switch.click()
            page.locator("#ada-allow").click()
            expect(switch).to_have_attribute("aria-checked", "true")
            if reset == "reload":
                page.reload()
                expect(page.locator("#ada-source")).to_have_text("GPT-4.1 mini · MCP")
                page.locator("#ada-launch").click()
            else:
                page.locator("#ada-" + reset).click()
                if reset == "close":
                    page.locator("#ada-launch").click()
            expect(switch).to_have_attribute("aria-checked", "false")
    finally:
        release.set()
        browser.close()


def test_companion_markdown_reply_previews_and_followup(server, pw, monkeypatch):
    import json

    from playwright.sync_api import expect

    from app import ada

    diagram = "┌──────┐\n│ Home│\n└──────┘"
    aligned = diagram.replace("Home│", "Home │")
    reply = (
        "## HomeOS 95\n\nA **classic** PC with `<touch>`.\n\n"
        "- Lights\n- *Climate*\n\n"
        f"```text\n{diagram}\n```\n\n"
        "| Room | Power |\n| --- | --- |\n| Kitchen | 20 W |\n\n"
        "<img src=x onerror=alert(1)>\n\n[unsafe](javascript:alert(1))\n\n"
        "![remote](https://example.invalid/tracker)\n\n[Docs](https://example.org)\n\n"
        + "More detail. " * 130
        + "**Finished.**"
    )

    def respond(instructions, context, model):
        history = json.loads(context)["history"]
        if history:
            assert history[-1]["text"] == reply
            return {"message": "Revised.", "widgets": ""}
        return {"message": reply, "widgets": ""}

    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "fake")
    monkeypatch.setattr(ada, "_openai", respond)
    base, _ = server
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": 390, "height": 844}, color_scheme="dark")
        page.goto(base + "/onboarding/agent")
        page.locator("[data-chat-toggle] button").click()
        page.locator(".wizard [data-provider]").select_option("openai")
        page.locator(".wizard [data-ada-open]").click()
        entry = page.locator("#ada-input")
        entry.fill("Show **this** concept")
        entry.press("Enter")
        answer = page.locator(".ada-assistant")
        expect(page.locator(".ada-user")).to_have_text("Show **this** concept")
        expect(answer.locator("h3")).to_have_text("HomeOS 95")
        expect(answer.locator("strong")).to_have_text(["classic", "Finished."])
        expect(answer.locator("li em")).to_have_text("Climate")
        expect(answer.locator("td")).to_have_text(["Kitchen", "20 W"])
        expect(answer.locator("code")).to_have_text("<touch>")
        expect(answer.locator("img, script, iframe")).to_have_count(0)
        expect(answer.locator("a")).to_have_attribute("href", "https://example.org")
        expect(answer.locator("pre")).to_have_css("white-space", "pre")
        assert answer.locator("pre").text_content() == aligned
        page.evaluate("""Object.defineProperty(navigator, "clipboard", {
            value: { writeText: async text => { window.copied = text; } }
        })""")
        page.get_by_role("button", name="Copy to clipboard").click()
        assert page.evaluate("window.copied") == diagram
        page.get_by_role("button", name="Expand preview").click()
        expect(page.locator("dialog[open] pre")).to_have_text(aligned)
        page.keyboard.press("Escape")
        expect(page.locator("dialog[open]")).to_have_count(0)
        expect(entry).to_be_visible()
        entry.fill("Revise it")
        entry.press("Enter")
        expect(answer.last).to_have_text("Revised.")
    finally:
        browser.close()


@pytest.mark.parametrize(
    "device,width,height",
    [*PHONES, ("iPhone 15", 390, 844), ("iPhone 15", 320, 568), ("iPhone 15", 852, 393)],
)
def test_companion_phone_navigation_and_keyboard(
    phone_server, pw, monkeypatch, device, width, height
):
    from playwright.sync_api import expect

    from app import ada

    base, app = phone_server
    app.config["SETTINGS_STORE"].patch_section("app", {"whats_new_off": True})
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "fake")
    monkeypatch.setattr(ada, "_openai", lambda *args: {"message": "**Done**", "widgets": ""})
    browser, page, errors = _phone(
        pw, device, width, height, "dark" if width in (320, 412) else "light"
    )
    try:
        page.context.add_cookies([{"name": "tesserae_chat", "value": "1", "url": base}])
        page.add_init_script(
            "if (window === top) localStorage.setItem('tesserae-chat:/agent/ada/chat:provider','openai')"
        )
        page.goto(base + "/displays")
        page.wait_for_function(
            "document.querySelector('#ada-source').textContent.includes('Canvas drafts')"
        )
        tabs = page.locator("[data-tabbar]")
        launcher = page.locator(".topbar #ada-launch")
        expect(launcher).to_be_visible()
        expect(tabs.locator("[aria-current=page]")).to_have_text("Displays")
        assert tabs.locator("a, button").evaluate_all("""tabs => tabs.length === 5 && tabs.every(t=>{
            const r = t.getBoundingClientRect();
            return r.height >= 44 && r.width >= 44 && t.scrollWidth <= t.clientWidth &&
                t.contains(document.elementFromPoint(r.left + r.width/2, r.top + r.height/2));
        })""")
        more = tabs.locator("[data-more-toggle]")
        more.tap()
        expect(page.locator("#primary-nav")).to_be_visible()
        expect(more).to_have_attribute("aria-expanded", "true")
        expect(more.locator(".ph-x")).to_be_visible()
        page.keyboard.press("Escape")
        expect(more).to_be_focused()
        expect(page.locator("#primary-nav")).to_be_hidden()
        page.evaluate("window.scrollTo(0,380)")
        scroll = page.evaluate("window.scrollY")
        launcher.tap()
        expect(tabs).to_be_hidden()
        entry = page.locator("#ada-input")
        expect(entry).not_to_be_focused()
        entry.tap()
        entry.fill("Build this")
        # Mobile Safari pans the visual viewport without changing the layout viewport.
        visible = min(height - 100, 202 if width > height else 390)
        page.evaluate(
            """height => {
            for (const [key, value] of Object.entries({height, offsetTop: 30})) {
                Object.defineProperty(visualViewport, key, {value, configurable:true});
            }
            visualViewport.dispatchEvent(new Event('resize'));
        }""",
            visible,
        )
        for selector in ("#ada-close", "#ada-input", "#ada-send", "#ada-disclosure"):
            assert page.locator(selector).evaluate(
                """(el,height)=>{
                const r = el.getBoundingClientRect();
                return r.top >= 29 && r.bottom <= height+31 &&
                    el.contains(document.elementFromPoint(r.left+r.width/2, r.top+r.height/2));
            }""",
                visible,
            ), selector
        page.locator("#ada-send").tap()
        expect(page.locator(".ada-assistant strong")).to_have_text("Done")
        page.evaluate("""() => {
            delete visualViewport.height;
            delete visualViewport.offsetTop;
            visualViewport.dispatchEvent(new Event('resize'));
        }""")
        page.locator("#ada-config").tap()
        expect(tabs).to_be_hidden()
        page.locator("#ada-close").tap()
        expect(tabs).to_be_visible()
        expect(launcher).to_be_visible()
        assert abs(page.evaluate("window.scrollY") - scroll) < 2
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        launcher.tap()
        expect(page.locator(".ada-assistant strong")).to_have_text("Done")
        page.locator("#ada-close").tap()
        page.set_viewport_size({"width": 1080, "height": 780})
        expect(page.locator("#ada #ada-launch")).to_be_visible()
        expect(tabs).to_be_hidden()
        assert not errors
    finally:
        browser.close()


def test_companion_guided_reference_design(phone_server, pw, monkeypatch):
    import io
    from unittest.mock import Mock

    from PIL import Image
    from playwright.sync_api import expect

    from app import ada

    base, app = phone_server
    app.config["SETTINGS_STORE"].patch_section("app", {"whats_new_off": True})
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "fake")
    questions = {
        "questions": [
            {"question": "What do you like about this?", "choices": ["Layout", "Colour"]},
            {"question": "What comes first?", "choices": ["Time", "Agenda"]},
        ]
    }
    ai = Mock(
        side_effect=[
            questions,
            {"message": "Ready.", "widgets": ""},
            {"message": "Updated.", "widgets": ""},
            questions,
        ]
    )
    monkeypatch.setattr(ada, "_openai", ai)
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": 320, "height": 568}, has_touch=True)
        page.set_default_timeout(6000)
        page.context.add_cookies([{"name": "tesserae_chat", "value": "1", "url": base}])
        page.add_init_script(
            "if (window === top) localStorage.setItem('tesserae-chat:/agent/ada/chat:provider','openai')"
        )
        page.goto(base + "/displays")
        page.wait_for_function(
            "document.querySelector('#ada-source').textContent.includes('Canvas drafts')"
        )
        page.locator("#ada-launch").tap()
        png = io.BytesIO()
        Image.new("RGB", (1600, 800), "red").save(png, "PNG")
        ref = {"name": "sample.png", "mimeType": "image/png", "buffer": png.getvalue()}
        file = page.locator("#ada-file")
        file.set_input_files([ref] * 4)
        expect(page.locator("#ada-status")).to_contain_text("up to three")
        file.set_input_files([ref, ref])
        refs = page.locator("#ada-refs button")
        expect(refs).to_have_count(2)
        refs.first.tap()
        expect(refs).to_have_count(1)
        ai.assert_not_called()
        entry = page.locator("#ada-input")
        entry.fill("Use the reference for my dashboard")
        page.locator("#ada-send").tap()
        expect(page.locator("#ada-question")).to_have_text("What do you like about this?")
        assert ai.call_args.kwargs["guide"] and len(ai.call_args.kwargs["images"]) == 1
        image = ai.call_args.kwargs["images"][0]
        assert not page.evaluate("JSON.stringify(localStorage).includes('base64,')")
        choice = page.locator("#ada-choices button").last
        choice.tap()
        page.locator("#ada-next").tap()
        page.locator("#ada-custom").fill("Sunrise")
        page.locator("#ada-back").tap()
        expect(choice).to_have_attribute("aria-pressed", "true")
        page.locator("#ada-next").tap()
        expect(page.locator("#ada-custom")).to_have_value("Sunrise")
        assert ai.call_count == 1
        page.locator("#ada-next").tap()
        expect(page.locator(".ada-assistant")).to_have_text("Ready.")
        assert ai.call_args.kwargs["images"] == [image]
        assert all(
            word in ai.call_args.args[1] for word in ("Colour", "Sunrise", "Use the reference")
        )
        expect(refs).to_have_count(0)
        entry.fill("Now move it left")
        entry.press("Enter")
        expect(page.locator(".ada-assistant").last).to_have_text("Updated.")
        assert "images" not in ai.call_args.kwargs and image not in ai.call_args.args[1]
        page.locator("#ada-new").tap()
        page.locator("#ada-guide").tap()
        expect(page.locator("#ada-brief")).to_be_visible()
        page.locator("#ada-back").tap()
        file.set_input_files(ref)
        expect(refs).to_have_count(1)
        page.locator("#ada-config").tap()
        page.locator("#ada [data-provider]").select_option("anthropic")
        expect(refs).to_have_count(0)
        expect(page.locator("#ada-log img")).to_have_count(0)
    finally:
        browser.close()


def test_companion_desktop_window_and_illustrated_copy(phone_server, pw, monkeypatch):
    from playwright.sync_api import expect

    from app import ada

    base, app = phone_server
    app.config["SETTINGS_STORE"].patch_section("app", {"whats_new_off": True})
    monkeypatch.setattr(ada.openai_images, "resolve_key", lambda: "fake")
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    try:
        page = browser.new_page(viewport={"width": 1300, "height": 870})
        page.set_default_timeout(8000)
        page.context.add_cookies([{"name": "tesserae_chat", "value": "1", "url": base}])
        page.add_init_script(
            "if(window === top) localStorage.setItem('tesserae-chat:/agent/ada/chat:provider','openai')"
        )
        page.goto(base + "/displays")
        page.wait_for_function(
            "document.querySelector('#ada-source').textContent.includes('Canvas drafts')"
        )
        page.locator("#ada-launch").click()
        window = page.locator("#ada-window")
        w = window.bounding_box()["width"]
        page.locator("#ada-resize").press("ArrowLeft")
        assert window.bounding_box()["width"] > w
        page.locator("#ada-input").fill("Keep this draft")
        with page.expect_popup() as popup:
            page.locator("#ada-pop").click()
        child = popup.value
        expect(child.locator("#ada-window")).to_have_css("position", "fixed")
        expect(child.locator("#ada-input")).to_have_value("Keep this draft")
        child.locator("#ada-examples").click()
        child.locator("#ada-variants button").last.click()
        expect(child.frame_locator("#ada-art iframe").locator("body")).to_contain_text("17:48")
        child.locator("#ada-copy").click()
        expect(page.locator("#ada-canvas")).to_have_class("is-ready")
        expect(child.locator("#ada-status")).to_contain_text("Fuji light saved")
        child.close()
        expect(window).to_be_visible()
        expect(page.locator("#ada-input")).to_have_value("Keep this draft")
        page.locator("#ada-resize").press("Enter")
        expect(window).not_to_have_attribute("data-sized", "")
    finally:
        browser.close()
