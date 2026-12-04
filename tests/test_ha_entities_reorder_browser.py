"""Reordering the Home Assistant Entities widget's entities in the dashboard
editors (live Chromium, #631).

The entity picker is a multi-select whose ticked rows carry a reorder handle,
and "Names, icons and formats" under it lists a row per pick. They sit inside
a cell's settings in the guided editor's widget list, whose own drag-to-swap
handler once cancelled every drag it didn't start. The handles still lit up on
hover, and nothing moved. The guided editor also has no fieldset around a
cell's options, which the row list once needed to find its picker, so it
listed no rows there at all.

Each case ticks two entities, drags the second above the first with the mouse
and checks the order on screen and the order that was saved, in both dashboard
editors and both designs.
"""

from __future__ import annotations

import os
import threading
import time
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

PAGE_ID = "entities"
# More than eight, so the picker is the compact, searchable one a real Home
# Assistant gets.
_ENTITIES = [(f"sensor.room_{i}", f"Room {i}") for i in range(12)]
FIRST, SECOND = _ENTITIES[0][0], _ENTITIES[1][0]

_TICKED_JS = """() => Array.from(
  document.querySelectorAll('.multiselect-opt input:checked')
).map((i) => i.value)"""
_OVERRIDE_ROWS_JS = """() => Array.from(
  document.querySelectorAll('.entity-override-row')
).map((r) => r.dataset.entityId)"""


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
        data_root=tmp_path_factory.mktemp("ha-entities-reorder") / "data",
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    app.config["TESTING"] = True
    settings = app.config["SETTINGS_STORE"]
    settings.patch_section("app", {"onboarded": True})
    settings.patch_section("auth", {"disabled": True})

    # No Home Assistant here: the core plugin answers with a fixed entity list.
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    mp = pytest.MonkeyPatch()
    mp.setattr(
        core,
        "entity_choices",
        lambda domains=None: [{"value": v, "label": label} for v, label in _ENTITIES],
    )
    mp.setattr(
        core,
        "get_states",
        lambda *a, **k: [
            {"entity_id": v, "state": "21", "attributes": {"friendly_name": label}}
            for v, label in _ENTITIES
        ],
    )

    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}", app
    finally:
        srv.shutdown()
        thread.join(timeout=10)
        mp.undo()


def _reset(app: Flask, editor: str, design: str) -> None:
    settings = app.config["SETTINGS_STORE"]
    settings.patch_section("ui", {"dashboard_editor": editor})
    settings.patch_section("app", {"ui_design": design})
    app.config["PAGE_STORE"].save(
        Page(
            id=PAGE_ID,
            name="Entities",
            panel=Panel(w=800, h=480),
            cells=[Cell(id="big", plugin="ha_entities", x=0, y=0, w=800, h=480)],
        )
    )


def _open(pw: Any, base: str, editor: str, design: str) -> tuple[Any, Any, list[str]]:
    browser = pw.chromium.launch(executable_path=_EXE) if _EXE else pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 1000})
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/pages/{PAGE_ID}", wait_until="domcontentloaded")
    assert page.evaluate("() => document.documentElement.dataset.ui || 'classic'") == design
    if editor == "new":
        page.wait_for_function("() => window.EV2 && EV2.widgets")
        page.evaluate(
            "() => { EV2.steps && EV2.steps.open('widgets'); EV2.widgets.openRow('big'); }"
        )
    else:
        assert page.evaluate("() => !window.EV2")
        page.evaluate(
            "() => document.querySelectorAll('#cell-big details').forEach((d) => (d.open = true))"
        )
    page.wait_for_selector("[data-multiselect][data-ms-bound]")
    return browser, page, errors


def _tick_two(page: Any) -> None:
    """Add the first two entities the way a person does: open the picker and
    tick them."""
    page.locator("[data-ms-filter]").click()
    for _value, label in _ENTITIES[:2]:
        page.locator(".multiselect-opt", has_text=label).first.locator(
            ".multiselect-choice"
        ).click()
    assert page.evaluate(_TICKED_JS) == [FIRST, SECOND]


def _drag_above(page: Any, handle: Any, target: Any) -> None:
    """A real mouse drag from ``handle`` to the top edge of ``target``, in
    steps, so the browser runs its own drag-and-drop."""
    handle.scroll_into_view_if_needed()
    hb = handle.bounding_box()
    tb = target.bounding_box()
    x = hb["x"] + hb["width"] / 2
    page.mouse.move(x, hb["y"] + hb["height"] / 2)
    page.mouse.down()
    page.mouse.move(x, hb["y"] - 4, steps=4)
    page.mouse.move(x, tb["y"] + 3, steps=8)
    page.mouse.up()


def _saved(app: Flask) -> list[str]:
    page = app.config["PAGE_STORE"].get(PAGE_ID)
    return list(page.cells[0].options.get("entities") or [])


def _wait_saved(app: Flask, want: list[str]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _saved(app) != want:
        time.sleep(0.1)
    assert _saved(app) == want


def _save(page: Any, app: Flask, editor: str, base: str, want: list[str]) -> None:
    """The guided editor saves by itself; the classic one saves its form."""
    if editor == "classic":
        with page.expect_response(f"{base}/pages/{PAGE_ID}/cells/big"):
            page.locator("[data-ms-list]").evaluate("el => el.closest('form').requestSubmit()")
    _wait_saved(app, want)


@pytest.mark.parametrize("design", ["paper", "classic"])
@pytest.mark.parametrize("editor", ["new", "classic"])
def test_dragging_an_entity_above_another_reorders_and_saves(
    pw: Any, server: Any, editor: str, design: str
) -> None:
    base, app = server
    _reset(app, editor, design)
    browser, page, errors = _open(pw, base, editor, design)
    try:
        _tick_two(page)
        _save(page, app, editor, base, [FIRST, SECOND])

        picked = page.locator(".multiselect-opt.is-selected")
        _drag_above(page, picked.nth(1).locator("[data-ms-drag]"), picked.nth(0))

        assert page.evaluate(_TICKED_JS) == [SECOND, FIRST]
        _save(page, app, editor, base, [SECOND, FIRST])
        assert errors == []

        # The saved order is the one the editor opens with.
        browser.close()
        browser, page, errors = _open(pw, base, editor, design)
        assert page.evaluate(_TICKED_JS) == [SECOND, FIRST]
        assert errors == []
    finally:
        browser.close()


@pytest.mark.parametrize("editor", ["new", "classic"])
def test_arrow_keys_on_the_handle_reorder_and_save(pw: Any, server: Any, editor: str) -> None:
    base, app = server
    _reset(app, editor, "paper")
    browser, page, errors = _open(pw, base, editor, "paper")
    try:
        _tick_two(page)
        _save(page, app, editor, base, [FIRST, SECOND])

        page.locator(".multiselect-opt.is-selected [data-ms-drag]").nth(1).focus()
        page.keyboard.press("ArrowUp")

        assert page.evaluate(_TICKED_JS) == [SECOND, FIRST]
        _save(page, app, editor, base, [SECOND, FIRST])
        assert errors == []
    finally:
        browser.close()


def _leave_picker(page: Any) -> None:
    """The picker folds back to its picks when focus goes, and the rows under
    it move up, so leave it before measuring them."""
    page.locator(".entity-override-row").first.locator(".entity-override-id").click()
    page.wait_for_function(
        "() => !document.querySelector('[data-multiselect]').classList.contains('is-open')"
    )


def _saved_overrides(app: Flask) -> str:
    page = app.config["PAGE_STORE"].get(PAGE_ID)
    return str(page.cells[0].options.get("overrides") or "")


@pytest.mark.parametrize("editor", ["new", "classic"])
def test_names_and_icons_rows_list_the_picks_reorder_and_save(
    pw: Any, server: Any, editor: str
) -> None:
    """ "Names, icons and formats" has a row per ticked entity. A row drags,
    moving the picks with it, and a name typed into it is saved."""
    base, app = server
    _reset(app, editor, "paper")
    browser, page, errors = _open(pw, base, editor, "paper")
    try:
        _tick_two(page)
        _save(page, app, editor, base, [FIRST, SECOND])

        assert page.evaluate(_OVERRIDE_ROWS_JS) == [FIRST, SECOND]
        rows = page.locator(".entity-override-row")
        _leave_picker(page)
        _drag_above(page, rows.nth(1).locator(".entity-override-drag"), rows.nth(0))

        assert page.evaluate(_OVERRIDE_ROWS_JS) == [SECOND, FIRST]
        assert page.evaluate(_TICKED_JS) == [SECOND, FIRST]
        _save(page, app, editor, base, [SECOND, FIRST])

        name = rows.nth(0).locator(".entity-override-name")
        name.fill("Hallway")
        name.press("Tab")
        _save(page, app, editor, base, [SECOND, FIRST])
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and "Hallway" not in _saved_overrides(app):
            time.sleep(0.1)
        assert _saved_overrides(app) == f"{SECOND} | Hallway | "
        assert errors == []

        # Reopened, the rows are back in the saved order with the saved name.
        browser.close()
        browser, page, errors = _open(pw, base, editor, "paper")
        assert page.evaluate(_OVERRIDE_ROWS_JS) == [SECOND, FIRST]
        assert page.locator(".entity-override-name").first.input_value() == "Hallway"
        assert errors == []
    finally:
        browser.close()
