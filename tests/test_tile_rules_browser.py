"""Dashboard editor v2: adding a "show when" rule to a tile in a real browser.

Opens a widget row, opens its "Show when" group, turns the tile to "only
when…", builds a time rule and a days rule, picks an "otherwise" widget, and
checks each step lands in the page store with no reload; then that the
preview marks the tile and can be forced to the "otherwise" answer, and that
EV2Rules.mount works on an element of its own (the contract the side panel
uses).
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
    pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning"),
]

PAGE_ID = "rulespage"
SHOTS = os.environ.get("TESSERAE_RULES_SHOTS")  # a folder to keep screenshots in


@pytest.fixture(scope="module")
def pw() -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Flask]]:
    from werkzeug.serving import make_server

    app: Flask = create_app(
        testing=False,
        data_root=tmp_path_factory.mktemp("rules") / "data",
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
            name="Rules",
            panel=Panel(w=800, h=480),
            cells=[
                Cell(id="left", plugin="clock_analog", x=0, y=0, w=400, h=480),
                Cell(id="right", plugin="year_progress", x=400, y=0, w=400, h=480),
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


def _wait(pred: Callable[[], Any], timeout: float = 8.0) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError("timed out waiting")


def _shot(page: Any, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=False)


@pytest.mark.parametrize("width", [1440, 390])
def test_add_a_rule_in_the_editor(pw: Any, server: Any, width: int) -> None:
    base, app = server
    store = app.config["PAGE_STORE"]
    store.save(
        store.get(PAGE_ID).model_copy(
            update={
                "cells": [
                    c.model_copy(update={"show_when": None, "otherwise": None})
                    for c in store.get(PAGE_ID).cells
                ]
            }
        )
    )
    right = lambda: store.get(PAGE_ID).cells[1]  # noqa: E731

    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    page = browser.new_page(viewport={"width": width, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{base}/pages/{PAGE_ID}", wait_until="domcontentloaded")
        page.wait_for_function(
            "() => window.EV2 && EV2.widgets && window.EV2Rules && EV2.direct"
            " && EV2.direct.cells().length"
        )
        # Select the cell; its side panel's Rules tab holds the builder.
        page.evaluate("() => { EV2.steps.open('widgets'); EV2.widgets.openRow('right'); }")
        tab = page.locator('[data-ev2-insp] [data-ev2-tab="rules"]')
        count = tab.locator("[data-ev2-tab-rules-n]")
        assert count.inner_text() == ""
        tab.click()
        builder = page.locator("#ev2-rules .ev2r")
        show = builder.get_by_label("Show this tile")
        show.wait_for()
        show.select_option("when")

        # The first rule: the time, 00:00 until 23:59 (holds all day, bar one
        # minute), so "true now" can be read back.
        rule1 = builder.locator(".ev2r-rule").nth(0)
        rule1.get_by_label("Rule 1: what to check").select_option("time")
        rule1.get_by_label("Rule 1: from").fill("00:00")
        rule1.get_by_label("Rule 1: until").fill("23:59")
        rule1.get_by_label("Rule 1: until").dispatch_event("change")
        _wait(lambda: right().show_when is not None)
        stored = right().show_when.model_dump(mode="json")
        assert stored == {
            "match": "all",
            "rules": [{"kind": "time", "start": "00:00", "end": "23:59"}],
        }
        _wait(lambda: count.inner_text() == "1")

        # A second rule, the weekend, joined by "any".
        builder.get_by_role("button", name="Add a rule").click()
        rule2 = builder.locator(".ev2r-rule").nth(1)
        rule2.get_by_label("Rule 2: what to check").select_option("days")
        rule2.get_by_role("button", name="Weekend").click()
        builder.get_by_label("How the rules combine").select_option("any")
        _wait(
            lambda: (
                right().show_when is not None
                and right().show_when.match == "any"
                and len(right().show_when.rules) == 2
            )
        )
        assert right().show_when.rules[1].model_dump() == {"kind": "days", "days": [5, 6]}

        # Otherwise: another widget in the same box.
        builder.get_by_label("Otherwise show").select_option("clock_analog")
        _wait(lambda: right().otherwise is not None)
        assert right().otherwise.plugin == "clock_analog"
        builder.locator(".ev2r-opts select").first.wait_for()
        _shot(page, f"rules-{width}")

        # The preview marks the tile and can show the "otherwise" answer.
        page.wait_for_selector('.ev2pv-cell[data-cell-id="right"] .ev2r-pvbadge', state="attached")
        assert page.locator('.ev2pv-cell[data-cell-id="left"] .ev2r-pvbadge').count() == 0
        builder.get_by_role("button", name="Otherwise", exact=True).click()
        page.wait_for_function(
            "() => [...document.querySelectorAll('iframe')].some(f => f.src.includes('rules=otherwise'))"
        )
        frame = next(f for f in page.frames if "rules=otherwise" in f.url)
        frame.wait_for_selector('[data-cell-id="right"][data-rule="otherwise"]', state="attached")
        assert (
            frame.locator('[data-cell-id="right"]').get_attribute("data-plugin") == "clock_analog"
        )
        builder.get_by_role("button", name="Live", exact=True).click()

        # An unfinished rule is not saved, and says why.
        builder.get_by_role("button", name="Add a rule").click()
        builder.get_by_label("Rule 3: entity").fill("not an entity")
        builder.get_by_label("Rule 3: entity").dispatch_event("change")
        _wait(lambda: "Pick an entity" in builder.locator(".ev2r-msg").inner_text())
        assert len(right().show_when.rules) == 2
        builder.get_by_role("button", name="Remove rule 3").click()

        # The row's own form saves never touch the rules.
        page.evaluate(
            "() => EV2.saveForm(document.querySelector('[data-ev2-cell-form][data-cell-id=\"right\"]'), 0)"
        )
        time.sleep(0.5)
        assert right().show_when is not None and len(right().show_when.rules) == 2

        # Back to always: the rules go.
        builder.get_by_label("Show this tile").select_option("always")
        _wait(lambda: right().show_when is None)
        _wait(lambda: count.inner_text() == "")
        # Each save is one step in the editor's history; undo brings the
        # rules back, and the builder shows them again.
        page.locator("[data-ev2-undo]").click()
        _wait(lambda: right().show_when is not None and len(right().show_when.rules) == 2)
        builder.get_by_label("Rule 2: what to check").wait_for()
        assert count.inner_text() == "2"
        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1")
        assert errors == []
    finally:
        browser.close()


def test_mount_contract_on_any_element(pw: Any, server: Any) -> None:
    base, app = server
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1200, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{base}/pages/{PAGE_ID}", wait_until="domcontentloaded")
        page.wait_for_function("() => window.EV2Rules")
        handle = page.evaluate(
            """(pid) => {
              const el = document.createElement('div');
              el.id = 'side';
              document.getElementById('ev2').append(el);
              const api = EV2Rules.mount(el, pid, 'left');
              window.__rules = api;
              return {hasReload: typeof api.reload, hasDestroy: typeof api.destroy, same: api.el === el};
            }""",
            PAGE_ID,
        )
        assert handle == {"hasReload": "function", "hasDestroy": "function", "same": True}
        page.locator("#side").get_by_label("Show this tile").wait_for()
        page.locator("#side").get_by_label("Show this tile").select_option("when")
        page.locator("#side").get_by_label("Rule 1: what to check").select_option("days")
        page.locator("#side").get_by_role("button", name="Weekdays").click()
        store = app.config["PAGE_STORE"]
        _wait(lambda: store.get(PAGE_ID).cells[0].show_when is not None)
        assert store.get(PAGE_ID).cells[0].show_when.rules[0].model_dump() == {
            "kind": "days",
            "days": [0, 1, 2, 3, 4],
        }
        page.evaluate("() => window.__rules.destroy()")
        assert errors == []
    finally:
        browser.close()
