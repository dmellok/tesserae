"""Dashboard editor v2, direct editing on the preview, in a real browser.

Select a cell on the preview and its settings open in the side panel;
drag its edge to resize, then undo; drag one cell onto another to swap
them; remove a widget and an empty space stays; the + between two cells
adds one and the catalog fills it; copy and paste; the Rules tab mounts
rules.js when it is there. None of it reloads the page.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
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
    # | clock | progress  |
    # |       | date | -- |
    app.config["PAGE_STORE"].save(
        Page(
            id="demo",
            name="Demo",
            panel=Panel(w=800, h=480),
            test_display_w=800,
            test_display_h=480,
            cells=[
                Cell(id="c1", plugin="clock_word", x=0, y=0, w=400, h=480),
                Cell(id="c2", plugin="year_progress", x=400, y=0, w=400, h=240),
                Cell(id="c3", plugin="countdown_date", x=400, y=240, w=200, h=240),
                Cell(id="c4", plugin=None, x=600, y=240, w=200, h=240),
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


def _cells(app: Flask) -> dict[str, tuple[int, int, int, int, str | None]]:
    page = app.config["PAGE_STORE"].get("demo")
    return {c.id: (c.x, c.y, c.w, c.h, c.plugin) for c in page.cells}


def _open(pw: Any, base: str, init: str = "") -> tuple[Any, Any, list[str]]:
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    if init:
        page.add_init_script(init)
    page.goto(f"{base}/pages/demo", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => window.EV2 && EV2.direct && EV2.direct.history().length === 1"
        " && document.querySelector('.ev2pv-cell')"
    )
    # A reload would drop this marker.
    page.evaluate("() => { window.__stayed = true; }")
    return browser, page, errors


def _centre(page: Any, selector: str) -> tuple[float, float]:
    box = page.locator(selector).first.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def _history(page: Any, n: int) -> None:
    page.wait_for_function(
        f"() => EV2.direct.history().length === {n} && !EV2.pending() && !EV2.direct.busy()"
    )


def test_select_resize_and_undo(server: tuple[str, Flask], pw: Any) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    try:
        page.click('.ev2pv-cell[data-cell-id="c2"]')
        # Selected: outlined, the side panel shows its settings, steps step aside.
        assert page.evaluate("() => EV2.direct.selected()") == "c2"
        assert page.locator('.ev2pv-cell[data-cell-id="c2"].is-selected').count() == 1
        assert page.is_visible("[data-ev2-insp]") and not page.is_visible("#ev2-steps")
        assert page.text_content("[data-ev2-insp-name]") == "Progress"
        assert page.is_visible('[data-ev2-cp="c2"] [data-ev2-cell-form]')
        assert not page.is_visible('[data-ev2-cp="c1"]')
        # Its free edges have handles (the right and top sit on the display edge).
        handles = page.eval_on_selector_all(".ev2pv-handle", "hs => hs.map(h => h.dataset.fk)")
        assert sorted(handles) == ["handle:b", "handle:bl", "handle:l"]
        assert page.text_content("[data-ev2pv-size]") == "6 × 4 · 400 × 240 px"
        # The row in the overview is marked too.
        assert page.get_attribute('.ev2-cl[data-cell-id="c2"] [data-ev2-row]', "aria-pressed") == (
            "true"
        )

        # Drag the left handle two grid columns left: the line moves, c1 gives way.
        x, y = _centre(page, ".ev2pv-handle--l")
        col = page.locator(".ev2pv-canvas").first.bounding_box()["width"] / 12
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x - col, y, steps=4)
        page.mouse.move(x - 2 * col, y, steps=4)
        assert page.text_content("[data-ev2pv-size]").startswith("8 × 4 · 533 × 240 px")
        page.mouse.up()
        _history(page, 2)
        got = _cells(app)
        assert got["c1"][:4] == (0, 0, 267, 480)
        assert got["c2"][:4] == (267, 0, 533, 240)
        assert got["c3"][:4] == (267, 240, 333, 240)
        assert page.evaluate("() => EV2.direct.history()") == ["Start", "Resize"]

        # Undo (keyboard) puts it back; redo (button) does it again.
        page.keyboard.press("Control+z")
        page.wait_for_function("() => EV2.direct.canRedo() && !EV2.direct.canUndo()")
        assert _cells(app)["c2"][:4] == (400, 0, 400, 240)
        assert "Undone: resize" in page.text_content("[data-ev2-insp-note]")
        page.click("[data-ev2-redo]")
        page.wait_for_function("() => EV2.direct.canUndo() && !EV2.direct.canRedo()")
        assert _cells(app)["c2"][:4] == (267, 0, 533, 240)

        # Arrow keys on a handle resize too (one grid column a press).
        page.focus(".ev2pv-handle--l")
        page.keyboard.press("ArrowRight")
        _history(page, 3)
        assert _cells(app)["c2"][:4] == (333, 0, 467, 240)

        # Escape lets go; the steps come back.
        page.keyboard.press("Escape")
        assert page.evaluate("() => EV2.direct.selected()") is None
        assert page.is_visible("#ev2-steps") and not page.is_visible("[data-ev2-insp]")
        assert page.evaluate("() => window.__stayed") is True
        assert not errors, errors
    finally:
        browser.close()


def test_drag_a_cell_onto_another_swaps_or_places_beside(
    server: tuple[str, Flask], pw: Any
) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    try:
        # Onto the middle of another cell: the two widgets swap places.
        x0, y0 = _centre(page, '.ev2pv-cell[data-cell-id="c1"]')
        x1, y1 = _centre(page, '.ev2pv-cell[data-cell-id="c3"]')
        page.mouse.move(x0, y0)
        page.mouse.down()
        page.mouse.move(x0 + 20, y0, steps=3)
        page.mouse.move(x1, y1, steps=6)
        assert page.text_content(".ev2pv-drop") == "Swap"
        page.mouse.up()
        _history(page, 2)
        got = _cells(app)
        assert got["c1"] == (0, 0, 400, 480, "countdown_date")
        assert got["c3"] == (400, 240, 200, 240, "clock_word")

        # Onto the bottom quarter of c4: c4 splits, c2's widget goes below,
        # and c2's old box goes to the row of cells under it (c3 and c4).
        x0, y0 = _centre(page, '.ev2pv-cell[data-cell-id="c2"]')
        box = page.locator('.ev2pv-cell[data-cell-id="c4"]').bounding_box()
        page.mouse.move(x0, y0)
        page.mouse.down()
        page.mouse.move(x0 + 20, y0 + 10, steps=3)
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] - 6, steps=6)
        assert page.text_content(".ev2pv-drop") == "Put it below"
        page.mouse.up()
        _history(page, 3)
        got = _cells(app)
        assert got["c2"] == (600, 360, 200, 120, "year_progress")
        assert got["c4"][:4] == (600, 0, 200, 360)
        assert got["c3"] == (400, 0, 200, 480, "clock_word")
        covered = sum(w * h for _, _, w, h, _ in got.values())
        assert covered == 800 * 480
        assert page.evaluate("() => EV2.direct.history()") == ["Start", "Swap", "Move"]
        assert page.evaluate("() => window.__stayed") is True
        assert not errors, errors
    finally:
        browser.close()


def test_remove_leaves_an_empty_space_that_merges_on_second_remove(
    server: tuple[str, Flask], pw: Any
) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    page.on("dialog", lambda d: errors.append(f"dialog: {d.message}"))
    try:
        page.click('.ev2pv-cell[data-cell-id="c3"]')
        page.click('[data-ev2-act="remove"]')
        _history(page, 2)
        assert _cells(app)["c3"] == (400, 240, 200, 240, None)
        # The same cell stays selected, now an empty space with Add widget.
        assert page.text_content("[data-ev2-insp-name]") == "Empty space"
        assert page.is_visible("[data-ev2-insp-add]")
        assert page.text_content("[data-ev2-remove-label]") == "Remove empty space"
        assert page.locator('[data-ev2pv-addw="c3"]').count() == 1
        assert page.locator('.ev2-cl[data-cell-id="c3"].empty').count() == 1

        # Removing the empty space merges it into c4 beside it (both empty).
        page.keyboard.press("Delete")
        _history(page, 3)
        got = _cells(app)
        assert "c3" not in got
        assert got["c4"] == (400, 240, 400, 240, None)
        assert page.evaluate("() => EV2.direct.selected()") is None
        assert page.locator(".ev2-cl[data-cell-id]").count() == 3

        # Undo brings the widget back, settings and all.
        page.click("[data-ev2-undo]")
        _history(page, 3)
        page.wait_for_function("() => EV2.direct.canRedo()")
        page.click("[data-ev2-undo]")
        page.wait_for_function("() => !EV2.direct.canUndo()")
        assert _cells(app)["c3"] == (400, 240, 200, 240, "countdown_date")
        assert page.locator('[data-ev2-cp="c3"] [data-ev2-plugin][value="countdown_date"]').count()
        assert page.evaluate("() => window.__stayed") is True
        assert not errors, errors
    finally:
        browser.close()


def test_plus_adds_a_cell_and_the_catalog_fills_it_without_a_reload(
    server: tuple[str, Flask], pw: Any
) -> None:
    base, app = server
    browser, page, errors = _open(pw, base)
    try:
        page.hover('[data-fk="edge:v:c1:c2"]', position={"x": 7, "y": 40})
        page.locator('[data-fk="edge:v:c1:c2"] .ev2pv-plus').first.click()
        page.wait_for_selector("[data-ev2-pk]:not([hidden])")
        new_id = page.evaluate("() => EV2.direct.selected()")
        assert new_id not in ("c1", "c2")
        assert _cells(app)[new_id] == (200, 0, 200, 480, None)
        page.fill("[data-ev2-pk-q]", "progress")
        page.click('.ev2-pk-row[data-widget="year_progress"]')
        page.wait_for_selector("[data-ev2-pk]", state="hidden")
        page.wait_for_function(
            f"() => document.querySelector('[data-ev2-cp=\"{new_id}\"] [name^=opt_]')"
        )
        assert _cells(app)[new_id][4] == "year_progress"
        assert page.text_content("[data-ev2-insp-name]") == "Progress"

        # Copy it, select the empty c4 and paste.
        page.keyboard.press("Control+c")
        page.click('.ev2pv-cell[data-cell-id="c4"]', position={"x": 8, "y": 30})
        page.keyboard.press("Control+v")
        page.wait_for_function("() => EV2.direct.history().slice(-1)[0] === 'Paste'")
        assert _cells(app)["c4"][4] == "year_progress"

        # Duplicate splits c4 and copies it into the new half.
        page.keyboard.press("Control+d")
        page.wait_for_function("() => EV2.direct.history().slice(-1)[0] === 'Duplicate'")
        dup = page.evaluate("() => EV2.direct.selected()")
        assert _cells(app)[dup] == (600, 360, 200, 120, "year_progress")
        assert page.evaluate("() => window.__stayed") is True
        assert not errors, errors
    finally:
        browser.close()


def test_rules_tab_mounts_the_show_when_builder(server: tuple[str, Flask], pw: Any) -> None:
    """The side panel's Rules tab holds rules.js's builder for the selected
    widget, built again for each cell; an empty space has no Rules tab."""
    base, app = server
    browser, page, errors = _open(pw, base)
    try:
        page.click('.ev2pv-cell[data-cell-id="c1"]')
        assert page.is_visible('[data-ev2-tab="rules"]')
        page.click('[data-ev2-tab="look"]')
        assert page.is_visible('[data-ev2-cp="c1"] [data-ev2-pane="look"]')
        assert not page.is_visible('[data-ev2-cp="c1"] [data-ev2-pane="content"]')
        page.click('[data-ev2-tab="rules"]')
        page.locator("#ev2-rules").get_by_label("Show this tile").wait_for()
        assert page.get_attribute("#ev2-rules", "data-cell-id") == "c1"
        page.locator("#ev2-rules").get_by_label("Show this tile").select_option("when")
        page.locator("#ev2-rules").get_by_label("Rule 1: what to check").select_option("days")
        page.locator("#ev2-rules").get_by_role("button", name="Weekend").click()
        page.wait_for_function("() => EV2.direct.history().slice(-1)[0] === 'Rules change'")
        page.wait_for_function(
            "() => document.querySelector('[data-ev2-tab-rules-n]').textContent === '1'"
        )
        page.wait_for_selector('.ev2pv-cell[data-cell-id="c1"] .ev2r-pvbadge', state="attached")

        # Swapping carries the rule (and its badge) to the other box.
        page.evaluate("() => EV2.direct.op({op: 'swap', cell: 'c1', target: 'c3'})")
        page.wait_for_function("() => EV2.direct.history().slice(-1)[0] === 'Swap'")
        assert _cells(app)["c3"][4] == "clock_word"
        page_cells = app.config["PAGE_STORE"].get("demo").cells
        assert next(c for c in page_cells if c.id == "c3").show_when is not None
        assert next(c for c in page_cells if c.id == "c1").show_when is None
        page.wait_for_selector('.ev2pv-cell[data-cell-id="c3"] .ev2r-pvbadge', state="attached")
        assert page.locator('.ev2pv-cell[data-cell-id="c1"] .ev2r-pvbadge').count() == 0

        page.click('.ev2pv-cell[data-cell-id="c4"]', position={"x": 8, "y": 30})
        page.wait_for_function("() => EV2.direct.selected() === 'c4'")
        assert not page.is_visible('[data-ev2-tab="rules"]')
        assert not errors, errors
    finally:
        browser.close()
