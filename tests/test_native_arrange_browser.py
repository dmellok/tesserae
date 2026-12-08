"""Arranging a control panel in a live Chromium. On a free page a drag snaps to
the edges and middles of the parts beside it and shows a guide, and Alt lets it
go anywhere; several parts picked together are lined up by the bar over the
stage, as one step that one undo takes back. On a grid page a tile is sized by
its edge cell by cell and refused where another tile stands, swaps with a tile
of its size, and an empty cell offers a + to put something there."""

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
from tests.test_native_share_browser import _EXE, _HAS_CHROMIUM, _Ha

pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")

# Pictures of the work in progress, when a folder is named for them.
_SHOTS = os.environ.get("TESSERAE_ARRANGE_SHOTS") or ""


def _part(name: str, x: int, y: int, w: int, h: int) -> dict[str, Any]:
    return {"type": "box", "id": name, "fill": "#3a6ea5", "x": x, "y": y, "w": w, "h": h}


SCENE: dict[str, Any] = {
    "scene": 0,
    "pad": 0,
    "pages": [
        {
            "id": "drawn",
            "root": {
                "type": "box",
                "fill": "#101010",
                "children": [
                    _part("a", 40, 40, 120, 80),
                    _part("b", 300, 60, 100, 60),
                    _part("c", 100, 250, 140, 70),
                ],
            },
        },
        {
            "id": "tiles",
            "root": {
                "type": "grid",
                "cols": 3,
                "rows": 2,
                "children": [
                    {"type": "value", "id": "t1", "label": "One", "at": [0, 0], "span": [1, 1]},
                    {"type": "value", "id": "t2", "label": "Two", "at": [1, 0], "span": [1, 1]},
                    {"type": "value", "id": "t3", "label": "Three", "at": [0, 1], "span": [1, 1]},
                ],
            },
        },
    ],
    "data": {},
    "sources": {},
    "actions": {},
}


@pytest.fixture
def live(app: Flask, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Any]]:
    from werkzeug.serving import make_server

    monkeypatch.setattr(native_routes, "_ha_module", lambda _app: _Ha)
    client = app.test_client()
    _register(app, client)
    assert client.put("/devices/native/sticky/scene.json", json=SCENE).status_code == 200
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", client
    finally:
        server.shutdown()
        thread.join(timeout=10)


def _open(p: Any, base: str) -> Any:
    browser = p.chromium.launch(executable_path=_EXE)
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.goto(base + "/login")
    page.fill('input[type="password"]', "abcdefgh")
    page.keyboard.press("Enter")
    page.wait_for_load_state("networkidle")
    page.goto(f"{base}/devices/native/sticky")
    page.wait_for_function("document.querySelector('[data-ne-device]')?.textContent")
    page.wait_for_function("document.querySelector('[data-ne-overlay]')?.clientWidth > 0")
    page.wait_for_timeout(500)
    return page


def _saved(page: Any, client: Any) -> dict[str, Any]:
    page.locator("[data-ne-save]").click()
    page.wait_for_timeout(600)
    got: dict[str, Any] = json.loads(client.get("/devices/native/sticky/scene.json").data)
    return got


def _drawn(saved: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in saved["pages"][0]["root"]["children"]}


def _tiles(saved: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in saved["pages"][1]["root"]["children"]}


def _shot(page: Any, name: str) -> None:
    if _SHOTS:
        Path(_SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(_SHOTS) / f"{name}.png"))


class _Stage:
    """Where a design pixel of the free page is on the screen, worked out from
    the frame drawn round part a (x 40, w 120) once it is picked."""

    def __init__(self, page: Any) -> None:
        page.locator(".ne-layer[data-path='0'] .ne-layer-main").click()
        box = page.locator(".ne-pick").bounding_box()
        assert box is not None
        self.k = box["width"] / 120
        self.x0 = box["x"] - 40 * self.k
        self.y0 = box["y"] - 40 * self.k

    def at(self, x: float, y: float) -> tuple[float, float]:
        return self.x0 + x * self.k, self.y0 + y * self.k


def test_a_drag_snaps_to_another_part_and_shows_the_guide(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        stage = _Stage(page)
        # Part a's left edge taken to two design pixels short of b's: it goes
        # onto b's edge, and a line says so while the drag is on.
        page.mouse.move(*stage.at(100, 80))
        page.mouse.down()
        page.mouse.move(*stage.at(100 + 129, 80), steps=4)
        page.mouse.move(*stage.at(100 + 258, 80), steps=4)
        expect(page.locator(".ne-guide[data-axis=x]").first).to_be_visible()
        expect(page.locator(".ne-measure")).to_contain_text("x 300")
        _shot(page, "free-drag-guides")
        page.mouse.up()
        expect(page.locator(".ne-guide")).to_have_count(0)
        a = _drawn(_saved(page, client))["a"]
        assert a["x"] == 300
        page.context.browser.close()


def test_alt_turns_snapping_off(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        stage = _Stage(page)
        page.keyboard.down("Alt")
        page.mouse.move(*stage.at(100, 80))
        page.mouse.down()
        page.mouse.move(*stage.at(100 + 258, 80 + 3), steps=6)
        expect(page.locator(".ne-guide")).to_have_count(0)
        page.mouse.up()
        page.keyboard.up("Alt")
        a = _drawn(_saved(page, client))["a"]
        # Where it was let go, to the pixel: not on b's edge, nor on the steps of eight.
        assert 297 <= a["x"] <= 299
        assert 42 <= a["y"] <= 44
        page.context.browser.close()


def test_three_parts_are_aligned_left_and_one_undo_puts_them_back(
    live: tuple[str, Any],
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        stage = _Stage(page)
        bar = page.locator(".ne-align")
        expect(bar).to_be_hidden()
        # Shift and a click picks b and c beside a.
        page.keyboard.down("Shift")
        page.mouse.click(*stage.at(350, 90))
        page.mouse.click(*stage.at(170, 285))
        page.keyboard.up("Shift")
        expect(page.locator(".ne-pick[data-member]")).to_have_count(3)
        expect(bar).to_be_visible()
        expect(bar).to_contain_text("3 picked")
        _shot(page, "align-toolbar")
        bar.locator("[data-ne-align=left]").click()
        parts = _drawn(_saved(page, client))
        assert [parts[n]["x"] for n in "abc"] == [40, 40, 40]
        # Their other places are kept.
        assert [parts[n]["y"] for n in "abc"] == [40, 60, 250]
        # One undo, and all three are where they were.
        page.locator("[data-ne-overlay]").hover()
        page.keyboard.press("Control+z")
        parts = _drawn(_saved(page, client))
        assert [parts[n]["x"] for n in "abc"] == [40, 300, 100]
        page.context.browser.close()


def test_a_marquee_picks_several_and_they_move_together(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        stage = _Stage(page)
        # From an empty place round a and b, not c.
        page.mouse.move(*stage.at(20, 20))
        page.mouse.down()
        page.mouse.move(*stage.at(420, 140), steps=5)
        page.mouse.up()
        expect(page.locator(".ne-pick[data-member]")).to_have_count(2)
        # Dragged by a, b goes with it (Alt, so the move is exact).
        page.keyboard.down("Alt")
        page.mouse.move(*stage.at(100, 80))
        page.mouse.down()
        page.mouse.move(*stage.at(100 + 21, 80 + 31), steps=5)
        page.mouse.up()
        page.keyboard.up("Alt")
        parts = _drawn(_saved(page, client))
        dx, dy = parts["a"]["x"] - 40, parts["a"]["y"] - 40
        assert 20 <= dx <= 22 and 30 <= dy <= 32
        assert (parts["b"]["x"], parts["b"]["y"]) == (300 + dx, 60 + dy)
        assert (parts["c"]["x"], parts["c"]["y"]) == (100, 250)
        page.context.browser.close()


def _cell(page: Any, col: int, row: int) -> tuple[float, float]:
    """The middle of a cell of the 3 by 2 grid, from the overlay's box."""
    box = page.locator("[data-ne-overlay]").bounding_box()
    assert box is not None
    return (
        box["x"] + box["width"] * (col + 0.5) / 3,
        box["y"] + box["height"] * (row + 0.5) / 2,
    )


def _to_tiles(page: Any) -> None:
    page.locator(".ne-page").nth(1).click()
    page.wait_for_timeout(1000)


def test_a_tile_is_sized_by_its_edge_and_refused_over_another(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        _to_tiles(page)
        # Two is picked, and its right edge taken into the empty cell beside it.
        page.mouse.click(*_cell(page, 1, 0))
        edge = page.locator(".ne-node[data-sel='1'] .ne-edge[data-edge=r]")
        expect(edge).to_be_visible()
        eb = edge.bounding_box()
        assert eb is not None
        page.mouse.move(eb["x"] + eb["width"] / 2, eb["y"] + eb["height"] / 2)
        page.mouse.down()
        page.mouse.move(*_cell(page, 2, 0), steps=5)
        expect(page.locator(".ne-ghost")).to_have_attribute("data-bad", "0")
        _shot(page, "grid-tile-resize")
        page.mouse.up()
        assert _tiles(_saved(page, client))["t2"]["span"] == [2, 1]

        # One's right edge into Two: red, and nothing changes when let go.
        page.mouse.click(*_cell(page, 0, 0))
        edge = page.locator(".ne-node[data-sel='1'] .ne-edge[data-edge=r]")
        eb = edge.bounding_box()
        assert eb is not None
        page.mouse.move(eb["x"] + eb["width"] / 2, eb["y"] + eb["height"] / 2)
        page.mouse.down()
        page.mouse.move(*_cell(page, 1, 0), steps=5)
        expect(page.locator(".ne-ghost")).to_have_attribute("data-bad", "1")
        _shot(page, "grid-tile-resize-refused")
        page.mouse.up()
        tiles = _tiles(_saved(page, client))
        assert tiles["t1"]["span"] == [1, 1]
        assert tiles["t2"]["span"] == [2, 1]
        page.context.browser.close()


def test_a_tile_dropped_on_one_its_size_swaps_with_it(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        _to_tiles(page)
        page.mouse.move(*_cell(page, 0, 0))
        page.mouse.down()
        page.mouse.move(*_cell(page, 0, 1), steps=5)
        expect(page.locator(".ne-ghost-swap")).to_have_count(1)
        page.mouse.up()
        tiles = _tiles(_saved(page, client))
        assert tiles["t1"]["at"] == [0, 1]
        assert tiles["t3"]["at"] == [0, 0]
        page.context.browser.close()


def test_an_empty_cell_takes_a_tile_from_its_plus(live: tuple[str, Any]) -> None:
    from playwright.sync_api import sync_playwright

    base, client = live
    with sync_playwright() as p:
        page = _open(p, base)
        _to_tiles(page)
        page.mouse.move(*_cell(page, 2, 1))
        page.locator(".ne-cell-add").last.click()
        page.locator("[data-ne-dialog-list] button", has_text="Gauge").click()
        tiles = _saved(page, client)["pages"][1]["root"]["children"]
        added = [t for t in tiles if t["type"] == "gauge"]
        assert len(added) == 1 and added[0]["at"] == [2, 1]
        page.context.browser.close()


def test_tidy_puts_what_nearly_lines_up_on_the_line(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    scene = json.loads(json.dumps(SCENE))
    scene["pages"][0]["root"]["children"] = [
        _part("a", 40, 40, 120, 80),
        _part("b", 43, 140, 120, 60),
        _part("c", 300, 42, 100, 60),
    ]
    assert client.put("/devices/native/sticky/scene.json", json=scene).status_code == 200
    with sync_playwright() as p:
        page = _open(p, base)
        page.locator(".ne-layer[data-path='0'] .ne-layer-main").click()
        # Everything in the box, picked at once.
        page.keyboard.press("Control+a")
        expect(page.locator(".ne-pick[data-member]")).to_have_count(3)
        page.locator(".ne-align [data-ne-align=tidy]").click()
        parts = _drawn(_saved(page, client))
        assert [(parts[n]["x"], parts[n]["y"]) for n in "abc"] == [(40, 40), (40, 140), (300, 40)]
        page.context.browser.close()
