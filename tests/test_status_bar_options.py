"""Status bar styling options (#638, #639).

The widget's own drawing (Icon only applying to the title, the identity
switch, the bar height it holds) is asserted in
``plugins/tesserae_status/tests/clamp_check.mjs``, run by
``tests/test_widget_clamp_checks.py``. This file covers the server side:
the manifest, the payload, and the dashboard's auto-managed bar cell being
resized when its Height option changes.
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
    _status_bar_height_for_panel,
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
    assert opt["show_if"] == {"mode": "bar"}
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
