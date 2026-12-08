"""The grid editor's cell endpoints: read the cells, replace them at once
(resize, undo, redo), named changes (split, move, swap, remove, duplicate,
paste) and the fragments the editor swaps in instead of reloading."""

from __future__ import annotations

from typing import Any

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.state.page_store import Cell, Page

W, H = 800, 480


@pytest.fixture
def app(tmp_path: Any) -> Flask:
    app = create_app(testing=True, data_root=tmp_path, plugins_dir=REPO_ROOT / "plugins")
    app.config["SETTINGS_STORE"].update_section(
        "app", {"panel_preset": "custom", "panel_w": W, "panel_h": H}
    )
    app.config["PAGE_STORE"].save(
        Page(
            id="home",
            name="Home",
            cells=[
                Cell(id="a", plugin="clock_word", x=0, y=0, w=400, h=480, options={"x": 1}),
                Cell(id="b", plugin="countdown_date", x=400, y=0, w=400, h=240),
                Cell(id="d", plugin=None, x=400, y=240, w=400, h=240),
            ],
        )
    )
    return app


def _page(app: Flask) -> Page:
    page = app.config["PAGE_STORE"].get("home")
    assert page is not None
    return page


def _boxes(cells: list[dict[str, Any]]) -> dict[str, tuple[int, int, int, int]]:
    return {c["id"]: (c["x"], c["y"], c["w"], c["h"]) for c in cells}


def _op(app: Flask, **body: Any) -> Any:
    return app.test_client().post(
        "/pages/home/cells/op", json=body, headers={"X-Requested-With": "fetch"}
    )


def _set(app: Flask, cells: list[dict[str, Any]]) -> Any:
    return app.test_client().post("/pages/home/cells/set", json={"cells": cells})


# ---------------------------------------------------------------- read


def test_cells_json_has_the_cells_panel_and_minimum(app: Flask) -> None:
    body = app.test_client().get("/pages/home/cells.json").get_json()
    assert body["ok"] is True
    assert body["panel"] == {"w": W, "h": H}
    assert body["min"] == {"w": 48, "h": 29}
    assert [c["id"] for c in body["cells"]] == ["a", "b", "d"]
    assert body["cells"][0]["options"] == {"x": 1}
    assert app.test_client().get("/pages/nope/cells.json").status_code == 404


# ---------------------------------------------------------------- set


def test_set_saves_a_resize_that_keeps_the_tiling(app: Flask) -> None:
    cells = app.test_client().get("/pages/home/cells.json").get_json()["cells"]
    cells[0]["w"] = 300
    for c in cells[1:]:
        c["x"], c["w"] = 300, 500
    resp = _set(app, cells)
    assert resp.status_code == 200, resp.get_json()
    assert _boxes(resp.get_json()["cells"])["b"] == (300, 0, 500, 240)
    assert _page(app).cells[0].w == 300


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (lambda cs: cs[0].update(w=500), "overlap"),
        (lambda cs: cs[0].update(w=300), "gap"),
        (lambda cs: cs[0].update(w=900), "outside"),
        (lambda cs: cs[2].update(plugin="no_such_widget"), "isn't installed"),
        (lambda cs: cs[1].update(id="a"), "same id"),
    ],
)
def test_set_refuses_a_broken_tiling_and_saves_nothing(app: Flask, change: Any, words: str) -> None:
    before = _page(app).model_dump()
    cells = app.test_client().get("/pages/home/cells.json").get_json()["cells"]
    change(cells)
    resp = _set(app, cells)
    assert resp.status_code == 409
    assert words in resp.get_json()["message"]
    assert _page(app).model_dump() == before


@pytest.mark.parametrize(
    "body",
    [{}, {"cells": []}, {"cells": [{"x": 0}]}, {"cells": [{"id": "a", "options": []}]}],
)
def test_set_refuses_bad_bodies(app: Flask, body: Any) -> None:
    resp = app.test_client().post("/pages/home/cells/set", json=body)
    assert resp.status_code == 400


def test_set_lets_an_older_gap_stay(app: Flask) -> None:
    store = app.config["PAGE_STORE"]
    store.save(
        _page(app).model_copy(
            update={"cells": [Cell(id="a", plugin="clock_word", x=0, y=0, w=400, h=480)]}
        )
    )
    cells = app.test_client().get("/pages/home/cells.json").get_json()["cells"]
    cells[0]["options"] = {"y": 2}  # a content change on a layout with a gap
    assert _set(app, cells).status_code == 200
    cells[0]["w"] = 300  # a bigger gap is refused
    assert _set(app, cells).status_code == 409


def test_set_keeps_the_status_bar_where_it_is(app: Flask) -> None:
    store = app.config["PAGE_STORE"]
    store.save(
        _page(app).model_copy(
            update={
                "status_bar_enabled": True,
                "status_bar_cell_id": "bar",
                "cells": [
                    Cell(id="bar", plugin="tesserae_status", x=0, y=0, w=800, h=48),
                    Cell(id="a", plugin="clock_word", x=0, y=48, w=800, h=432),
                ],
            }
        )
    )
    cells = app.test_client().get("/pages/home/cells.json").get_json()["cells"]
    assert app.test_client().get("/pages/home/cells.json").get_json()["status_bar_cell_id"] == "bar"
    cells[0]["h"], cells[1]["y"], cells[1]["h"] = 60, 60, 420
    resp = _set(app, cells)
    assert resp.status_code == 409 and "status bar" in resp.get_json()["message"]


# ---------------------------------------------------------------- op


def test_split_adds_an_empty_cell_and_focuses_it(app: Flask) -> None:
    resp = _op(app, op="split", cell="a", side="bottom")
    body = resp.get_json()
    assert resp.status_code == 200, body
    new = body["focus"]
    assert _boxes(body["cells"])["a"] == (0, 0, 400, 240)
    assert _boxes(body["cells"])[new] == (0, 240, 400, 240)
    assert [c["id"] for c in body["cells"]][:2] == ["a", new]


def test_split_with_a_widget_is_a_catalog_drop(app: Flask) -> None:
    body = _op(app, op="split", cell="a", side="left", plugin="clock_word").get_json()
    new = next(c for c in body["cells"] if c["id"] == body["focus"])
    assert new["plugin"] == "clock_word" and (new["x"], new["w"]) == (0, 200)
    assert _op(app, op="split", cell="a", side="left", plugin="nope").status_code == 409
    assert _op(app, op="split", cell="a", side="middle").status_code == 400


def test_move_beside_splits_the_target_and_fills_the_hole(app: Flask) -> None:
    body = _op(app, op="move", cell="b", target="a", side="top").get_json()
    got = _boxes(body["cells"])
    assert got["b"] == (0, 0, 400, 240)
    assert got["a"] == (0, 240, 400, 240)
    # b's old space went to d, the empty cell under it.
    assert got["d"] == (400, 0, 400, 480)
    page = _page(app)
    assert next(c for c in page.cells if c.id == "b").plugin == "countdown_date"


def test_swap_and_remove(app: Flask) -> None:
    body = _op(app, op="swap", cell="a", target="b").get_json()
    plugins = {c["id"]: c["plugin"] for c in body["cells"]}
    assert plugins == {"a": "countdown_date", "b": "clock_word", "d": None}
    # A widget leaves an empty cell.
    body = _op(app, op="remove", cell="a").get_json()
    assert {c["id"]: c["plugin"] for c in body["cells"]}["a"] is None
    assert body["focus"] == "a"
    # An empty cell merges into the neighbour that lines up with it.
    body = _op(app, op="remove", cell="d").get_json()
    assert _boxes(body["cells"])["b"] == (400, 0, 400, 480)
    assert body["focus"] is None


def test_remove_an_empty_cell_that_cannot_merge_says_why(app: Flask) -> None:
    store = app.config["PAGE_STORE"]
    store.save(
        _page(app).model_copy(
            update={
                "cells": [
                    Cell(id="n", plugin="clock_word", x=0, y=0, w=500, h=160),
                    Cell(id="e", plugin="clock_word", x=500, y=0, w=300, h=320),
                    Cell(id="s", plugin="clock_word", x=300, y=320, w=500, h=160),
                    Cell(id="w", plugin="clock_word", x=0, y=160, w=300, h=320),
                    Cell(id="m", plugin=None, x=300, y=160, w=200, h=160),
                ]
            }
        )
    )
    resp = _op(app, op="remove", cell="m")
    assert resp.status_code == 409
    assert "stays" in resp.get_json()["message"]


def test_duplicate_and_paste(app: Flask) -> None:
    body = _op(app, op="duplicate", cell="a").get_json()
    copy = next(c for c in body["cells"] if c["id"] == body["focus"])
    assert copy["plugin"] == "clock_word" and copy["options"] == {"x": 1}
    assert _op(app, op="duplicate", cell="d").status_code == 409
    content = {"plugin": "clock_word", "options": {"x": 9}, "theme": "dark", "x": 77}
    body = _op(app, op="paste", cell="d", content=content).get_json()
    d = next(c for c in body["cells"] if c["id"] == "d")
    assert (d["plugin"], d["options"], d["theme"], d["x"]) == ("clock_word", {"x": 9}, "dark", 400)
    bad = _op(app, op="paste", cell="d", content={"plugin": "no_such_widget"})
    assert bad.status_code == 409 and "isn't installed" in bad.get_json()["message"]


def test_unknown_op_and_missing_cell(app: Flask) -> None:
    assert _op(app, op="explode", cell="a").status_code == 400
    assert _op(app, op="remove", cell="zz").status_code == 404


def test_cross_origin_writes_are_refused(app: Flask) -> None:
    resp = app.test_client().post(
        "/pages/home/cells/op",
        json={"op": "remove", "cell": "a"},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert resp.status_code in (400, 403)
    assert _page(app).cells[0].plugin == "clock_word"


# ---------------------------------------------------------------- fragments


def test_fragments_carry_rows_summary_and_the_asked_panels(app: Flask) -> None:
    html = app.test_client().get("/pages/home/cells/fragments?ids=a").text
    assert 'data-ev2-frag="rows"' in html
    assert html.count('<li class="ev2-cl') == 3
    assert 'data-ev2-frag="panel" data-cell-id="a"' in html
    assert 'data-ev2-frag="panel" data-cell-id="b"' not in html
    assert "2 of 3 filled" in html
    every = app.test_client().get("/pages/home/cells/fragments?ids=*").text
    assert every.count('data-ev2-frag="panel"') == 3


def test_editor_page_renders_rows_and_side_panel(app: Flask) -> None:
    html = app.test_client().get("/pages/home").text
    assert "data-ev2-insp" in html
    assert html.count('data-ev2-cp="') == 3
    assert html.count("data-ev2-cell-form ") + html.count("data-ev2-cell-form\n") >= 3
    assert 'data-ev2-pane="look"' in html
    assert "direct.js" in html
