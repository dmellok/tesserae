"""Status bar styling options (#638, #639).

The widget's own drawing (Icon only applying to the title, the identity
switch, the bar height it holds) is asserted in
``plugins/tesserae_status/tests/clamp_check.mjs``, run by
``tests/test_widget_clamp_checks.py``. This file covers the server side:
the manifest, the payload, and the dashboard's auto-managed bar cell being
resized when its Height option changes, moved to a side when its
Orientation does, and drawn over the other cells when it is an overlay.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.page_routes import (
    STATUS_BAR_HEIGHTS,
    STATUS_BAR_MIN_REMAINING_PX,
    STATUS_BAR_WIDTHS,
    _place_status_bar,
    _status_bar_height_for_panel,
    _status_bar_width_for_panel,
)
from app.state.page_store import Page, PageStore
from plugins.tesserae_status import server

PLUGIN_DIR = REPO_ROOT / "plugins" / "tesserae_status"


def _manifest_options() -> dict[str, dict[str, Any]]:
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    return {opt["name"]: opt for opt in manifest["cell_options"]}


# -- manifest + payload ----------------------------------------------


def test_height_choices_match_the_sizes_the_server_and_the_widget_use() -> None:
    """One table in three places: the manifest's choices, the px the server
    sizes the bar cell with, and the px the widget holds as its height."""
    opt = _manifest_options()["bar_height"]
    assert [c["value"] for c in opt["choices"]] == list(STATUS_BAR_HEIGHTS)
    assert opt["default"] == "normal"
    # The horizontal bar's size; a vertical one has Width instead (#639).
    assert opt["show_if"] == {"mode": "bar", "orientation": {"not": "vertical"}}
    for choice in opt["choices"]:
        assert f"({STATUS_BAR_HEIGHTS[choice['value']]} px)" in choice["label"]

    client_js = (PLUGIN_DIR / "client.js").read_text(encoding="utf-8")
    table = re.search(r"const BAR_HEIGHTS = \{([^}]*)\};", client_js)
    assert table, "client.js no longer declares BAR_HEIGHTS"
    in_client = {k: int(v) for k, v in re.findall(r"(\w+):\s*(\d+)", table.group(1))}
    assert in_client == dict(STATUS_BAR_HEIGHTS)


def test_identity_options_follow_the_identity_switch_and_the_style() -> None:
    """The title field hides where no title is drawn (icon-only style, or the
    identity switched off), the icon switch where no icon is."""
    opts = _manifest_options()
    assert opts["show_identity"]["type"] == "boolean"
    assert opts["show_identity"]["default"] is True
    assert opts["dashboardName"]["show_if"] == {
        "show_identity": True,
        "chipMode": {"not": "icon-only"},
    }
    assert opts["leadingIcon"]["show_if"] == {
        "show_identity": True,
        "chipMode": {"not": "text-only"},
    }


def test_fetch_passes_the_styling_options_to_the_widget() -> None:
    app = Flask(__name__)
    app.config["DEVICE_STATUS"] = {}
    quiet = {
        "show_battery": False,
        "show_wifi": False,
        "show_broker": False,
        "show_firmware_updates": False,
        "show_temperature": False,
        "show_humidity": False,
    }
    with app.app_context():
        defaults = server.fetch(dict(quiet), {}, ctx={})
        styled = server.fetch(
            {**quiet, "show_identity": False, "bar_height": "slim", "chipMode": "icon-only"},
            {},
            ctx={},
        )
    assert defaults["show_identity"] is True
    assert defaults["bar_height"] == "normal"
    assert styled["show_identity"] is False
    assert styled["bar_height"] == "slim"
    assert styled["chipMode"] == "icon-only"


def test_height_for_panel_picks_the_tallest_bar_that_leaves_room() -> None:
    assert _status_bar_height_for_panel(600) == "normal"
    assert _status_bar_height_for_panel(48 + STATUS_BAR_MIN_REMAINING_PX) == "normal"
    assert _status_bar_height_for_panel(47 + STATUS_BAR_MIN_REMAINING_PX) == "compact"
    # A MagTag or a Badger 2040 W: 128 px tall.
    assert _status_bar_height_for_panel(128) == "slim"
    assert _status_bar_height_for_panel(23 + STATUS_BAR_MIN_REMAINING_PX) is None


# -- the dashboard's own bar ------------------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    """The real plugin set: the bar's options come from tesserae_status's
    own manifest."""
    a = create_app(testing=False, data_root=tmp_path / "data")
    a.config["TESTING"] = True
    return a


def _client(app: Flask, w: int, h: int) -> Any:
    app.config["SETTINGS_STORE"].update_section(
        "app", {"panel_preset": "custom", "panel_w": w, "panel_h": h}
    )
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    return client


def _new(client: Any, layout: str = "2x2_grid") -> str:
    resp = client.post("/pages/new", data={"name": "Home", "layout": layout})
    assert resp.status_code in (302, 303), resp.status_code
    return urlsplit(resp.headers["Location"]).path.rstrip("/").rsplit("/", 1)[-1]


def _page(tmp_path: Path, pid: str) -> Page:
    page = PageStore(tmp_path / "data" / "core" / "pages.json").get(pid)
    assert page is not None
    return page


def _bar_form(page: Page, **changes: str | None) -> dict[str, str]:
    """The form the editor posts for the bar cell: every option it holds,
    with ``changes`` on top (None unticks a switch)."""
    bar = page.cells[0]
    form: dict[str, str] = {"plugin": "tesserae_status"}
    values: dict[str, Any] = {**bar.options, **changes}
    for name, value in values.items():
        if value is None or value is False:
            continue  # an unticked switch is absent from the POST
        form[f"opt_{name}"] = "on" if value is True else str(value)
    return form


def _assert_tiles(page: Page, w: int, h: int) -> None:
    """The bar on top at full width, the other cells exactly filling the
    band under it: no gap, no overlap."""
    bar, *others = page.cells
    assert (bar.x, bar.y, bar.w) == (0, 0, w)
    assert min(c.y for c in others) == bar.h
    assert max(c.y + c.h for c in others) == h
    assert sum(c.w * c.h for c in others) == w * (h - bar.h)


def test_toggle_on_a_roomy_panel_adds_the_normal_bar(app: Flask, tmp_path: Path) -> None:
    client = _client(app, 800, 600)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    page = _page(tmp_path, pid)
    assert page.cells[0].h == 48
    assert page.cells[0].options["bar_height"] == "normal"
    assert page.cells[0].options["show_identity"] is True


@pytest.mark.parametrize(("choice", "px"), [("compact", 36), ("slim", 24)])
def test_height_option_resizes_the_bar_and_refits_the_cells(
    app: Flask, tmp_path: Path, choice: str, px: int
) -> None:
    """#639: picking a shorter bar gives the room back to the dashboard."""
    client = _client(app, 800, 600)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    before = _page(tmp_path, pid)

    client.post(
        f"/pages/{pid}/cells/{before.cells[0].id}", data=_bar_form(before, bar_height=choice)
    )

    page = _page(tmp_path, pid)
    assert page.cells[0].options["bar_height"] == choice
    assert page.cells[0].h == px
    assert page.status_bar_cell_id == page.cells[0].id
    _assert_tiles(page, 800, 600)
    # Only the vertical axis moved.
    assert [(c.x, c.w) for c in page.cells] == [(c.x, c.w) for c in before.cells]

    # And back up again.
    client.post(f"/pages/{pid}/cells/{page.cells[0].id}", data=_bar_form(page, bar_height="normal"))
    page = _page(tmp_path, pid)
    assert page.cells[0].h == 48
    _assert_tiles(page, 800, 600)


def test_height_option_keeps_the_gap_padding_of_the_bar_cell(app: Flask, tmp_path: Path) -> None:
    """The bar cell is stored with the gap's padding on top of the bar's
    own height; a height change swaps the bar's share and keeps the rest."""
    client = _client(app, 800, 600)
    pid = _new(client)
    client.post(f"/pages/{pid}", data={"gap": "40"})
    client.post(f"/pages/{pid}/status-bar/toggle")
    before = _page(tmp_path, pid)
    assert before.cells[0].h == 48 + 20 + 10

    client.post(
        f"/pages/{pid}/cells/{before.cells[0].id}", data=_bar_form(before, bar_height="slim")
    )

    page = _page(tmp_path, pid)
    assert page.cells[0].h == 24 + 20 + 10
    _assert_tiles(page, 800, 600)


def test_other_bar_options_leave_the_layout_alone(app: Flask, tmp_path: Path) -> None:
    client = _client(app, 800, 600)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    before = _page(tmp_path, pid)

    client.post(
        f"/pages/{pid}/cells/{before.cells[0].id}",
        data=_bar_form(before, chipMode="icon-only", show_identity=None),
    )

    page = _page(tmp_path, pid)
    assert page.cells[0].options["chipMode"] == "icon-only"
    assert page.cells[0].options["show_identity"] is False
    assert [(c.x, c.y, c.w, c.h) for c in page.cells] == [
        (c.x, c.y, c.w, c.h) for c in before.cells
    ]


def test_small_panel_gets_the_slim_bar_and_refuses_a_taller_one(app: Flask, tmp_path: Path) -> None:
    """A 296x128 panel (MagTag, Badger 2040 W) was refused a status bar
    outright while 48 px was the only height. It takes the slim one; the
    taller choices would leave too little for the dashboard and are refused
    without touching the page."""
    client = _client(app, 296, 128)
    pid = _new(client, layout="1_cell")
    client.post(f"/pages/{pid}/status-bar/toggle")
    page = _page(tmp_path, pid)
    assert page.status_bar_enabled is True
    assert page.cells[0].options["bar_height"] == "slim"
    assert page.cells[0].h == 24
    _assert_tiles(page, 296, 128)

    resp = client.post(
        f"/pages/{pid}/cells/{page.cells[0].id}",
        data=_bar_form(page, bar_height="normal"),
        headers={"X-Requested-With": "fetch"},
    )

    assert resp.get_json()["ok"] is False
    assert "too short" in resp.get_json()["message"]
    assert _page(tmp_path, pid) == page


def test_status_widget_in_an_ordinary_cell_is_not_resized(app: Flask, tmp_path: Path) -> None:
    """Only the dashboard's own bar is auto-managed. A status widget the
    user placed in a cell keeps the box it was given."""
    client = _client(app, 800, 600)
    pid = _new(client)
    before = _page(tmp_path, pid)
    cell = before.cells[0]
    client.post(f"/pages/{pid}/cells/{cell.id}", data={"plugin": "tesserae_status"})
    client.post(
        f"/pages/{pid}/cells/{cell.id}",
        data={"plugin": "tesserae_status", "opt_bar_height": "slim", "opt_mode": "bar"},
    )

    page = _page(tmp_path, pid)
    assert page.cells[0].options["bar_height"] == "slim"
    assert [(c.x, c.y, c.w, c.h) for c in page.cells] == [
        (c.x, c.y, c.w, c.h) for c in before.cells
    ]


def test_draft_preview_shows_the_resized_bar_without_saving_it(app: Flask, tmp_path: Path) -> None:
    client = _client(app, 800, 600)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    saved = _page(tmp_path, pid)
    bar_id = saved.cells[0].id
    form = {
        f"cell_{bar_id}__{key}": value for key, value in _bar_form(saved, bar_height="slim").items()
    }

    client.post(f"/pages/{pid}/preview", data=form, headers={"X-Requested-With": "fetch"})

    draft = app.config["PREVIEW_CACHE"][pid]
    assert draft.cells[0].h == 24
    _assert_tiles(draft, 800, 600)
    assert _page(tmp_path, pid) == saved


# -- #639: vertical orientation ----------------------------------------


def test_width_choices_match_the_sizes_the_server_and_the_widget_use() -> None:
    opts = _manifest_options()
    opt = opts["bar_width"]
    assert [c["value"] for c in opt["choices"]] == list(STATUS_BAR_WIDTHS)
    assert opt["default"] == "normal"
    assert opt["show_if"] == {"mode": "bar", "orientation": "vertical"}
    for choice in opt["choices"]:
        assert f"({STATUS_BAR_WIDTHS[choice['value']]} px)" in choice["label"]
    assert [c["value"] for c in opts["orientation"]["choices"]] == ["horizontal", "vertical"]
    assert opts["orientation"]["default"] == "horizontal"
    assert opts["orientation"]["show_if"] == {"mode": "bar"}
    assert [c["value"] for c in opts["bar_side"]["choices"]] == ["left", "right"]
    assert opts["bar_side"]["show_if"] == {"mode": "bar", "orientation": "vertical"}
    assert opts["overlay"]["type"] == "boolean"
    assert opts["overlay"]["default"] is False
    assert opts["overlay"]["show_if"] == {"mode": "bar"}

    client_js = (PLUGIN_DIR / "client.js").read_text(encoding="utf-8")
    table = re.search(r"const BAR_WIDTHS = \{([^}]*)\};", client_js)
    assert table, "client.js no longer declares BAR_WIDTHS"
    in_client = {k: int(v) for k, v in re.findall(r"(\w+):\s*(\d+)", table.group(1))}
    assert in_client == dict(STATUS_BAR_WIDTHS)


def test_fetch_passes_the_placement_options_to_the_widget() -> None:
    app = Flask(__name__)
    app.config["DEVICE_STATUS"] = {}
    quiet = {
        name: False
        for name in (
            "show_battery",
            "show_wifi",
            "show_broker",
            "show_firmware_updates",
            "show_temperature",
            "show_humidity",
        )
    }
    with app.app_context():
        defaults = server.fetch(dict(quiet), {}, ctx={})
        placed = server.fetch(
            {
                **quiet,
                "orientation": "vertical",
                "bar_side": "right",
                "bar_width": "slim",
                "overlay": True,
            },
            {},
            ctx={},
        )
    assert (defaults["orientation"], defaults["bar_side"], defaults["bar_width"]) == (
        "horizontal",
        "left",
        "normal",
    )
    assert defaults["overlay"] is False
    assert (placed["orientation"], placed["bar_side"], placed["bar_width"]) == (
        "vertical",
        "right",
        "slim",
    )
    assert placed["overlay"] is True


def _bar(page: Page) -> Any:
    return next(c for c in page.cells if c.id == page.status_bar_cell_id)


def _assert_tiles_beside(page: Page, w: int, h: int, side: str) -> None:
    """The bar down ``side`` at full height, the other cells exactly
    filling the band beside it: no gap, no overlap."""
    bar = _bar(page)
    others = [c for c in page.cells if c.id != bar.id]
    assert (bar.y, bar.h) == (0, h)
    if side == "left":
        assert bar.x == 0
        assert min(c.x for c in others) == bar.w
        assert max(c.x + c.w for c in others) == w
    else:
        assert bar.x + bar.w == w
        assert min(c.x for c in others) == 0
        assert max(c.x + c.w for c in others) == bar.x
    assert min(c.y for c in others) == 0
    assert max(c.y + c.h for c in others) == h
    assert sum(c.w * c.h for c in others) == (w - bar.w) * h


def _set_bar(client: Any, pid: str, page: Page, **changes: str | bool | None) -> Any:
    return client.post(
        f"/pages/{pid}/cells/{_bar(page).id}",
        data=_bar_form(page, **changes),  # type: ignore[arg-type]
        headers={"X-Requested-With": "fetch"},
    )


@pytest.mark.parametrize(("panel"), [(296, 128), (792, 272), (1600, 1200)])
@pytest.mark.parametrize(("width", "px"), [("normal", 72), ("compact", 56), ("slim", 40)])
def test_vertical_orientation_moves_the_bar_down_the_left_side(
    app: Flask, tmp_path: Path, panel: tuple[int, int], width: str, px: int
) -> None:
    """The MagTag / Badger 2040 W (296x128) and the CrowPanel 5.79"
    (792x272) from the issue, and a large panel."""
    w, h = panel
    client = _client(app, w, h)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    before = _page(tmp_path, pid)

    resp = _set_bar(client, pid, before, orientation="vertical", bar_width=width)

    assert resp.get_json()["ok"] is True
    page = _page(tmp_path, pid)
    assert page.status_bar_cell_id == before.status_bar_cell_id
    assert (_bar(page).x, _bar(page).y, _bar(page).w, _bar(page).h) == (0, 0, px, h)
    assert len(page.cells) == 5
    _assert_tiles_beside(page, w, h, "left")
    # The 2x2 grid is still a 2x2 grid: cells that met on a line still do.
    assert len({c.x for c in page.cells if c.id != _bar(page).id}) == 2
    assert len({c.y for c in page.cells if c.id != _bar(page).id}) == 2


def test_side_width_and_back_to_horizontal(app: Flask, tmp_path: Path) -> None:
    client = _client(app, 792, 272)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    start = _page(tmp_path, pid)
    _assert_tiles(start, 792, 272)

    _set_bar(client, pid, start, orientation="vertical", bar_side="right")
    page = _page(tmp_path, pid)
    assert (_bar(page).x, _bar(page).w) == (792 - 72, 72)
    _assert_tiles_beside(page, 792, 272, "right")

    # Width on the side it is on: the column thins, the cells take the rest.
    _set_bar(client, pid, page, bar_width="slim")
    page = _page(tmp_path, pid)
    assert (_bar(page).x, _bar(page).w) == (792 - 40, 40)
    _assert_tiles_beside(page, 792, 272, "right")

    # Over to the other side.
    _set_bar(client, pid, page, bar_side="left")
    page = _page(tmp_path, pid)
    assert (_bar(page).x, _bar(page).w) == (0, 40)
    _assert_tiles_beside(page, 792, 272, "left")

    # And back across the top, at the height it had.
    _set_bar(client, pid, page, orientation="horizontal")
    page = _page(tmp_path, pid)
    assert [(c.x, c.y, c.w, c.h) for c in page.cells] == [(c.x, c.y, c.w, c.h) for c in start.cells]


def test_vertical_bar_cell_grows_with_the_gap(app: Flask, tmp_path: Path) -> None:
    """Same rule as the bar across the top: the cell is stored with the
    gap's padding on top of the bar's own width, and Width keeps it."""
    client = _client(app, 800, 600)
    pid = _new(client)
    client.post(f"/pages/{pid}", data={"gap": "40"})
    client.post(f"/pages/{pid}/status-bar/toggle")

    _set_bar(client, pid, _page(tmp_path, pid), orientation="vertical")
    page = _page(tmp_path, pid)
    assert _bar(page).w == 72 + 20 + 10

    _set_bar(client, pid, page, bar_width="compact")
    page = _page(tmp_path, pid)
    assert _bar(page).w == 56 + 20 + 10
    _assert_tiles_beside(page, 800, 600, "left")


def test_vertical_bar_too_wide_for_the_panel_is_refused(app: Flask, tmp_path: Path) -> None:
    client = _client(app, 160, 400)
    pid = _new(client, layout="1_cell")
    client.post(f"/pages/{pid}/status-bar/toggle")
    page = _page(tmp_path, pid)

    resp = _set_bar(client, pid, page, orientation="vertical", bar_width="normal")

    assert resp.get_json()["ok"] is False
    assert "too narrow" in resp.get_json()["message"]
    assert _page(tmp_path, pid) == page
    # The slim one leaves 120 px and is taken.
    assert _set_bar(client, pid, page, orientation="vertical", bar_width="slim").get_json()["ok"]
    _assert_tiles_beside(_page(tmp_path, pid), 160, 400, "left")


def test_panel_too_short_for_a_bar_across_the_top_gets_the_slim_column(
    app: Flask, tmp_path: Path
) -> None:
    """A 250x122 panel has no room for even the slim bar across the top
    and was refused. It is wide enough for a column, and the Orientation
    option is only reachable once the bar exists, so the toggle adds one."""
    assert _status_bar_width_for_panel(250) == "slim"
    assert _status_bar_width_for_panel(40 + STATUS_BAR_MIN_REMAINING_PX) == "slim"
    assert _status_bar_width_for_panel(39 + STATUS_BAR_MIN_REMAINING_PX) is None
    client = _client(app, 250, 122)
    pid = _new(client, layout="2_columns")

    resp = client.post(f"/pages/{pid}/status-bar/toggle", headers={"X-Requested-With": "fetch"})

    assert "down the left side" in resp.get_json()["message"]
    page = _page(tmp_path, pid)
    assert page.status_bar_enabled is True
    bar = _bar(page)
    assert (bar.x, bar.y, bar.w, bar.h) == (0, 0, 40, 122)
    assert bar.options["orientation"] == "vertical"
    assert bar.options["bar_width"] == "slim"
    _assert_tiles_beside(page, 250, 122, "left")


@pytest.mark.parametrize("side", ["left", "right"])
def test_toggle_off_gives_the_side_band_back(app: Flask, tmp_path: Path, side: str) -> None:
    client = _client(app, 792, 272)
    pid = _new(client)
    plain = _page(tmp_path, pid)
    client.post(f"/pages/{pid}/status-bar/toggle")
    _set_bar(client, pid, _page(tmp_path, pid), orientation="vertical", bar_side=side)

    client.post(f"/pages/{pid}/status-bar/toggle")

    page = _page(tmp_path, pid)
    assert page.status_bar_enabled is False
    assert page.status_bar_cell_id is None
    assert sorted((c.x, c.y, c.w, c.h) for c in page.cells) == sorted(
        (c.x, c.y, c.w, c.h) for c in plain.cells
    )


@pytest.mark.parametrize("side", ["left", "right"])
def test_layout_preset_keeps_the_vertical_bar_on_its_side(
    app: Flask, tmp_path: Path, side: str
) -> None:
    client = _client(app, 792, 272)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    _set_bar(client, pid, _page(tmp_path, pid), orientation="vertical", bar_side=side)
    before = _bar(_page(tmp_path, pid))

    client.post(f"/pages/{pid}/layout", data={"layout": "2_columns"})

    page = _page(tmp_path, pid)
    assert _bar(page) == before
    assert len(page.cells) == 3
    _assert_tiles_beside(page, 792, 272, side)
    # The editor still recognises the preset in the band beside the bar.
    html = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert html  # renders with a vertical bar
    with app.test_request_context():
        from app.page_routes import _editor_context

        assert _editor_context(page)["active_layout"] == "2_columns"


def test_place_status_bar_scales_edges_not_sizes() -> None:
    """Three unequal columns under a top bar, moved beside a left one:
    every shared line is still shared and the band is filled exactly."""
    from app.state.page_store import Cell

    def cell(i: str, x: int, y: int, w: int, h: int) -> Cell:
        return Cell(id=i, plugin=None, x=x, y=y, w=w, h=h, options={})

    cells = [
        cell("bar", 0, 0, 797, 24),
        cell("a", 0, 24, 265, 251),
        cell("b", 265, 24, 266, 251),
        cell("c", 531, 24, 266, 251),
    ]
    placed = _place_status_bar(cells, "bar", "left", 41)
    assert placed is not None
    bar, a, b, c = placed
    assert (bar.x, bar.y, bar.w, bar.h) == (0, 0, 41, 275)
    assert a.x == 41
    assert a.x + a.w == b.x
    assert b.x + b.w == c.x
    assert c.x + c.w == 797
    assert {(k.y, k.h) for k in (a, b, c)} == {(0, 275)}
    # Nothing to do is nothing done.
    assert _place_status_bar(cells, "bar", "top", 24) is cells
    # A column that would leave the cells under the minimum is refused.
    assert _place_status_bar(cells, "bar", "left", 797 - STATUS_BAR_MIN_REMAINING_PX + 1) is None


# -- #639: overlay -----------------------------------------------------


def _hydrated(app: Flask, page: Page, w: int, h: int) -> dict[str, Any]:
    from app.composer import _hydrate_page

    page_dict = page.model_dump(mode="json", exclude_none=True)
    page_dict["panel"] = {"w": w, "h": h}
    with app.test_request_context():
        return _hydrate_page(page_dict, preview=True, sample=True)


@pytest.mark.parametrize(
    "placement",
    [
        {},
        {"orientation": "vertical"},
        {"orientation": "vertical", "bar_side": "right", "show_identity": None},
    ],
)
def test_overlay_leaves_the_saved_layout_and_gives_the_cells_the_panel(
    app: Flask, tmp_path: Path, placement: dict[str, Any]
) -> None:
    """Overlay is a way of drawing, not a layout: the saved cells stay side
    by side (so every editor tool still works on them), and the composer
    fits the content to the whole panel with the bar on top."""
    client = _client(app, 792, 272)
    pid = _new(client, layout="1_cell")
    client.post(f"/pages/{pid}/status-bar/toggle")
    _set_bar(client, pid, _page(tmp_path, pid), **placement)
    before = _page(tmp_path, pid)

    beside = _hydrated(app, before, 792, 272)
    assert [(c["x"], c["y"], c["w"], c["h"]) for c in beside["cells"]] == [
        (c.x, c.y, c.w, c.h) for c in before.cells
    ]
    assert not any(c["overlay"] for c in beside["cells"])

    assert _set_bar(client, pid, before, overlay=True).get_json()["ok"] is True
    page = _page(tmp_path, pid)
    assert _bar(page).options["overlay"] is True
    assert [(c.x, c.y, c.w, c.h) for c in page.cells] == [
        (c.x, c.y, c.w, c.h) for c in before.cells
    ]

    over = _hydrated(app, page, 792, 272)
    bar = next(c for c in over["cells"] if c["id"] == page.status_bar_cell_id)
    content = next(c for c in over["cells"] if c["id"] != page.status_bar_cell_id)
    assert (content["x"], content["y"], content["w"], content["h"]) == (0, 0, 792, 272)
    assert bar["overlay"] is True and content["overlay"] is False
    stored = _bar(page)
    assert (bar["x"], bar["y"], bar["w"], bar["h"]) == (stored.x, stored.y, stored.w, stored.h)
    # The widget is told to draw the plate, and which way up.
    assert bar["data"]["overlay"] is True
    assert bar["data"]["orientation"] == placement.get("orientation", "horizontal")
    assert bar["data"]["show_identity"] is (placement.get("show_identity", True) is not None)

    # Off again: back beside the cells.
    _set_bar(client, pid, page, overlay=None)
    again = _hydrated(app, _page(tmp_path, pid), 792, 272)
    assert [(c["x"], c["y"], c["w"], c["h"]) for c in again["cells"]] == [
        (c["x"], c["y"], c["w"], c["h"]) for c in beside["cells"]
    ]


def test_overlaid_bar_sits_inside_the_matting_of_the_cell_it_covers(
    app: Flask, tmp_path: Path
) -> None:
    """With a gap, the content cell is inset by the matting on every side.
    The bar drawn over it is inset the same, so its plate lands in the
    corner of the content and not across the matting."""
    client = _client(app, 800, 600)
    pid = _new(client, layout="1_cell")
    client.post(f"/pages/{pid}", data={"gap": "40"})
    client.post(f"/pages/{pid}/status-bar/toggle")

    _set_bar(client, pid, _page(tmp_path, pid), overlay=True)
    over = _hydrated(app, _page(tmp_path, pid), 800, 600)
    bar, content = over["cells"]
    assert (content["x"], content["y"], content["w"], content["h"]) == (20, 20, 760, 560)
    assert (bar["x"], bar["y"], bar["w"]) == (20, 20, 760)


def test_the_widget_draws_the_way_the_cell_lies_not_the_way_an_option_says(
    app: Flask, tmp_path: Path
) -> None:
    """Something that writes the bar's options without re-laying the cells
    out (an import, another client) must not get a column drawn inside a
    row: the stored shape wins, and the next save here moves the bar."""
    client = _client(app, 792, 272)
    pid = _new(client, layout="1_cell")
    client.post(f"/pages/{pid}/status-bar/toggle")
    page = _page(tmp_path, pid)
    bar = _bar(page)
    stale = page.model_copy(
        update={
            "cells": [
                bar.model_copy(update={"options": {**bar.options, "orientation": "vertical"}}),
                *page.cells[1:],
            ]
        }
    )
    app.config["PAGE_STORE"].save(stale)

    drawn = _hydrated(app, stale, 792, 272)["cells"][0]
    assert (drawn["w"], drawn["h"]) == (792, 48)
    assert drawn["data"]["orientation"] == "horizontal"

    # Saving the bar's options as they stand puts the layout right.
    _set_bar(client, pid, _page(tmp_path, pid))
    healed = _page(tmp_path, pid)
    assert (_bar(healed).w, _bar(healed).h) == (72, 272)
    _assert_tiles_beside(healed, 792, 272, "left")
    assert _hydrated(app, healed, 792, 272)["cells"][0]["data"]["orientation"] == "vertical"


def test_existing_dashboard_renders_exactly_as_before(app: Flask, tmp_path: Path) -> None:
    """A bar saved before these options existed has none of them: it stays
    across the top, beside the cells, and its layout is not touched by a
    save of its other options."""
    client = _client(app, 800, 600)
    pid = _new(client)
    client.post(f"/pages/{pid}/status-bar/toggle")
    page = _page(tmp_path, pid)
    bar = _bar(page)
    old_options = {
        k: v
        for k, v in bar.options.items()
        if k not in ("orientation", "bar_side", "bar_width", "overlay")
    }
    old = page.model_copy(
        update={"cells": [bar.model_copy(update={"options": old_options}), *page.cells[1:]]}
    )
    app.config["PAGE_STORE"].save(old)

    drawn = _hydrated(app, old, 800, 600)
    assert [(c["x"], c["y"], c["w"], c["h"]) for c in drawn["cells"]] == [
        (c.x, c.y, c.w, c.h) for c in old.cells
    ]
    assert not any(c["overlay"] for c in drawn["cells"])
    data = drawn["cells"][0]["data"]
    assert (data["orientation"], data["overlay"]) == ("horizontal", False)
