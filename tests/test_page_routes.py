"""Editor (M15): page + cell CRUD with the layout / autosave model."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from flask import Flask

from app.main import create_app
from app.state.page_store import PageStore


def _write_test_plugin(
    plugin_dir: Path,
    *,
    cell_options: list[dict[str, Any]],
    updates: dict[str, Any] | None = None,
) -> None:
    """Drop a minimal widget plugin at ``plugin_dir`` for editor tests
    that only need a valid plugin id + cell_option defaults."""
    plugin_dir.mkdir(parents=True)
    manifest = {
        "tesserae_compat": "1.x",
        "name": plugin_dir.name.replace("_", " ").title(),
        "version": "0.0.1",
        "kind": "widget",
        "supports": {"sizes": ["sm", "md", "lg"]},
        "cell_options": cell_options,
    }
    if updates is not None:
        manifest["updates"] = updates
    (plugin_dir / "plugin.json").write_text(json.dumps(manifest))
    (plugin_dir / "client.js").write_text("export default function () {}\n")


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    # Synthetic plugin sandbox: the editor tests need plugin ids that
    # exist + carry known cell-option defaults, but nothing renders here,
    # so we don't need the bundled widget set.
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_test_plugin(
        plugins_dir / "widget_a",
        cell_options=[
            {"name": "format", "type": "string", "label": "Format", "default": "24h"},
            {"name": "show_date", "type": "boolean", "label": "Show date", "default": True},
            {"name": "show_seconds", "type": "boolean", "label": "Show seconds", "default": False},
        ],
        updates={
            "on_change": [{"source": "test.clock", "selector_option": "format"}],
            "on_schedule": [{"kind": "daily", "suggested_at": "07:00"}],
        },
    )
    _write_test_plugin(plugins_dir / "widget_b", cell_options=[])
    _write_test_plugin(
        plugins_dir / "widget_c",
        cell_options=[
            {
                "name": "folder",
                "type": "select",
                "label": "Folder",
                "default": "",
                "choices": [{"value": "family", "label": "family (5)"}],
            }
        ],
    )

    a = create_app(
        testing=False,
        data_root=tmp_path / "data",
        plugins_dir=plugins_dir,
    )
    a.config["TESTING"] = True
    # These assertions describe the classic editor's markup. The v2 backend
    # contract has separate render-agnostic coverage.
    a.config["SETTINGS_STORE"].update_section("ui", {"dashboard_editor": "classic"})
    return a


def _sign_in(client) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


def _store(tmp_path: Path) -> PageStore:
    return PageStore(tmp_path / "data" / "core" / "pages.json")


def _new(client, **data: Any) -> str:
    """Create a dashboard, return its (random, opaque) id. Page ids are no
    longer derived from the name, so tests capture the id from the
    create redirect instead of guessing a slug."""
    resp = client.post("/pages/new", data=data or None, follow_redirects=False)
    assert resp.status_code in (302, 303), resp.status_code
    return urlsplit(resp.headers["Location"]).path.rstrip("/").rsplit("/", 1)[-1]


# -- /pages list + new -----------------------------------------------


def test_preview_returns_hydrated_state_per_panel(app: Flask, tmp_path: Path) -> None:
    """AJAX callers (the editor) get a JSON envelope back with the
    hydrated page state per requested panel size, so the iframe can
    patch in place rather than full-reload on every keystroke. Without
    the X-Requested-With header we keep the old flash-redirect shape so
    nothing existing breaks."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    from werkzeug.datastructures import MultiDict

    resp = client.post(
        f"/pages/{pid}/preview",
        data=MultiDict(
            [
                ("panels[]", "800x600"),
                ("panels[]", "400x300"),
            ]
        ),
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    groups = body["groups"]
    assert {(g["w"], g["h"]) for g in groups} == {(800, 600), (400, 300)}
    state = next(g["state"] for g in groups if g["w"] == 800)
    assert isinstance(state["cells"], list)
    assert len(state["cells"]) == 1
    assert state["cells"][0]["w"] == 800


def test_preview_falls_back_to_redirect_for_non_ajax(app: Flask, tmp_path: Path) -> None:
    """Plain-browser POSTs (no X-Requested-With) still flash + redirect
    so a stray direct hit doesn't 500 or leak JSON."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    resp = client.post(f"/pages/{pid}/preview", data={"name": "Home"})
    # _flash_save returns either redirect or 200 depending on the helper;
    # the important thing is the body isn't JSON.
    assert resp.content_type != "application/json"


def test_empty_list_renders_with_create_link(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    body = client.get("/pages").get_data(as_text=True)
    assert "No dashboards yet" in body
    assert "/pages/library/?create=1" in body


def _set_panel(app, w: int, h: int) -> None:
    """Force the panel dims for the test app. After M16 the page editor
    no longer takes panel_w/h directly, both come from settings."""
    settings = app.config["SETTINGS_STORE"]
    settings.update_section("app", {"panel_preset": "custom", "panel_w": w, "panel_h": h})


def test_create_page_with_default_layout(app: Flask, tmp_path: Path) -> None:
    """New pages create cells from a layout template at the settings-
    derived panel size. With the default '1_cell' layout, one full-panel
    unassigned cell appears."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    page = _store(tmp_path).get(pid)
    assert page is not None
    assert page.style == "bento" and page.cells[0].style is None
    assert page.panel is None  # derived from settings
    assert len(page.cells) == 1
    assert page.cells[0].plugin is None
    assert (page.cells[0].x, page.cells[0].y, page.cells[0].w, page.cells[0].h) == (0, 0, 800, 600)


def test_create_page_with_2x2_grid_layout(app: Flask, tmp_path: Path) -> None:
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Grid", layout="2x2_grid")
    page = _store(tmp_path).get(pid)
    assert page is not None
    assert len(page.cells) == 4
    assert (page.cells[0].x, page.cells[0].y, page.cells[0].w, page.cells[0].h) == (0, 0, 400, 300)
    assert (page.cells[3].x, page.cells[3].y, page.cells[3].w, page.cells[3].h) == (
        400,
        300,
        400,
        300,
    )


def test_duplicate_names_get_distinct_random_ids(app: Flask, tmp_path: Path) -> None:
    """Ids are random + opaque (not name-derived, hidden from the UI), so
    two dashboards with the same name coexist with distinct ids, no slug
    collision handling needed."""
    client = app.test_client()
    _sign_in(client)
    a = _new(client, name="Home")
    b = _new(client, name="Home")
    assert a != b
    store = _store(tmp_path)
    assert {p.id for p in store.list()} == {a, b}
    assert all(p.name == "Home" for p in store.list())


# -- page edit -------------------------------------------------------


def test_update_page_metadata_autosave_json(app: Flask, tmp_path: Path) -> None:
    """Autosave clients POST with X-Requested-With: fetch and get JSON
    back. Panel dims aren't part of the page edit anymore, they come
    from settings."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home")
    resp = client.post(
        f"/pages/{pid}",
        data={
            "name": "Living room",
            "gap": "16",
            "corner_radius": "8",
            "bleed_color": "#202020",
        },
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.status_code == 200
    assert resp.json == {"ok": True, "message": "Page saved."}
    page = _store(tmp_path).get(pid)
    assert page is not None
    assert page.name == "Living room"
    assert page.gap == 16


def test_custom_css_saves_and_reaches_the_compose_page(app: Flask, tmp_path: Path) -> None:
    """A dashboard's custom CSS (#366) is stored, printed into the compose
    page's own ``<style id="tesserae-custom-css">`` (composer.js copies it
    into every widget's shadow root from there), and cleaned so it can never
    close that tag: ``</style`` is neutralised, and an empty save clears it."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home")
    css = (
        '[data-widget="weather_now"] .w-title { display: none; }\n</STYLE><script>alert(1)</script>'
    )
    resp = client.post(
        f"/pages/{pid}",
        data={"custom_css": css},
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.status_code == 200
    page = _store(tmp_path).get(pid)
    assert page is not None
    assert '[data-widget="weather_now"] .w-title { display: none; }' in page.custom_css
    assert "</STYLE" not in page.custom_css
    assert "<\\/style><script>" in page.custom_css

    html = client.get(f"/compose/{pid}").get_data(as_text=True)
    assert '<style id="tesserae-custom-css">' in html
    assert '[data-widget="weather_now"] .w-title { display: none; }' in html
    assert "</STYLE><script>" not in html

    # A save that carries the field empty clears it; one without the field
    # leaves it alone (the rename form must not wipe it).
    client.post(f"/pages/{pid}", data={"name": "Still home"}, headers={"X-Requested-With": "fetch"})
    assert _store(tmp_path).get(pid).custom_css  # type: ignore[union-attr]
    client.post(f"/pages/{pid}", data={"custom_css": ""}, headers={"X-Requested-With": "fetch"})
    assert _store(tmp_path).get(pid).custom_css == ""  # type: ignore[union-attr]


def test_cadence_saved_from_the_dashboards_list_returns_to_the_list(
    app: Flask, tmp_path: Path
) -> None:
    """The list's Content updates form posts with ``return_to=list``: the
    setting is saved and the browser lands back on the list, not in the
    editor (tesserae-widget-underway#2). It is the list's only cadence form
    since the dashboard's wake interval was retired (#629)."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Ships")
    resp = client.post(f"/pages/{pid}", data={"refresh_minutes": "15", "return_to": "list"})
    assert resp.status_code == 302
    assert resp.location.rstrip("/").endswith("/pages")
    assert _store(tmp_path).get(pid).refresh_minutes == 15
    # The editor's own forms carry no return_to and still land in the editor.
    resp = client.post(f"/pages/{pid}", data={"refresh_minutes": "30"})
    assert resp.status_code == 302 and f"/pages/{pid}" in resp.location
    html = client.get("/pages").get_data(as_text=True)
    assert html.count('name="return_to" value="list"') == 1


def test_update_is_a_merge_not_a_replace(app: Flask, tmp_path: Path) -> None:
    """The editor posts TWO forms to this endpoint: the header rename form
    (just ``name``) and the dashboard form (icon / device_ids / …). Each
    must touch only the fields it carries, or the rename wipes the
    device bindings and the dashboard's stale state reverts the rename.
    Regression for both reported editor bugs."""
    client = app.test_client()
    _sign_in(client)
    # Bind a device so we can prove device_ids survives a name-only save.
    client.post("/onboarding/device", data={"id": "esp32_lab", "kind": "esp32_client"})
    pid = _new(client, name="Home")

    # Dashboard-shaped save (no name; sentinel marks it owns device_ids).
    client.post(
        f"/pages/{pid}",
        data={
            "icon": "music-notes",
            "device_ids": ["esp32_lab"],
            "device_ids_present": "1",
        },
        headers={"X-Requested-With": "fetch"},
    )
    page = _store(tmp_path).get(pid)
    assert page.device_ids == ["esp32_lab"] and page.icon == "music-notes"

    # Name-only save (the header rename form) must NOT wipe icon/device.
    client.post(
        f"/pages/{pid}", data={"name": "Living room"}, headers={"X-Requested-With": "fetch"}
    )
    page = _store(tmp_path).get(pid)
    assert page.name == "Living room"  # rename applied
    assert page.icon == "music-notes"  # icon survives too
    assert page.device_ids == ["esp32_lab"]  # device binding survives too

    # Dashboard save (no name) must NOT revert the rename.
    client.post(
        f"/pages/{pid}",
        data={"device_ids": ["esp32_lab"], "device_ids_present": "1"},
        headers={"X-Requested-With": "fetch"},
    )
    assert _store(tmp_path).get(pid).name == "Living room"  # bug 2: rename sticks

    # Dashboard form with the sentinel + no checkboxes clears the binding.
    client.post(
        f"/pages/{pid}",
        data={"device_ids_present": "1"},
        headers={"X-Requested-With": "fetch"},
    )
    assert _store(tmp_path).get(pid).device_ids == []


def test_panel_change_in_settings_propagates_to_compose(app: Flask) -> None:
    """The whole point of moving panel into settings: changing it
    re-sizes every page's render without per-page edits."""
    client = app.test_client()
    _sign_in(client)
    _set_panel(app, 600, 400)
    pid = _new(client, name="Home")
    resp = client.get(f"/compose/{pid}", environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
    assert b"width: 600px;" in resp.data
    # Now resize the panel via settings.
    _set_panel(app, 1000, 700)
    resp = client.get(f"/compose/{pid}", environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
    assert b"width: 1000px;" in resp.data


def test_delete_page_removes_it(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Doomed")
    client.post(f"/pages/{pid}/delete")
    assert _store(tmp_path).get(pid) is None


def test_bulk_delete_removes_only_selected(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    a = _new(client, name="A")
    b = _new(client, name="B")
    c = _new(client, name="C")
    client.post("/pages/bulk/delete", data={"page_ids": [a, b]})
    store = _store(tmp_path)
    assert store.get(a) is None and store.get(b) is None
    assert store.get(c) is not None  # unselected survives


# -- duplicate ------------------------------------------------------


def test_duplicate_page_creates_copy_with_suffixed_name(app: Flask, tmp_path: Path) -> None:
    """First duplicate of ``"Home"`` lands as ``"Home copy"`` with a fresh
    page id; the source row stays unchanged."""
    client = app.test_client()
    _sign_in(client)
    src_id = _new(client, name="Home")
    resp = client.post(f"/pages/{src_id}/duplicate", follow_redirects=False)
    assert resp.status_code in (302, 303)
    new_id = resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    assert new_id != src_id
    store = _store(tmp_path)
    copy = store.get(new_id)
    assert copy is not None
    assert copy.name == "Home copy"
    assert store.get(src_id) is not None and store.get(src_id).name == "Home"


def test_duplicate_page_collision_suffixes_with_number(app: Flask, tmp_path: Path) -> None:
    """A second duplicate of the same source lands as ``"Home copy 2"``,
    a third as ``"Home copy 3"``, etc."""
    client = app.test_client()
    _sign_in(client)
    src_id = _new(client, name="Home")
    for expected_name in ("Home copy", "Home copy 2", "Home copy 3"):
        resp = client.post(f"/pages/{src_id}/duplicate", follow_redirects=False)
        new_id = resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
        assert _store(tmp_path).get(new_id).name == expected_name


def test_duplicate_of_a_duplicate_strips_trailing_copy_suffix(app: Flask, tmp_path: Path) -> None:
    """Duplicating ``"Home copy"`` lands on ``"Home copy 2"`` (Finder /
    Google Docs convention), not ``"Home copy copy"``. Same for
    ``"Home copy 2"`` → ``"Home copy 3"``."""
    client = app.test_client()
    _sign_in(client)
    src_id = _new(client, name="Home")
    chain = [src_id]
    for expected_name in ("Home copy", "Home copy 2", "Home copy 3"):
        resp = client.post(f"/pages/{chain[-1]}/duplicate", follow_redirects=False)
        new_id = resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
        assert _store(tmp_path).get(new_id).name == expected_name
        chain.append(new_id)


def test_duplicate_page_regenerates_cell_ids_so_edits_dont_bleed(
    app: Flask, tmp_path: Path
) -> None:
    """Every cell in the copy gets a fresh id so a cell-level update on
    the copy can't write back to the source's cell. Plugin + options on
    the cells are preserved."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    src_id = _new(client, name="Home", layout="1_cell")
    src_cell = _store(tmp_path).get(src_id).cells[0]
    client.post(
        f"/pages/{src_id}/cells/{src_cell.id}",
        data={"plugin": "widget_a", "x": "0", "y": "0", "w": "800", "h": "600"},
    )
    resp = client.post(f"/pages/{src_id}/duplicate", follow_redirects=False)
    new_id = resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    copy = _store(tmp_path).get(new_id)
    assert len(copy.cells) == 1
    assert copy.cells[0].plugin == "widget_a"
    assert copy.cells[0].id != src_cell.id


def test_duplicate_missing_page_redirects_with_flash(app: Flask, tmp_path: Path) -> None:
    """Duplicating an unknown id flashes an error and redirects to the
    list rather than 500-ing or returning 404."""
    client = app.test_client()
    _sign_in(client)
    resp = client.post("/pages/does-not-exist/duplicate", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert resp.headers["Location"].rstrip("/").endswith("/pages")


def test_duplicate_json_returns_an_independent_dashboard(app: Flask, tmp_path: Path) -> None:
    from app.state.page_store import Cell, Page, Panel

    client = app.test_client()
    _sign_in(client)
    source = Page(
        id="source",
        name="Overview",
        panel=Panel(w=800, h=600),
        theme="dark",
        style="mono",
        refresh_minutes=30,
        status_bar_enabled=True,
        status_bar_cell_id="bar",
        cells=[
            Cell(
                id="bar",
                plugin="widget_a",
                x=0,
                y=0,
                w=800,
                h=48,
                options={"format": "24h", "nested": {"value": 1}},
            )
        ],
    )
    app.config["PAGE_STORE"].save(source)
    response = client.post("/pages/source/duplicate", data={"respond": "json"})
    assert response.status_code == 200
    data = response.get_json()
    assert data["ok"] is True
    row = data["page"]
    assert row["id"] != "source"
    assert row["name"] == "Overview copy"
    assert row["id"] in row["thumb"]
    copied = _store(tmp_path).get(row["id"])
    assert copied.theme == "dark" and copied.style == "mono"
    assert copied.panel == source.panel and copied.refresh_minutes == 30
    assert copied.cells[0].id != "bar"
    assert copied.status_bar_cell_id == copied.cells[0].id
    assert copied.cells[0].options == {"format": "24h", "nested": {"value": 1}}
    copied.cells[0].options["nested"]["value"] = 2
    app.config["PAGE_STORE"].save(copied)
    assert _store(tmp_path).get("source").cells[0].options["nested"]["value"] == 1


def test_duplicate_json_missing_dashboard_returns_an_error(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    response = client.post("/pages/missing/duplicate", data={"respond": "json"})
    assert response.status_code == 404
    assert response.get_json() == {
        "ok": False,
        "error": "This dashboard was deleted. Reload the lineup.",
    }


# -- layout apply ---------------------------------------------------


def test_apply_layout_reuses_existing_cells(app: Flask, tmp_path: Path) -> None:
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    page = _store(tmp_path).get(pid)
    cell_id = page.cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "x": "0", "y": "0", "w": "800", "h": "600"},
    )
    client.post(f"/pages/{pid}/layout", data={"layout": "2x2_grid"})
    page = _store(tmp_path).get(pid)
    assert len(page.cells) == 4
    assert page.cells[0].plugin == "widget_a"
    assert (page.cells[0].x, page.cells[0].y, page.cells[0].w, page.cells[0].h) == (0, 0, 400, 300)
    assert all(c.plugin is None for c in page.cells[1:])


def test_apply_layout_drops_surplus_cells(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    client.post(f"/pages/{pid}/layout", data={"layout": "1_cell"})
    page = _store(tmp_path).get(pid)
    assert len(page.cells) == 1


def test_apply_unknown_layout_via_fetch_returns_json(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home")
    resp = client.post(
        f"/pages/{pid}/layout",
        data={"layout": "nope"},
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.status_code == 200
    assert resp.json == {"ok": False, "message": "Unknown layout 'nope'."}


# -- per-cell padding override (v0.71.x) ---------------------------


def test_padding_override_saves_when_checkbox_ticked(app: Flask, tmp_path: Path) -> None:
    """Form parser: checkbox on + slider value → clamped int stored."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "padding_override_enabled": "1",
            "padding_override": "24",
        },
    )
    page = _store(tmp_path).get(pid)
    assert page.cells[0].padding_override == 24


def test_padding_override_clears_when_checkbox_off(app: Flask, tmp_path: Path) -> None:
    """Form parser: checkbox absent from the form-submitted subset
    resets the override back to None (inherit page gap), even when
    the slider value is still present in the form body."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    # Turn it on first.
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "padding_override_enabled": "1",
            "padding_override": "12",
        },
    )
    assert _store(tmp_path).get(pid).cells[0].padding_override == 12
    # Turn it off (checkbox absent).
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "padding_override": "12",
        },
    )
    assert _store(tmp_path).get(pid).cells[0].padding_override is None


def test_padding_override_ignored_when_partial_form_lacks_both_fields(
    app: Flask, tmp_path: Path
) -> None:
    """A partial-form autosave (e.g. only ``x/y/w/h`` from the layout
    editor) mustn't clobber the padding override the user set on the
    cell edit form."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "padding_override_enabled": "1",
            "padding_override": "16",
        },
    )
    # Partial POST with neither field present.
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a"})
    assert _store(tmp_path).get(pid).cells[0].padding_override == 16


def test_dither_override_saves_selected_mode(app: Flask, tmp_path: Path) -> None:
    """Advanced pane (issue #86): checkbox on + a mode → stored on the cell."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "dither_override_enabled": "1", "dither_mode": "none"},
    )
    assert _store(tmp_path).get(pid).cells[0].dither == "none"
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "dither_override_enabled": "1", "dither_mode": "auto"},
    )
    assert _store(tmp_path).get(pid).cells[0].dither == "auto"


def test_dither_override_clears_when_checkbox_off(app: Flask, tmp_path: Path) -> None:
    """Switch off (checkbox absent, select still present) resets to None so
    the cell falls back to the widget's manifest dither hint."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "dither_override_enabled": "1", "dither_mode": "none"},
    )
    assert _store(tmp_path).get(pid).cells[0].dither == "none"
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "dither_mode": "none"},  # checkbox absent
    )
    assert _store(tmp_path).get(pid).cells[0].dither is None


def test_dither_override_ignored_when_partial_form_lacks_both_fields(
    app: Flask, tmp_path: Path
) -> None:
    """A partial-form autosave (geometry only) must not wipe the override."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "dither_override_enabled": "1", "dither_mode": "auto"},
    )
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a"})
    assert _store(tmp_path).get(pid).cells[0].dither == "auto"


# -- status bar toggle (v0.71.0) -----------------------------------


def test_status_bar_toggle_hides_native_checkbox_behind_switch(app: Flask, tmp_path: Path) -> None:
    """The shared field--switch styles hide the native checkbox so the
    custom track is the section's only visible toggle control."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")

    body = client.get(f"/pages/{pid}").get_data(as_text=True)

    assert body.count('name="status_bar_enabled"') == 1
    assert 'class="form form--inline dx-status-bar-switch field--switch"' in body


def test_status_bar_toggle_returns_to_the_editor_without_a_referer(
    app: Flask, tmp_path: Path
) -> None:
    """#197: the toggle posts natively, and the redirect used to follow
    ``Referer``. Behind a proxy that strips it (HA ingress) that landed the
    user on the dashboard LIST, so flipping the switch looked like it had
    thrown the editing session away. The redirect names the page instead."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")

    resp = client.post(f"/pages/{pid}/status-bar/toggle", data={})

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/pages/{pid}")
    assert _store(tmp_path).get(pid).status_bar_enabled is True


def test_status_bar_toggle_inserts_cell_and_rescales(app: Flask, tmp_path: Path) -> None:
    """Flipping the status-bar switch on prepends a tesserae_status cell
    at (0, 0, panel.w, 48) and shifts + rescales existing cells into
    the (bar_h, panel.h) band so nothing overlaps."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    before = _store(tmp_path).get(pid)
    assert len(before.cells) == 4
    assert before.status_bar_enabled is False

    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    page = _store(tmp_path).get(pid)
    assert page.status_bar_enabled is True
    assert page.status_bar_cell_id is not None
    assert len(page.cells) == 5

    bar = page.cells[0]
    assert bar.id == page.status_bar_cell_id
    assert bar.plugin == "tesserae_status"
    assert (bar.x, bar.y, bar.w, bar.h) == (0, 0, 800, 48)
    assert bar.options["show_temperature"] is True
    assert bar.options["show_humidity"] is True
    assert bar.options["units"] == "metric"
    # Existing top-row cells rescaled into (48, 600), so their y starts
    # at 48 rather than 0, and their h shrinks by the (600-48)/600 ratio.
    top = [c for c in page.cells if c.plugin != "tesserae_status" and c.y < 300]
    assert top, "expected at least one top-row cell after rescale"
    assert all(c.y >= 48 for c in top)
    # Panel-full: bar top + rescaled cells reach the bottom of the panel.
    assert max(c.y + c.h for c in page.cells) <= 600


def test_status_bar_toggle_off_removes_cell_and_fills_vacated_space(
    app: Flask, tmp_path: Path
) -> None:
    """Flipping off removes the auto-managed cell and refits the
    remaining cells to the full panel, so the space the bar occupied
    is absorbed by the other widgets rather than left as a top strip
    of matting. The refit uses fit_cells_to_panel, so it's tolerant
    of layout edits made while the bar was on."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")

    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    client.post(f"/pages/{pid}/status-bar/toggle", data={})

    page = _store(tmp_path).get(pid)
    assert page.status_bar_enabled is False
    assert page.status_bar_cell_id is None
    assert len(page.cells) == 4
    # The refit fills the panel: the top row starts at y=0 and the
    # bottom row ends at (or very near) panel.h. No leftover strip.
    assert min(c.y for c in page.cells) == 0
    assert max(c.y + c.h for c in page.cells) >= 600 - 2


def test_status_bar_toggle_preserved_across_layout_change(app: Flask, tmp_path: Path) -> None:
    """Switching layout presets while the status bar is on keeps the
    bar cell at row 0 rather than remapping it into the preset's first
    slot."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    page = _store(tmp_path).get(pid)
    bar_id = page.status_bar_cell_id

    client.post(f"/pages/{pid}/layout", data={"layout": "2x2_grid"})
    page = _store(tmp_path).get(pid)
    assert page.status_bar_enabled is True
    assert page.status_bar_cell_id == bar_id
    assert page.cells[0].id == bar_id
    assert page.cells[0].plugin == "tesserae_status"
    # Four cells from the 2x2 preset, rescaled beneath the bar.
    assert len(page.cells) == 5
    for c in page.cells[1:]:
        assert c.y >= 48


def test_status_bar_cell_grows_with_gap_so_padding_fits(app: Flask, tmp_path: Path) -> None:
    """v0.71.x: when a page has a non-zero gap, the auto-inserted
    status bar cell's h grows by ``outer_pad + inner_pad`` so the
    composer's gap padding paints matting on all four sides of the
    bar without eating into the widget's usable content area."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    # Set a page-level gap; combined-endpoint autosave writes ``gap``
    # into the page metadata.
    client.post(f"/pages/{pid}", data={"gap": "40"})
    assert _store(tmp_path).get(pid).gap == 40

    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    page = _store(tmp_path).get(pid)
    bar = page.cells[0]
    # gap=40 -> outer_pad=20, inner_pad=10 -> bar h = 48+20+10 = 78.
    assert bar.h == 78
    # Cells below start at the bar's bottom, not just past 48 px.
    for c in page.cells[1:]:
        assert c.y >= 78


def test_status_bar_refuses_on_very_short_panel(app: Flask, tmp_path: Path) -> None:
    """A panel that's too short can't fit even the slim 24 px bar + at
    least STATUS_BAR_MIN_REMAINING_PX for the rest of the dashboard, and
    this one is too narrow for a bar down its side as well (#639: a wider
    one gets that; see tests/test_status_bar_options.py).
    Toggle endpoint refuses rather than crushing the layout."""
    _set_panel(app, 120, 120)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    page = _store(tmp_path).get(pid)
    assert page.status_bar_enabled is False


# -- cell CRUD ------------------------------------------------------


def test_add_empty_cell(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    # 1_cell default seeded one cell; add another empty.
    client.post(f"/pages/{pid}/cells")
    page = _store(tmp_path).get(pid)
    assert len(page.cells) == 2
    assert page.cells[-1].plugin is None


def test_assign_plugin_seeds_options(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "x": "0", "y": "0", "w": "400", "h": "300"},
    )
    cell = _store(tmp_path).get(pid).cells[0]
    assert cell.plugin == "widget_a"
    assert cell.options.get("format") == "24h"
    assert cell.options.get("show_date") is True


def test_change_plugin_resets_options(app: Flask, tmp_path: Path) -> None:
    """In the editor, picking a plugin reloads the form so the new
    plugin's option fields are rendered before the user touches them.
    Server-side, any submit that changes the plugin resets options to
    the new plugin's defaults, option keys from the old plugin would
    be stale against the new schema."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    # Step 1: assign widget_a. Options are seeded from widget_a's defaults.
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "x": "0", "y": "0", "w": "400", "h": "300"},
    )
    cell = _store(tmp_path).get(pid).cells[0]
    assert cell.plugin == "widget_a"
    assert cell.options["format"] == "24h"
    assert cell.options["show_seconds"] is False
    # Step 2: edit an option. plugin unchanged -> options come from the form.
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "x": "0",
            "y": "0",
            "w": "400",
            "h": "300",
            "opt_show_seconds": "on",
            "opt_format": "12h",
        },
    )
    cell = _store(tmp_path).get(pid).cells[0]
    assert cell.options["show_seconds"] is True
    assert cell.options["format"] == "12h"
    # Step 3: swap to widget_b -> widget_a's options shouldn't carry over.
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_b", "x": "0", "y": "0", "w": "400", "h": "300"},
    )
    cell = _store(tmp_path).get(pid).cells[0]
    assert cell.plugin == "widget_b"
    assert "show_seconds" not in cell.options
    assert "format" not in cell.options


def test_update_on_change_is_opt_in_and_resets_on_widget_change(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id

    # Assigning a capable widget retains the compatibility default: off.
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a"})
    assert _store(tmp_path).get(pid).cells[0].update_on_change is False

    # The complete editor form can enable and explicitly disable the policy.
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "update_on_change_present": "1",
            "update_on_change": "1",
        },
    )
    assert _store(tmp_path).get(pid).cells[0].update_on_change is True
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "update_on_change_present": "1"},
    )
    assert _store(tmp_path).get(pid).cells[0].update_on_change is False

    # Partial autosaves do not carry the checkbox marker and must preserve it.
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "update_on_change_present": "1",
            "update_on_change": "1",
        },
    )
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a", "zoom": "1.2"})
    assert _store(tmp_path).get(pid).cells[0].update_on_change is True

    # A different widget owns a different dependency and always starts off.
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_b"})
    assert _store(tmp_path).get(pid).cells[0].update_on_change is False


def test_grid_editor_only_shows_update_switch_for_capable_widget(
    app: Flask, tmp_path: Path
) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id

    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a"})
    html = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert 'name="update_on_change"' in html

    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_b"})
    html = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert 'name="update_on_change"' not in html


def test_update_schedule_defaults_to_boundary_and_preserves_partial_posts(
    app: Flask, tmp_path: Path
) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a"})

    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "update_schedule_present": "1",
            "update_schedule_enabled": "1",
            "update_schedule_timing": "boundary",
            "update_schedule_at": "07:00",
        },
    )
    schedule = _store(tmp_path).get(pid).cells[0].update_schedule
    assert schedule is not None and schedule.at is None

    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a", "zoom": "1.2"})
    schedule = _store(tmp_path).get(pid).cells[0].update_schedule
    assert schedule is not None and schedule.at is None

    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "update_schedule_present": "1",
            "update_schedule_enabled": "1",
            "update_schedule_timing": "custom",
            "update_schedule_at": "08:30",
        },
    )
    schedule = _store(tmp_path).get(pid).cells[0].update_schedule
    assert schedule is not None and schedule.at == "08:30"

    # Clearing a custom time falls back to the day boundary without rejecting
    # the rest of the cell form.
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={
            "plugin": "widget_a",
            "zoom": "1.4",
            "update_schedule_present": "1",
            "update_schedule_enabled": "1",
            "update_schedule_timing": "custom",
            "update_schedule_at": "",
        },
    )
    cell = _store(tmp_path).get(pid).cells[0]
    assert cell.zoom == 1.4
    assert cell.update_schedule is not None and cell.update_schedule.at is None

    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_b"})
    assert _store(tmp_path).get(pid).cells[0].update_schedule is None


def test_grid_editor_only_shows_schedule_for_capable_widget(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id

    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a"})
    html = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert 'name="update_schedule_enabled"' in html
    assert 'value="07:00"' in html

    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_b"})
    html = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert 'name="update_schedule_enabled"' not in html


def test_update_cell_zoom_round_trips(app: Flask, tmp_path: Path) -> None:
    """Per-cell content zoom is persisted on the cell so the slider
    survives saves and rides through to the panel render."""
    _set_panel(app, 400, 300)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "zoom": "1.5"},
    )
    cell = _store(tmp_path).get(pid).cells[0]
    assert cell.zoom == 1.5


def test_update_cell_zoom_clamps_to_model_bounds(app: Flask, tmp_path: Path) -> None:
    """The slider exposes 0.25–2.0; the persistence layer clamps the
    wider 0.25–3.0 envelope from _apply_cell_form so a wild explicit
    POST can't write a value the pydantic Cell rejects."""
    _set_panel(app, 400, 300)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a", "zoom": "10"})
    assert _store(tmp_path).get(pid).cells[0].zoom == 3.0
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a", "zoom": "0.1"})
    assert _store(tmp_path).get(pid).cells[0].zoom == 0.25


def test_update_cell_clamps_out_of_bounds(app: Flask, tmp_path: Path) -> None:
    _set_panel(app, 400, 300)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(
        f"/pages/{pid}/cells/{cell_id}",
        data={"plugin": "widget_a", "x": "999", "y": "-50", "w": "5000", "h": "5000"},
    )
    cell = _store(tmp_path).get(pid).cells[0]
    assert cell.x == 399
    assert cell.y == 0
    assert cell.w == 400
    assert cell.h == 300


def test_delete_cell(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2_columns")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(f"/pages/{pid}/cells/{cell_id}/delete")
    assert len(_store(tmp_path).get(pid).cells) == 1


# -- /compose iframe access ----------------------------------------


def test_compose_preview_overlay_present(app: Flask) -> None:
    """preview=1 turns on the per-cell overlay (number tag + click shim)
    used by the editor iframe."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home")
    resp = client.get(f"/compose/{pid}?preview=1", environ_overrides={"REMOTE_ADDR": "10.0.0.5"})
    assert resp.status_code == 200
    assert b"cell-tag" in resp.data
    assert b"cell-click-shim" in resp.data


def test_compose_preview_cells_are_drag_swappable(app: Flask, tmp_path: Path) -> None:
    """The preview overlay is the drag surface for reordering widgets
    (discussion #198): every non-status-bar cell is marked swappable and the
    drag script posts 'tesserae-cell-swap' up to the editor."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    body = client.get(
        f"/compose/{pid}?preview=1", environ_overrides={"REMOTE_ADDR": "10.0.0.5"}
    ).get_data(as_text=True)
    assert body.count('data-swappable="1"') == 4
    assert body.count("is-draggable") >= 4
    assert "tesserae-cell-swap" in body


def test_compose_preview_excludes_the_status_bar_from_dragging(app: Flask) -> None:
    """The status bar is pinned and the server refuses to swap it, so it is
    neither a drag source nor a drop target."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    body = client.get(
        f"/compose/{pid}?preview=1", environ_overrides={"REMOTE_ADDR": "10.0.0.5"}
    ).get_data(as_text=True)
    # Five cells now, but the bar isn't one of the swappable ones.
    assert body.count("cell-click-shim") >= 5
    assert body.count('data-swappable="1"') == 4


def test_push_render_carries_no_drag_code(app: Flask) -> None:
    """The drag layer is editor-only. A push render must not ship it: it would
    be dead weight in every frame and the headless renderer would screenshot
    the outlines."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    body = client.get(
        f"/compose/{pid}?for_push=1", environ_overrides={"REMOTE_ADDR": "10.0.0.5"}
    ).get_data(as_text=True)
    assert "tesserae-cell-swap" not in body
    assert "data-swappable" not in body
    assert "swap-ghost" not in body


def test_compose_without_preview_has_no_overlay(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home")
    resp = client.get(f"/compose/{pid}", environ_overrides={"REMOTE_ADDR": "10.0.0.5"})
    assert resp.status_code == 200
    assert b"cell-tag" not in resp.data
    assert b"cell-click-shim" not in resp.data


def test_compose_still_403s_from_lan_without_session(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home")
    with client.session_transaction() as sess:
        sess.clear()
    resp = client.get(f"/compose/{pid}", environ_overrides={"REMOTE_ADDR": "10.0.0.5"})
    assert resp.status_code == 403


def test_nav_link_present(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    body = client.get("/settings", follow_redirects=True).get_data(as_text=True)
    assert "/pages" in body


def test_page_icon_normalises_ph_prefix() -> None:
    """Phosphor names are stored bare; a stray 'ph-' prefix (legacy data
    or pasted value) is stripped so templates don't render 'ph-ph-x'."""
    from app.state.page_store import Page

    assert Page(id="a", name="A", icon="ph-house").icon == "house"
    assert Page(id="b", name="B", icon="house").icon == "house"
    assert Page(id="c", name="C", icon="ph-").icon is None
    assert Page(id="d", name="D", icon=None).icon is None


# -- device binding (multi-head) ------------------------------------


def test_page_device_id_migrates_to_device_ids() -> None:
    """Legacy pages stored a single ``device_id``; the model now keeps a
    ``device_ids`` list. A before-validator migrates old records on load
    so saved dashboards survive the schema change."""
    from app.state.page_store import Page

    legacy = Page.model_validate({"id": "a", "name": "A", "device_id": "pi_bin_lounge"})
    assert legacy.device_ids == ["pi_bin_lounge"]
    null_legacy = Page.model_validate({"id": "b", "name": "B", "device_id": None})
    assert null_legacy.device_ids == []
    fresh = Page.model_validate({"id": "c", "name": "C"})
    assert fresh.device_ids == []
    new_shape = Page.model_validate({"id": "d", "name": "D", "device_ids": ["x", "y"]})
    assert new_shape.device_ids == ["x", "y"]


def test_update_page_binds_multiple_devices_and_drops_unknown(app: Flask, tmp_path: Path) -> None:
    """The editor's device picker is now checkboxes (``device_ids``).
    Multiple ids are kept; unknown ids and built-in kinds are dropped so
    a page can't bind to something unbindable."""
    client = app.test_client()
    _sign_in(client)
    client.post("/onboarding/device", data={"id": "esp32_lab", "kind": "esp32_client"})
    client.post("/onboarding/device", data={"id": "esp32_den", "kind": "esp32_client"})
    pid = _new(client, name="Home")
    resp = client.post(
        f"/pages/{pid}",
        data={
            "name": "Home",
            # unknown 'ghost' + built-in kind 'esp32_client' both dropped.
            "device_ids": ["esp32_lab", "esp32_den", "ghost", "esp32_client"],
        },
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.status_code == 200
    page = _store(tmp_path).get(pid)
    assert page is not None
    assert page.device_ids == ["esp32_lab", "esp32_den"]


def test_editor_shows_one_preview_per_aspect_and_checked_devices(app: Flask) -> None:
    """Binding two devices of differing aspect ratios renders a preview
    card per aspect, and the picker pre-checks the bound devices."""
    client = app.test_client()
    _sign_in(client)
    client.post("/onboarding/device", data={"id": "esp32_wide", "kind": "esp32_client"})
    client.post(
        "/onboarding/device",
        data={"id": "esp32_tall", "kind": "esp32_client", "panel_orientation": "portrait"},
    )
    pid = _new(client, name="Home")
    client.post(
        f"/pages/{pid}",
        data={"name": "Home", "device_ids": ["esp32_wide", "esp32_tall"]},
        headers={"X-Requested-With": "fetch"},
    )
    body = client.get(f"/pages/{pid}").get_data(as_text=True)
    # One landscape (800x480) + one portrait (480x800) preview = two cards.
    assert body.count('class="thumb-frame preview-frame"') == 2
    assert "w=800&amp;h=480" in body
    assert "w=480&amp;h=800" in body
    # Both devices are pre-checked checkboxes named device_ids (the
    # schedule dialogs further down carry their own display picker).
    editor_only = body.split("<dialog", 1)[0]
    assert editor_only.count('name="device_ids"') == 2
    assert editor_only.count("checked") >= 2


def test_multiselect_cell_option_coercion() -> None:
    """A ``multiselect`` option normalises to a clean string list across the
    two form shapes: a Werkzeug MultiDict (persist) and the plain dict the
    preview demux builds (scalar for one pick, list for several)."""
    from werkzeug.datastructures import MultiDict

    from app.page_routes import _coerce_cell_option

    field = {"name": "entities", "type": "multiselect", "default": []}

    # Persist path, several checked boxes arrive as repeated keys.
    md = MultiDict([("opt_entities", "light.a"), ("opt_entities", "light.b")])
    assert _coerce_cell_option(field, md.get("opt_entities"), md) == ["light.a", "light.b"]

    # Preview path, demux already promoted >1 to a list.
    plain = {"opt_entities": ["light.a", "light.b"]}
    assert _coerce_cell_option(field, plain["opt_entities"], plain) == ["light.a", "light.b"]

    # Preview path, a single check stays scalar; absent / blank → empty.
    assert _coerce_cell_option(field, "light.a", {"opt_entities": "light.a"}) == ["light.a"]
    assert _coerce_cell_option(field, None, {}) == []
    assert _coerce_cell_option(field, "", {"opt_entities": ""}) == []


def _render_multiselect(app: Flask, value: Any, options: list[dict[str, str]]) -> str:
    with app.app_context():
        tmpl = app.jinja_env.from_string(
            "{% from '_components.html' import multiselect_field %}"
            "{{ multiselect_field('f', 'entities', 'Entities', value=value, options=options) }}"
        )
        return tmpl.render(value=value, options=options)


def _multiselect_checkbox_order(app: Flask, value: Any, options: list[dict[str, str]]) -> list[str]:
    """Render the ``multiselect_field`` macro and pull the checkbox
    values back out in DOM order (which is the order they'd submit in)."""
    import re

    html = _render_multiselect(app, value, options)
    return re.findall(r'type="checkbox"[^>]*value="([^"]*)"', html)


def test_multiselect_renders_saved_selection_first_in_saved_order(app: Flask) -> None:
    """Regression for #94: the editor must render the checked options in
    the saved (``value``) order ahead of the unchecked ones, so a user's
    drag-reordered selection round-trips instead of reverting to the raw
    ``choices()`` order. Without this, saving any cell (e.g. a theme
    change fans out a save of every cell) rewrites the entity order to
    the default arrangement and wipes the user's ordering."""
    # choices() hands them back in a fixed (alphabetical) order...
    options = [
        {"value": "light.a", "label": "A"},
        {"value": "light.b", "label": "B"},
        {"value": "light.c", "label": "C"},
    ]
    # ...but the user saved a custom order with the middle one first.
    order = _multiselect_checkbox_order(app, ["light.c", "light.a"], options)
    # Checked entries lead, in saved order; the unchecked one trails.
    assert order == ["light.c", "light.a", "light.b"]


def test_multiselect_tolerates_bare_string_and_missing_value(app: Flask) -> None:
    """The macro accepts a bare-string or empty ``value`` (unset option)
    without dropping or reordering the unchecked choices."""
    options = [
        {"value": "light.a", "label": "A"},
        {"value": "light.b", "label": "B"},
    ]
    assert _multiselect_checkbox_order(app, "light.b", options) == ["light.b", "light.a"]
    assert _multiselect_checkbox_order(app, None, options) == ["light.a", "light.b"]


def test_multiselect_keeps_saved_values_the_choices_no_longer_list(app: Flask) -> None:
    """Regression for #323: with Home Assistant unreachable, choices()
    is only a guidance hint, so the saved entities had no checkbox and
    the save-every-form before a cell swap cleared them. They now render
    checked (and still submit), with the hint kept above the list."""
    hint = [{"value": "", "label": "Home Assistant unreachable, check URL + token"}]
    html = _render_multiselect(app, ["sensor.a", "light.b"], hint)
    import re

    checked = re.findall(r'type="checkbox"[^>]*value="([^"]*)"\s*checked', html)
    assert checked == ["sensor.a", "light.b"]
    assert "Home Assistant unreachable" in html
    assert "sensor.a (not in the current list)" in html

    # A saved entity HA no longer lists stays, in place, next to live ones.
    options = [{"value": "light.b", "label": "B"}, {"value": "light.c", "label": "C"}]
    assert _multiselect_checkbox_order(app, ["sensor.gone", "light.b"], options) == [
        "sensor.gone",
        "light.b",
        "light.c",
    ]


def test_multiselect_renders_accessible_reorder_handles(app: Flask) -> None:
    html = _render_multiselect(
        app,
        ["light.b", "light.a"],
        [
            {"value": "light.a", "label": "Desk"},
            {"value": "light.b", "label": "Hallway"},
        ],
    )

    assert html.count('class="multiselect-drag"') == 2
    assert html.count('draggable="true"') == 2
    assert 'aria-label="Reorder Hallway"' in html
    assert 'aria-keyshortcuts="ArrowUp ArrowDown Home End"' in html
    assert 'data-ms-order-status aria-live="polite"' in html


def test_multiselect_component_wires_mouse_touch_and_keyboard_reordering() -> None:
    source = (Path(__file__).parents[1] / "static" / "components.js").read_text(encoding="utf-8")
    styles = (Path(__file__).parents[1] / "static" / "style" / "forms.css").read_text(
        encoding="utf-8"
    )

    assert 'handle.addEventListener("dragstart"' in source
    assert 'list.addEventListener("drop"' in source
    assert 'handle.addEventListener("pointermove"' in source
    assert 'handle.addEventListener("keydown"' in source
    assert 'new Event("input", { bubbles: true })' in source
    assert ".multiselect-drag .ph" in styles
    assert "radial-gradient(circle, currentColor 1.5px" in styles
    assert ".multiselect-opt.is-selected + .multiselect-opt.is-selected" in styles
    assert "border-top-color: transparent" in styles
    drag_button = styles.split(".multiselect-drag {", 1)[1].split("}", 1)[0]
    assert "border-left" not in drag_button
    assert "box-shadow: none" in drag_button
    assert "transform: none" in drag_button


def test_select_with_unmatched_value_does_not_visually_choose_first_option(
    app: Flask, tmp_path: Path
) -> None:
    """An empty dynamic option must stay visibly empty instead of looking
    like the browser's first available choice is already saved.

    This is the Gallery failure mode: a newly selected widget stores
    ``folder=""`` (root), while the editor used to display ``family`` because
    it was the first runtime choice. The preview still rendered root, and the
    next unrelated save silently changed the folder to family.
    """
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Gallery", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_c"})

    body = client.get(f"/pages/{pid}").get_data(as_text=True)

    assert '<option value="" selected data-unmatched-option>(not set)</option>' in body
    assert '<option value="family" selected' not in body
    assert '<option value="family" >family (5)</option>' in body


def test_select_with_removed_value_preserves_and_labels_it(app: Flask) -> None:
    """A choice that disappeared from a dynamic source remains the selected
    submitted value until the user deliberately picks a replacement."""
    with app.app_context():
        tmpl = app.jinja_env.from_string(
            "{% from '_components.html' import select_field %}"
            "{{ select_field('f', 'entity', 'Entity', value=value, options=options) }}"
        )
        html = tmpl.render(
            value="sensor.removed",
            options=[{"value": "sensor.current", "label": "Current"}],
        )

    assert (
        '<option value="sensor.removed" selected data-unmatched-option>'
        "Unavailable: sensor.removed</option>"
    ) in html
    assert '<option value="sensor.current" selected' not in html


def _render_select(app: Flask, **kwargs: object) -> str:
    with app.app_context():
        tmpl = app.jinja_env.from_string(
            "{% from '_components.html' import select_field %}"
            "{{ select_field('f', 'n', 'L', value=value, options=options,"
            " blank_label=blank) }}"
        )
        return tmpl.render({"blank": None, **kwargs})


def test_select_matches_choice_of_a_different_type(app: Flask) -> None:
    """A value stored as a string still selects its numeric choice, rather
    than rendering an 'Unavailable' duplicate of an option that's right
    there in the list (kind defaults hold integer sleep intervals)."""
    html = _render_select(
        app,
        value="300",
        options=[{"value": 60, "label": "1 minute"}, {"value": 300, "label": "5 minutes"}],
    )

    assert "data-unmatched-option" not in html
    assert '<option value="300" selected>5 minutes</option>' in html


def test_select_with_blank_label_marks_only_the_unmatched_option(app: Flask) -> None:
    """A picker that offers its own blank choice must not end up with two
    selected options when the saved value is missing from the list; browsers
    honour the last one, which would silently move the value."""
    html = _render_select(
        app,
        value="sensor.removed",
        options=[{"value": "sensor.current", "label": "Current"}],
        blank="(default)",
    )

    assert html.count("selected") == 1
    assert '<option value="" >(default)</option>' in html
    assert (
        '<option value="sensor.removed" selected data-unmatched-option>'
        "Unavailable: sensor.removed</option>"
    ) in html


def test_select_with_blank_label_keeps_blank_selected_when_unset(app: Flask) -> None:
    """The caller's own blank option still covers the empty case, so no
    synthetic '(not set)' entry is added alongside it."""
    html = _render_select(
        app,
        value="",
        options=[{"value": "a", "label": "A"}],
        blank="(default)",
    )

    assert "data-unmatched-option" not in html
    assert '<option value="" selected>(default)</option>' in html


def test_select_accepts_tuple_options(app: Flask) -> None:
    """The (value, label) tuple form takes the same unmatched treatment as
    the dict form."""
    html = _render_select(app, value="zz", options=[("a", "A"), ("b", "B")])

    assert ('<option value="zz" selected data-unmatched-option>Unavailable: zz</option>') in html
    assert html.count("selected") == 1


# -- _ensure_cells_fit_panel ------------------------------------------------


def _stub_panel(w: int, h: int):
    """Minimal duck-typed Panel for _ensure_cells_fit_panel."""

    class _P:
        pass

    p = _P()
    p.w = w
    p.h = h
    return p


def test_grid_editor_ships_remove_cells_mode(app: Flask) -> None:
    """The custom layout editor exposes a remove-cells toggle and a
    swappable hint, the hover X alone is unreliable on small cells."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    html = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert "data-layout-delete-mode" in html
    assert 'aria-pressed="false"' in html
    assert "data-layout-hint-text" in html


def _make_page(cells: list[tuple[int, int, int, int]]):
    """Stand-alone Page object with stub plugin-less cells."""
    from app.state.page_store import Cell, Page

    return Page(
        id="p",
        name="P",
        cells=[
            Cell(id=f"c{i}", plugin=None, x=x, y=y, w=w, h=h)
            for i, (x, y, w, h) in enumerate(cells)
        ],
    )


def test_ensure_fit_leaves_cells_alone_when_in_bounds_same_orientation(app: Flask) -> None:
    """The most common multi-device case: bind a new device with a
    different aspect ratio but the same orientation, the existing cells
    fit within the new panel's bounds. Saved coords must NOT change —
    non-uniform rescaling here is what destroys edge alignment and
    "garbles" the layout."""
    from app.page_routes import _ensure_cells_fit_panel

    page = _make_page([(0, 0, 400, 240), (400, 0, 400, 240), (0, 240, 800, 240)])
    larger_landscape = _stub_panel(1024, 768)  # same landscape, different aspect
    with app.app_context():
        out = _ensure_cells_fit_panel(page, larger_landscape)
    assert [(c.x, c.y, c.w, c.h) for c in out.cells] == [
        (0, 0, 400, 240),
        (400, 0, 400, 240),
        (0, 240, 800, 240),
    ]


def test_ensure_fit_rescales_when_cells_overflow(app: Flask) -> None:
    """If any cell's right or bottom edge is past the new panel, the
    layout genuinely doesn't fit — rescale is required."""
    from app.page_routes import _ensure_cells_fit_panel

    page = _make_page([(0, 0, 800, 480), (200, 100, 700, 400)])
    smaller = _stub_panel(400, 300)
    with app.app_context():
        out = _ensure_cells_fit_panel(page, smaller)
    # All cells now within smaller panel bounds.
    for c in out.cells:
        assert c.x + c.w <= 400
        assert c.y + c.h <= 300


def test_ensure_fit_rescales_on_orientation_flip(app: Flask) -> None:
    """Landscape design → portrait panel needs a 90° rotation; saved
    coords are otherwise nonsensical."""
    from app.page_routes import _ensure_cells_fit_panel

    page = _make_page([(0, 0, 400, 240), (400, 0, 400, 240)])  # landscape
    portrait = _stub_panel(480, 800)
    with app.app_context():
        out = _ensure_cells_fit_panel(page, portrait)
    # Shouldn't be identical (rotation happened), all in bounds.
    coords_after = [(c.x, c.y, c.w, c.h) for c in out.cells]
    assert coords_after != [(0, 0, 400, 240), (400, 0, 400, 240)]
    for c in out.cells:
        assert c.x + c.w <= 480
        assert c.y + c.h <= 800


# -- pages-list grouping by device ----------------------------------


class _StubDevice:
    """Minimal duck-typed stand-in for ``app.device_loader.Device`` for
    the grouping helper's purposes: it only reads ``id``, ``display_name``
    and ``icon``."""

    def __init__(self, did: str, *, display_name: str, icon: str = "monitor") -> None:
        self.id = did
        self.display_name = display_name
        self.icon = icon


class _StubRegistry:
    def __init__(self, devices: list[_StubDevice]) -> None:
        self.devices = {d.id: d for d in devices}


def _page(pid: str, name: str, device_ids: list[str] | None = None):
    from app.state.page_store import Page

    return Page(id=pid, name=name, device_ids=device_ids or [], cells=[])


def test_group_pages_sorts_by_device_then_name() -> None:
    """Two devices with multiple pages each: device groups come out
    alphabetical by ``display_name``, and pages inside each group are
    case-insensitive alphabetical by ``name``."""
    from app.page_routes import _group_pages_for_index

    kitchen = _StubDevice("kitchen", display_name="Kitchen Panel")
    studio = _StubDevice("studio", display_name="Studio Display")
    registry = _StubRegistry([kitchen, studio])
    pages = [
        _page("s2", "Sunset board", ["studio"]),
        _page("k2", "Pantry list", ["kitchen"]),
        _page("k1", "Calendar", ["kitchen"]),
        _page("s1", "Morning briefing", ["studio"]),
    ]
    groups = _group_pages_for_index(pages, registry)
    assert [d.id for d, _ in groups] == ["kitchen", "studio"]
    assert [p.id for p in groups[0][1]] == ["k1", "k2"]
    assert [p.id for p in groups[1][1]] == ["s1", "s2"]


def test_flat_pages_lists_each_dashboard_once_alphabetically() -> None:
    """The "All" view: a dashboard bound to two displays is one entry (the
    grouped view repeats it), unbound ones are included, and the order is
    case-insensitive by name with the id as tie-break."""
    from app.page_routes import _flat_pages_for_index, _group_pages_for_index

    registry = _StubRegistry(
        [
            _StubDevice("kitchen", display_name="Kitchen"),
            _StubDevice("studio", display_name="Studio"),
        ]
    )
    pages = [
        _page("z", "zebra"),
        _page("both", "Both", ["kitchen", "studio"]),
        _page("b2", "apple", ["studio"]),
        _page("b1", "Apple", ["kitchen"]),
    ]
    grouped = [p.id for _d, group in _group_pages_for_index(pages, registry) for p in group]
    assert grouped.count("both") == 2
    flat = _flat_pages_for_index(pages)
    assert [p.id for p in flat] == ["b1", "b2", "both", "z"]


def test_group_pages_unbound_sorts_last() -> None:
    """An unbound page (no device_ids) lands in a None-keyed Unbound
    group that always sits after every bound device group."""
    from app.page_routes import _group_pages_for_index

    kitchen = _StubDevice("kitchen", display_name="Kitchen Panel")
    registry = _StubRegistry([kitchen])
    pages = [
        _page("u1", "Floating dashboard", []),
        _page("k1", "Calendar", ["kitchen"]),
    ]
    groups = _group_pages_for_index(pages, registry)
    assert len(groups) == 2
    assert groups[0][0].id == "kitchen"
    assert groups[1][0] is None
    assert [p.id for p in groups[1][1]] == ["u1"]


def test_group_pages_multi_device_binding_appears_under_every_device() -> None:
    """v0.69.6 (issue #52 item 1): a page bound to N live devices renders
    under each of their section heads, not just the first. Previously
    (pre-v0.69.6) the helper picked the first live device as a "primary"
    and hid the page from the others' groups, so a dashboard bound to
    "living-room" + "kitchen" only surfaced from one of them."""
    from app.page_routes import _group_pages_for_index

    kitchen = _StubDevice("kitchen", display_name="Kitchen Panel")
    studio = _StubDevice("studio", display_name="Studio Display")
    registry = _StubRegistry([kitchen, studio])
    pages = [_page("shared", "Family agenda", ["kitchen", "studio"])]
    groups = _group_pages_for_index(pages, registry)
    assert [d.id for d, _ in groups] == ["kitchen", "studio"]
    # Same page appears under both device groups.
    assert [p.id for p in groups[0][1]] == ["shared"]
    assert [p.id for p in groups[1][1]] == ["shared"]


def test_group_pages_primary_device_deletion_falls_through() -> None:
    """When a page's first device id no longer resolves, the helper
    walks to the next device in the list. The page lands in the group
    of its first live device, NOT Unbound."""
    from app.page_routes import _group_pages_for_index

    kitchen = _StubDevice("kitchen", display_name="Kitchen Panel")
    registry = _StubRegistry([kitchen])
    pages = [_page("p1", "Recipes", ["ghost", "kitchen"])]
    groups = _group_pages_for_index(pages, registry)
    assert len(groups) == 1
    assert groups[0][0].id == "kitchen"


def test_group_pages_all_devices_missing_falls_to_unbound() -> None:
    """A page bound only to deleted devices falls all the way through
    to Unbound rather than rendering against a phantom device."""
    from app.page_routes import _group_pages_for_index

    registry = _StubRegistry([])
    pages = [_page("p1", "Recipes", ["ghost-a", "ghost-b"])]
    groups = _group_pages_for_index(pages, registry)
    assert len(groups) == 1
    assert groups[0][0] is None
    assert [p.id for p in groups[0][1]] == ["p1"]


def test_group_pages_no_device_registry_treats_everything_as_unbound() -> None:
    """``devices=None`` (bare/test boot without a devices/ dir): every
    page falls through to Unbound rather than crashing on a missing
    registry attribute."""
    from app.page_routes import _group_pages_for_index

    pages = [_page("p1", "A", ["k1"]), _page("p2", "B", [])]
    groups = _group_pages_for_index(pages, devices=None)
    assert len(groups) == 1
    assert groups[0][0] is None
    assert [p.id for p in groups[0][1]] == ["p1", "p2"]


def test_materialize_cell_options_surfaces_re_enter_sentinel_on_secretbox_error() -> None:
    """v0.64.24 regression target (issue #29).

    When a widget's ``choices()`` function raises ``SecretBoxError``
    (because the plugin holds a ``_secret``-suffixed setting whose
    on-disk ciphertext can't be decrypted with the current SecretBox
    key, typically: ``TESSERAE_SECRET_KEY`` env var was set or
    changed across container restarts, or the data volume was
    restored from a backup), the editor used to swallow the
    exception and render the picker empty. The empty picker was
    impossible to diagnose from the UI.

    The current behaviour surfaces a single sentinel choice with a
    label pointing the user at where to re-enter the secret. Other
    exception types still fall through to the empty-list path so a
    transient network error in a different plugin doesn't shout
    ``re-enter the secret`` at the user."""
    from types import SimpleNamespace

    from app.page_routes import _materialize_cell_options
    from app.secret_box import SecretBoxError

    def boom_choices(name: str) -> Any:
        raise SecretBoxError("AES-GCM authentication failed: simulated")

    plugin = SimpleNamespace(
        id="ha_zones",
        manifest={
            "name": "Home Assistant Zones",
            "cell_options": [{"name": "entity", "type": "select", "choices_from": "entity"}],
        },
        server_module=SimpleNamespace(choices=boom_choices),
    )

    out = _materialize_cell_options([plugin])

    choices = out["ha_zones"][0]["choices"]
    assert len(choices) == 1, choices
    assert choices[0]["value"] == ""
    assert "Home Assistant Zones" in choices[0]["label"]
    assert "re-enter" in choices[0]["label"].lower()
    assert "Settings" in choices[0]["label"]


def test_materialize_cell_options_keeps_empty_fallback_for_unrelated_errors() -> None:
    """A network timeout or any non-SecretBoxError still gets the
    bare empty-list treatment, so the editor doesn't mis-blame
    decryption when the real issue is upstream (HA is offline, the
    plugin's HTTP request timed out, etc.). Catches the
    too-eager-blanket-catch regression."""
    from types import SimpleNamespace

    from app.page_routes import _materialize_cell_options

    def timeout_choices(name: str) -> Any:
        raise TimeoutError("HA reachable check timed out")

    plugin = SimpleNamespace(
        id="ha_zones",
        manifest={
            "name": "Home Assistant Zones",
            "cell_options": [{"name": "entity", "type": "select", "choices_from": "entity"}],
        },
        server_module=SimpleNamespace(choices=timeout_choices),
    )

    out = _materialize_cell_options([plugin])

    assert out["ha_zones"][0]["choices"] == []


def test_materialize_cell_options_runs_choices_in_widget_capability_scope(
    monkeypatch: Any,
) -> None:
    """Dynamic editor choices may fetch through a declared delegate such as
    ``ha_core`` and therefore need the same capability scope as ``fetch()``."""
    from types import SimpleNamespace

    from app.capabilities import _active, parse
    from app.page_routes import _materialize_cell_options

    widget_caps = parse("ha_zones", ["plugin:ha_core"])
    core_caps = parse("ha_core", ["network:ha.example"])
    monkeypatch.setattr(
        "app.capabilities._delegate_resolver",
        lambda plugin_id: core_caps if plugin_id == "ha_core" else None,
    )

    def choices(name: str) -> list[dict[str, str]]:
        active = _active.get()
        assert active is widget_caps
        assert active.allows_host("ha.example")
        return [{"value": "sensor.room", "label": "Room"}]

    plugin = SimpleNamespace(
        id="ha_zones",
        manifest={
            "cell_options": [{"name": "entity", "type": "select", "choices_from": "entity"}],
        },
        server_module=SimpleNamespace(choices=choices),
        capabilities=widget_caps,
    )

    result = _materialize_cell_options([plugin])

    assert result["ha_zones"][0]["choices"] == [{"value": "sensor.room", "label": "Room"}]


# -- freeform (canvas) dashboards integration (issue #60) ----------------


def test_create_freeform_dashboard_redirects_to_composer(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/pages/new", data={"name": "Wall", "layout_kind": "canvas"}, follow_redirects=False
    )
    assert resp.status_code == 302
    assert "/pages/canvas/c/" in resp.location
    pid = resp.location.rsplit("/", 1)[1]
    page = app.config["PAGE_STORE"].get(pid)
    assert page is not None and page.layout_kind == "canvas" and page.canvas is not None
    assert page.style == page.canvas.style == "bento"


def test_edit_canvas_page_redirects_to_composer(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout

    app.config["PAGE_STORE"].save(
        Page(id="cv", name="C", layout_kind="canvas", canvas=CanvasLayout())
    )
    resp = client.get("/pages/cv", follow_redirects=False)
    assert resp.status_code == 302 and resp.location.endswith("/pages/canvas/c/cv")


def test_dashboards_list_shows_freeform_badge_and_choice(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    from app.state.page_store import Page
    from app.state.panel_store import CanvasLayout

    app.config["PAGE_STORE"].save(
        Page(id="cv", name="Corner", layout_kind="canvas", canvas=CanvasLayout())
    )
    body = client.get("/pages").get_data(as_text=True)
    assert "Corner" in body and "Freeform" in body
    assert 'name="layout_kind"' in client.get("/pages/library/?create=1").text


def test_copy_widget_to_empty_cell(app: Flask, tmp_path: Path) -> None:
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")

    first, second, _, last = _store(tmp_path).get(pid).cells
    path = f"/pages/{pid}/cells"
    headers = {"X-Requested-With": "fetch"}

    def copy(src: str, dst: str) -> bool:
        return client.post(f"{path}/{dst}/copy", json={"source": src}, headers=headers).get_json()[
            "ok"
        ]

    assert not copy(first.id, last.id)
    client.post(f"{path}/{first.id}", data={"plugin": "widget_a"})
    client.post(f"{path}/{first.id}", data={"plugin": "widget_a", "opt_format": "12h"})
    assert not copy("unknown", last.id)
    assert not copy(first.id, "unknown")
    assert copy(first.id, last.id)
    clone = _store(tmp_path).get(pid).cells[3]
    assert (clone.id, clone.x, clone.y, clone.w, clone.h) == (
        last.id,
        last.x,
        last.y,
        last.w,
        last.h,
    )
    assert clone.plugin == "widget_a" and clone.options["format"] == "12h"
    client.post(f"{path}/{last.id}", data={"plugin": "widget_a", "opt_format": "24h"})
    assert not copy(first.id, last.id)
    assert _store(tmp_path).get(pid).cells[0].options["format"] == "12h"
    assert _store(tmp_path).get(pid).cells[3].options["format"] == "24h"
    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    bar = _store(tmp_path).get(pid).status_bar_cell_id
    assert bar and not copy(bar, second.id) and not copy(first.id, bar)


def test_swap_cells_exchanges_contents_not_boxes(app: Flask, tmp_path: Path) -> None:
    """Dragging one cell card onto another swaps the widgets while both
    boxes stay put (discussion #198). Geometry and cell ids belong to the
    slot, so list order, the status-bar index and preset detection are all
    unaffected by a move."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    page = _store(tmp_path).get(pid)
    first, last = page.cells[0], page.cells[3]
    ids_before = [c.id for c in page.cells]
    # Assign, then configure: a plugin change resets options to the new
    # widget's defaults, so the option has to land on a second post.
    client.post(f"/pages/{pid}/cells/{first.id}", data={"plugin": "widget_a"})
    client.post(
        f"/pages/{pid}/cells/{first.id}",
        data={"plugin": "widget_a", "opt_format": "12h"},
    )
    client.post(f"/pages/{pid}/cells/{last.id}", data={"plugin": "widget_b"})

    resp = client.post(
        f"/pages/{pid}/cells/{first.id}/swap",
        json={"target": last.id},
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True

    page = _store(tmp_path).get(pid)
    assert [c.id for c in page.cells] == ids_before  # ids + list order untouched
    assert page.cells[0].plugin == "widget_b"
    assert page.cells[3].plugin == "widget_a"
    # The widget's own settings travel with it.
    assert page.cells[3].options.get("format") == "12h"
    # Boxes never move.
    assert (page.cells[0].x, page.cells[0].y) == (0, 0)
    assert (page.cells[3].x, page.cells[3].y) == (400, 300)


def test_swap_cells_refuses_the_status_bar(app: Flask, tmp_path: Path) -> None:
    """``status_bar_cell_id`` names one specific cell; swapping its contents
    would leave the page claiming a status bar that renders something else."""
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    client.post(f"/pages/{pid}/status-bar/toggle", data={})
    page = _store(tmp_path).get(pid)
    assert page.status_bar_cell_id == page.cells[0].id

    resp = client.post(
        f"/pages/{pid}/cells/{page.cells[0].id}/swap",
        json={"target": page.cells[1].id},
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.get_json()["ok"] is False
    assert "status bar" in resp.get_json()["message"].lower()


def test_swap_cells_rejects_an_unknown_target(app: Flask, tmp_path: Path) -> None:
    _set_panel(app, 800, 600)
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    resp = client.post(
        f"/pages/{pid}/cells/{cell_id}/swap",
        json={"target": "nope"},
        headers={"X-Requested-With": "fetch"},
    )
    assert resp.get_json()["ok"] is False


def test_compose_is_never_cacheable(app: Flask) -> None:
    """A composition is live widget data; caching one is always wrong. It used
    to go out with no cache directives at all, which lets an intermediary cache
    it heuristically: behind a caching reverse proxy the editor's preview can be
    served a composition rendered by an older Tesserae, missing whatever the
    template gained since."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    for query in ("?preview=1", "?for_push=1", ""):
        resp = client.get(f"/compose/{pid}{query}", environ_overrides={"REMOTE_ADDR": "10.0.0.5"})
        assert resp.status_code == 200, query
        assert "no-store" in resp.headers.get("Cache-Control", ""), query


def test_editor_preview_iframe_carries_a_version_buster(app: Flask) -> None:
    """An upgrade must not be able to reuse a composition cached from the
    previous version, so the initial iframe src is version-stamped."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="2x2_grid")
    body = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert f"v={app.config['APP_VERSION']}" in body


# -- Updates cadence control -----------------------------------------


def test_preset_cadence_saves_as_itself(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    client.post(f"/pages/{pid}", data={"refresh_minutes": "30"})
    assert _store(tmp_path).get(pid).refresh_minutes == 30


def test_custom_cadence_comes_from_the_minutes_box(app: Flask, tmp_path: Path) -> None:
    """A cadence the presets don't cover (matching a battery panel's own
    wake interval) posts the sentinel plus a minutes value."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    client.post(
        f"/pages/{pid}",
        data={"refresh_minutes": "custom", "refresh_minutes_custom": "45"},
    )
    assert _store(tmp_path).get(pid).refresh_minutes == 45


def test_custom_cadence_without_a_value_keeps_the_stored_one(app: Flask, tmp_path: Path) -> None:
    """The sentinel on its own must not read as zero, which would quietly
    turn a refreshing dashboard into a push-only one."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    client.post(f"/pages/{pid}", data={"refresh_minutes": "15"})
    client.post(f"/pages/{pid}", data={"refresh_minutes": "custom", "refresh_minutes_custom": ""})
    assert _store(tmp_path).get(pid).refresh_minutes == 15


def test_custom_cadence_is_clamped_to_a_day(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    client.post(
        f"/pages/{pid}",
        data={"refresh_minutes": "custom", "refresh_minutes_custom": "99999"},
    )
    assert _store(tmp_path).get(pid).refresh_minutes == 1440


def test_a_non_preset_cadence_renders_as_custom_in_the_list(app: Flask, tmp_path: Path) -> None:
    """Before the custom box existed, a value set outside the dropdown had
    no matching option and the list rendered it as "only when pushed"."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    client.post(
        f"/pages/{pid}",
        data={"refresh_minutes": "custom", "refresh_minutes_custom": "45"},
    )
    body = client.get("/pages").get_data(as_text=True)
    assert '<option value="custom" selected>custom…</option>' in body
    assert 'value="45"' in body


def test_push_button_counts_only_live_bindings(app: Flask) -> None:
    """Issue #229: a deleted device leaves its id on any dashboard it shared,
    and the Push button counted raw ids, so the same row could read "unbound"
    (grouping resolves against the registry) and "Push to 2" at once."""
    from app.state.page_store import Page

    client = app.test_client()
    _sign_in(client)
    app.config["PAGE_STORE"].save(
        Page(id="orphaned", name="Orphaned", device_ids=["gone_a", "gone_b"], cells=[])
    )
    body = client.get("/pages").get_data(as_text=True)
    assert "Push to 2" not in body
    assert "no linked devices" in body


# -- a binding is a set of devices (issue #229) ---------------------------


def test_page_model_collapses_a_repeated_binding() -> None:
    """A repeated id used to double-list the dashboard under that device
    and inflate its "Push to N linked devices" count. Collapsing on load
    means an existing pages.json heals rather than needing a migration."""
    from app.state.page_store import Page

    page = Page(id="d", name="D", device_ids=["kitchen", "kitchen", "studio"], cells=[])
    assert page.device_ids == ["kitchen", "studio"]

    # Order is first-seen, so the page's primary device doesn't move.
    assert Page(id="d", name="D", device_ids=["b", "a", "b"], cells=[]).device_ids == ["b", "a"]


def test_group_pages_lists_a_repeated_binding_once() -> None:
    """Belt and braces for a binding assigned in-process, after the model
    validator has run."""
    from app.page_routes import _group_pages_for_index

    kitchen = _StubDevice("kitchen", display_name="Kitchen Panel")
    registry = _StubRegistry([kitchen])
    page = _page("d", "Family agenda", ["kitchen"])
    page.device_ids = ["kitchen", "kitchen"]  # assignment skips validation
    groups = _group_pages_for_index([page], registry)
    assert [d.id for d, _ in groups] == ["kitchen"]
    assert [p.id for p in groups[0][1]] == ["d"]


# -- archive ------------------------------------------------------


def _add_lineup(app: Flask, deck_id: str, name: str, page_ids: list[str]) -> None:
    """Store a manual lineup referencing ``page_ids`` so the archive guard
    has something to trip over."""
    from app.state.deck_model import Deck, DeckPage

    app.config["DECK_STORE"].upsert(
        Deck(id=deck_id, name=name, pages=[DeckPage(page_id=pid) for pid in page_ids])
    )


def test_archive_moves_page_to_the_archived_tab(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Old kitchen board")
    resp = client.post(f"/pages/{pid}/archive")
    assert resp.status_code in (302, 303)
    assert _store(tmp_path).get(pid).archived is True

    active = client.get("/pages").get_data(as_text=True)
    assert f"/pages/{pid}" not in active
    archived = client.get("/pages?tab=archived").get_data(as_text=True)
    assert f"/pages/{pid}" in archived
    assert "Restore" in archived


def test_tab_strip_counts_active_and_archived(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    a = _new(client, name="A")
    _new(client, name="B")
    client.post(f"/pages/{a}/archive")
    html = client.get("/pages").get_data(as_text=True)
    assert 'href="/pages?tab=archived"' in html
    # One active, one archived: both count pills render.
    assert html.count('<span class="seg-count">1</span>') == 2


def test_archive_refused_while_page_is_in_a_lineup(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Morning briefing")
    _add_lineup(app, "hall", "Hall lineup", [pid])
    resp = client.post(f"/pages/{pid}/archive", follow_redirects=True)
    assert _store(tmp_path).get(pid).archived is False
    html = resp.get_data(as_text=True)
    assert "Hall lineup" in html
    assert "Remove it from the lineup first" in html


def test_active_row_disables_archive_for_lineup_members(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Morning briefing")
    _add_lineup(app, "hall", "Hall lineup", [pid])
    html = client.get("/pages").get_data(as_text=True)
    assert f'action="/pages/{pid}/archive"' in html
    assert "In lineup: Hall lineup" in html
    assert '<span class="tg-count">1</span>lineup' in html


def test_unarchive_restores_the_page(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Parked")
    client.post(f"/pages/{pid}/archive")
    client.post(f"/pages/{pid}/unarchive")
    assert _store(tmp_path).get(pid).archived is False
    assert f"/pages/{pid}" in client.get("/pages").get_data(as_text=True)


def test_bulk_archive_skips_lineup_members(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    a = _new(client, name="A")
    b = _new(client, name="B")
    c = _new(client, name="C")
    _add_lineup(app, "hall", "Hall lineup", [b])
    resp = client.post("/pages/bulk/archive", data={"page_ids": [a, b]}, follow_redirects=True)
    store = _store(tmp_path)
    assert store.get(a).archived is True
    assert store.get(b).archived is False
    assert store.get(c).archived is False
    html = resp.get_data(as_text=True)
    assert "Archived 1 dashboard." in html
    assert "Skipped 1 still in a lineup" in html


def test_bulk_unarchive_restores_only_selected(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    a = _new(client, name="A")
    b = _new(client, name="B")
    client.post("/pages/bulk/archive", data={"page_ids": [a, b]})
    client.post("/pages/bulk/unarchive", data={"page_ids": [a]})
    store = _store(tmp_path)
    assert store.get(a).archived is False
    assert store.get(b).archived is True


def test_archived_pages_leave_the_go_to_page_picker(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    keep = _new(client, name="Keep")
    park = _new(client, name="Park")
    client.post(f"/pages/{park}/archive")
    ids = {row["id"] for row in client.get("/pages/dashboards.json").get_json()["pages"]}
    assert keep in ids
    assert park not in ids


def test_duplicate_of_an_archived_page_is_active(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Parked")
    client.post(f"/pages/{pid}/archive")
    resp = client.post(f"/pages/{pid}/duplicate", follow_redirects=False)
    new_id = resp.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    store = _store(tmp_path)
    assert store.get(new_id).archived is False
    assert store.get(pid).archived is True


def test_archived_flag_round_trips_through_pages_json(tmp_path: Path) -> None:
    from app.state.page_store import Page

    store = PageStore(tmp_path / "pages.json")
    store.save(Page(id="a", name="A", archived=True))
    store.save(Page(id="b", name="B"))
    reloaded = PageStore(tmp_path / "pages.json")
    assert reloaded.get("a").archived is True
    assert [p.id for p in reloaded.list_active()] == ["b"]
    assert {p.id for p in reloaded.list()} == {"a", "b"}


def test_editor_hosts_the_schedule_form_in_a_dialog(app: Flask) -> None:
    """Discussion #280: Add schedule / Edit open a <dialog> in the editor
    with the Lineups schedule form, posting back with ``next`` so the
    user never leaves the dashboard."""
    from app.state.schedule_model import Schedule

    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    app.config["SCHEDULE_STORE"].upsert(
        Schedule(
            id="morning", name="Morning push", page_id=pid, type="interval", interval_minutes=15
        )
    )
    html = client.get(f"/pages/{pid}").get_data(as_text=True)
    assert 'id="schedules"' in html
    assert 'data-open-schedule-dialog="schedule-dialog-new"' in html
    assert 'data-open-schedule-dialog="schedule-dialog-morning"' in html
    assert '<dialog id="schedule-dialog-new" class="wizard-dialog schedule-dialog"' in html
    assert '<dialog id="schedule-dialog-morning" class="wizard-dialog schedule-dialog"' in html
    assert 'value="Morning push"' in html
    assert f'<input type="hidden" name="next" value="/pages/{pid}#schedules">' in html
    assert 'action="/schedules/morning/update"' in html
    assert 'action="/schedules/new"' in html
    assert "condition-picker.js" in html
    # The old outbound links are gone; All schedules stays.
    assert "prefill_page" not in html
    assert 'href="/schedules"' in html


def test_dashboards_list_is_a_table_with_toolbar_and_opening_rows(app: Flask) -> None:
    """The Dashboards list is one table, like Settings › Devices: a toolbar
    (search, panel filter, Active / Archived, count), a head row, one row per
    dashboard with a status dot, thumbnail and its panel, and an opened-row
    panel holding the four figures and the row's own controls."""
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/settings/devices/add", data={"id": "lounge", "kind": "esp32_client", "name": "Lounge"}
    )
    assert resp.status_code == 302
    from app.state.page_store import Page

    store = app.config["PAGE_STORE"]
    store.save(Page(id="bound", name="Bound", device_ids=["lounge"], refresh_minutes=30))
    # A value stored before #629 is inert: the list shows the display's interval.
    store.save(Page(id="loose", name="Loose", sleep_interval_s=900))
    body = client.get("/pages").get_data(as_text=True)

    # Toolbar.
    assert 'placeholder="Search dashboards"' in body and "data-dashtable-search" in body
    assert "data-dashtable-filter" in body
    assert '<option value="lounge">Lounge</option>' in body
    assert '<option value="-">Not on a panel</option>' in body
    assert 'href="/pages?tab=archived"' in body
    assert "2 dashboards · 0 on a panel" in body
    # Head + rows, grouped by display: the group head names the panel, so
    # there is no Panel column.
    assert "dx-dc-panel" not in body
    assert body.count("data-dashrow ") == 2
    bound = body[body.index('id="dash-bound"') : body.index('id="dash-loose"')]
    assert 'data-panels="lounge"' in bound
    assert "Lounge" in bound and "every 30 min" in bound
    # The Wake column is the bound display's own interval (esp32_client: 60 s).
    assert '<span class="dx-dc dx-dc-wake">1 min</span>' in bound
    assert 'aria-controls="dashq-bound"' in bound and "dx-dash-select" in bound
    loose = body[body.index('id="dash-loose"') :]
    assert 'data-panels="-"' in loose[:2000]
    assert "not on a panel" in loose and "No panel" in loose
    assert '<span class="dx-dc dx-dc-wake">-</span>' in loose and 'data-sort-wake=""' in loose
    # Opened-row panel: status tiles, the refresh-settings band, actions.
    panel = body[body.index('id="dashq-bound"') : body.index('id="dash-loose"')]
    for label in ("On the panel", "Last pushed", "Updates", "Lineups"):
        assert f'<span class="dx-qtile-label">{label}</span>' in panel
    assert "Refresh settings" in panel
    assert "Content updates" in panel
    assert "Device wake-up interval" not in panel
    refresh = panel[panel.index('<section class="dx-refresh"') : panel.index("</section>")]
    assert refresh.count("<form ") == 1
    # In its place, read-only: the bound display, its interval, its settings.
    assert "Display sleep interval" in refresh and "data-wake-display=" in refresh
    assert '<span class="dx-wake-name">Lounge</span>' in refresh
    assert "every 1 min" in refresh and 'href="/settings/devices/lounge#timing"' in refresh
    assert (
        panel.index("data-dashquick-preview")
        < panel.index("dx-dashquick-tiles")
        < panel.index("dx-refresh")
        < panel.index("dx-dashquick-actions")
    )
    assert 'name="refresh_minutes"' in panel and 'name="sleep_interval_s"' not in body
    assert 'action="/pages/bound"' in panel
    assert 'action="/pages/bound/duplicate"' in panel
    assert 'action="/pages/bound/archive"' in panel
    assert 'action="/pages/bound/delete"' in panel
    assert "Open in editor" in panel
    # Closed unless asked for; ?opened=<id> lands with that row open.
    assert 'id="dashq-bound" data-dashquick data-lf-tail hidden' in body
    opened = client.get("/pages?opened=bound").get_data(as_text=True)
    assert 'id="dashq-bound" data-dashquick data-lf-tail>' in opened
    assert 'id="dashq-loose" data-dashquick data-lf-tail hidden' in opened


def test_dashboards_list_marks_what_a_panel_is_showing(app: Flask, monkeypatch) -> None:
    """A dashboard on glass gets the solid dot and "On the panel"; a lineup
    member the hollow dot and its lineup's name."""
    import app.deck_routes as deck_routes

    client = app.test_client()
    _sign_in(client)
    client.post(
        "/settings/devices/add", data={"id": "lounge", "kind": "esp32_client", "name": "Lounge"}
    )
    from app.state.page_store import Page

    store = app.config["PAGE_STORE"]
    store.save(Page(id="shown", name="Shown", device_ids=["lounge"]))
    store.save(Page(id="queued", name="Queued", device_ids=["lounge"]))
    _add_lineup(app, "hall", "Hall lineup", ["queued"])
    monkeypatch.setattr(
        deck_routes,
        "_panel_states",
        lambda devices: {
            "lounge": {"page_id": "shown", "verb": "fetched", "queued_page_id": "queued"}
        },
    )
    body = client.get("/pages").get_data(as_text=True)
    shown = body[body.index('id="dash-shown"') : body.index('id="dashq-shown"')]
    assert "dx-dash-dot is-live" in shown and "Fetched" in shown
    queued = body[body.index('id="dash-queued"') : body.index('id="dashq-queued"')]
    assert "dx-dash-dot is-lineup" in queued and " Queued</span>" in queued
    assert "Fetched" not in queued
    assert "2 dashboards · 1 on a panel" in body


def test_dashboards_list_groups_rows_by_display(app: Flask, monkeypatch) -> None:
    """Rows sit under one group head per display (status dot, name, size,
    what it shows, a count, a link to the device page), "Not on a panel"
    last. A dashboard on two displays is listed under each, with one uid so
    the count and bulk select take it once; only its first row carries the
    plain ids the ?opened= link lands on."""
    import app.deck_routes as deck_routes

    client = app.test_client()
    _sign_in(client)
    for did, name in (("lounge", "Lounge"), ("study", "Study")):
        client.post("/settings/devices/add", data={"id": did, "kind": "esp32_client", "name": name})
    from app.state.page_store import Page

    store = app.config["PAGE_STORE"]
    store.save(Page(id="both", name="Both", device_ids=["lounge", "study"]))
    store.save(Page(id="solo", name="Solo", device_ids=["study"]))
    store.save(Page(id="loose", name="Loose"))
    monkeypatch.setattr(
        deck_routes, "_panel_states", lambda devices: {"study": {"page_id": "solo", "verb": "sent"}}
    )
    body = client.get("/pages").get_data(as_text=True)

    heads = [body.index(f'data-dash-group="{k}"') for k in ("lounge", "study", "-")]
    assert heads == sorted(heads)
    study = body[heads[1] : heads[2]]
    assert '<span class="dx-dashgroup-name">Study</span>' in study
    assert "dx-dashgroup-dot is-unknown" in study
    assert "sent Solo" in study and "2 dashboards" in study
    assert 'href="/settings/devices/study"' in study
    assert '<span class="dx-dashgroup-name">Not on a panel</span>' in body[heads[2] :]
    # Listed under both displays; the second copy gets a suffixed id.
    assert body.count('data-page-id="both"') == 2
    assert 'id="dash-both"' in body and 'id="dash-both--study"' in body
    assert 'aria-controls="dashq-both--study"' in body
    assert body.count('data-lf-uid="both"') == 2
    assert "+1 panel" in body
    # The count line counts each dashboard once.
    assert "3 dashboards · 1 on a panel" in body
    # Toolbar: the shared helper's hooks, fold-all, sortable heads.
    assert 'data-lf="dashboards"' in body and "data-lf-search" in body
    assert 'data-lf-filter="panels"' in body and "data-dash-groups-toggle" in body
    for key in ("name", "size", "updates", "wake", "pushed", "state"):
        assert f'data-lf-sort-key="{key}"' in body
    assert 'data-sort-name="Both"' in body
    # Only the first copy opens from ?opened=.
    opened = client.get("/pages?opened=both").get_data(as_text=True)
    assert 'id="dashq-both" data-dashquick data-lf-tail>' in opened
    assert 'id="dashq-both--study" data-dashquick data-lf-tail hidden' in opened


def _view_toggle(body: str) -> dict[str, str]:
    """aria-pressed of each By display / All button, keyed by its ?view= value."""
    found = re.findall(r'name="view" value="(\w+)"[^>]*?aria-pressed="(\w+)"', body)
    return dict(found)


def _remembered(response) -> str | None:
    """The Dashboards view cookie this response sets, if any."""
    for header in response.headers.getlist("Set-Cookie"):
        if header.startswith("tesserae_dashboards_view="):
            return header.split(";", 1)[0].split("=", 1)[1]
    return None


def _seed_view_pages(app: Flask) -> Flask:
    from app.state.page_store import Page

    client = app.test_client()
    _sign_in(client)
    for did, name in (("lounge", "Lounge"), ("study", "Study")):
        client.post("/settings/devices/add", data={"id": did, "kind": "esp32_client", "name": name})
    store = app.config["PAGE_STORE"]
    store.save(Page(id="both", name="Both", device_ids=["lounge", "study"]))
    store.save(Page(id="alpha", name="alpha", device_ids=["study"]))
    store.save(Page(id="loose", name="Loose"))
    return client


def test_dashboards_list_all_view_lists_each_dashboard_once(app: Flask) -> None:
    """?view=all: one headless list, every dashboard once and A to Z, chips for
    its displays ("Unbound" for none), the count and select-all counting
    dashboards; the toggle says which view is on."""
    client = _seed_view_pages(app)
    body = client.get("/pages?view=all").get_data(as_text=True)
    assert 'data-dash-group="all"' in body and "data-dash-group-fold aria" not in body
    assert '<div class="dx-dashgroup-head">' not in body
    assert "data-dash-groups-toggle title" not in body
    for pid in ("both", "alpha", "loose"):
        assert body.count(f'data-page-id="{pid}"') == 1
        assert body.count(f'data-lf-uid="{pid}"') == 1
    order = [body.index(f'id="dash-{pid}"') for pid in ("alpha", "both", "loose")]
    assert order == sorted(order)
    both = body[body.index('id="dash-both"') : body.index('id="dashq-both"')]
    assert both.index(">Lounge<") < both.index(">Study<") and "+1 panel" not in both
    assert ">Unbound<" in body[body.index('id="dash-loose"') : body.index('id="dashq-loose"')]
    assert "3 dashboards" in body
    assert _view_toggle(body) == {"groups": "false", "all": "true"}
    # Bulk select: one box per dashboard, so a selection can't double up.
    assert body.count("data-dash-select") == 3
    assert "data-dash-selall" in body


def test_dashboards_list_by_display_stays_the_default(app: Flask) -> None:
    client = _seed_view_pages(app)
    for url in ("/pages", "/pages?view=groups", "/pages?view=nonsense"):
        body = client.get(url).get_data(as_text=True)
        assert 'data-dash-group="lounge"' in body and 'data-dash-group="all"' not in body
        assert body.count('data-page-id="both"') == 2
        assert _view_toggle(body) == {"groups": "true", "all": "false"}


def test_dashboards_list_remembers_the_view(app: Flask) -> None:
    """An explicit ?view= wins and is remembered; a bare /pages then comes back
    the way it was left, the Archived tab included; a bad value is ignored."""
    client = _seed_view_pages(app)
    assert _remembered(client.get("/pages")) is None
    assert _remembered(client.get("/pages?view=all")) == "all"
    assert 'data-dash-group="all"' in client.get("/pages").get_data(as_text=True)
    archived = client.get("/pages?tab=archived").get_data(as_text=True)
    assert _view_toggle(archived)["all"] == "true" and 'name="tab" value="archived"' in archived
    assert _remembered(client.get("/pages?view=nonsense")) is None
    assert 'data-dash-group="all"' in client.get("/pages?view=nonsense").get_data(as_text=True)
    client.get("/pages?view=groups")
    assert 'data-dash-group="lounge"' in client.get("/pages").get_data(as_text=True)


def test_create_form_sits_behind_new_dashboard(app: Flask) -> None:
    """The create form keeps its fields; it opens from New dashboard, on its
    own while the list is empty, and with ?create=1."""
    from app.state.page_store import Page

    client = app.test_client()
    _sign_in(client)
    app.config["SETTINGS_STORE"].patch_section("app", {"ui_design": "classic"})
    empty = client.get("/pages").get_data(as_text=True)
    assert 'id="dash-create" data-create-panel>' in empty
    app.config["PAGE_STORE"].save(Page(id="loose", name="Loose"))
    body = client.get("/pages").get_data(as_text=True)
    assert 'id="dash-create" data-create-panel hidden' in body
    assert "data-create-toggle" in body and "New dashboard" in body
    assert 'name="name"' in body and "data-new-dashboard-btn" in body
    assert 'id="dash-create" data-create-panel>' in client.get("/pages?create=1").get_data(
        as_text=True
    )
    # The head button only opens the form; it never toggles it shut.
    assert "panel.hidden = false;" in body


def test_a_select_with_pictures_is_a_picture_picker(app: Flask) -> None:
    """Choices with an ``image`` draw the picture picker: the chosen one's
    picture and name on the row, a grid of the pictured choices, the rest as
    text buttons, and the native select kept in the form, hidden, holding
    the value. A request through Home Assistant's ingress prefixes the
    pictures' paths."""
    options = [
        {
            "value": "poster",
            "label": "Vintage poster",
            "image": "/plugins/w/static/styles/poster.jpg",
            "image_large": "/plugins/w/static/styles/large/poster.jpg",
        },
        {
            "value": "ink",
            "label": "Black ink",
            "image": "/plugins/w/static/styles/ink.jpg",
            "group": "Drawn",
        },
        {"value": "custom", "label": "Your own prompt"},
        {"value": "bad", "label": "No scheme", "image": "javascript:alert(1)"},
    ]
    tmpl = "{% from '_components.html' import select_field %}{{ select_field('f', 'style', 'Style', value=value, options=options) }}"
    with app.test_request_context("/", headers={"X-Ingress-Path": "/api/hassio_ingress/tok"}):
        html = app.jinja_env.from_string(tmpl).render(value="ink", options=options)
    assert "data-pic-select" in html and "data-pic-native" in html and " hidden" in html
    assert '<option value="ink" selected>Black ink</option>' in html, (
        "the form still submits the select"
    )
    assert "data-pic-current-label>Black ink<" in html
    assert (
        'src="/plugins/w/static/styles/ink.jpg"' in html
        or "/hassio_ingress/tok/plugins/w/static/styles/ink.jpg" in html
    )
    assert (
        'data-pic-value="ink" data-pic-image=' in html
        and 'aria-selected="true" data-pic-value="ink"' in html
    )
    assert '<div class="pic-group" data-pic-group>Drawn</div>' in html
    assert 'class="pic-opt pic-opt-text"' in html and ">Your own prompt</button>" in html
    assert "javascript:" not in html, "only server paths and http(s) pictures"
    # each picture can be opened large: its own large copy, else the picture itself
    assert (
        'data-pic-large="/plugins/w/static/styles/large/poster.jpg"' in html
        or "large/poster.jpg" in html
    )
    assert (
        'data-pic-large="/api/hassio_ingress/tok/plugins/w/static/styles/ink.jpg"' in html
        or 'data-pic-large="/plugins/w/static/styles/ink.jpg"' in html
    )
    assert html.count("data-pic-zoom") == 2 and 'aria-label="Enlarge Black ink"' in html
    # without pictures, the plain select as before
    with app.app_context():
        plain = app.jinja_env.from_string(tmpl).render(
            value="a", options=[{"value": "a", "label": "A"}]
        )
    assert "data-pic-select" not in plain and "hidden" not in plain


def test_choice_image_takes_the_ingress_prefix(app: Flask) -> None:
    ci = app.jinja_env.globals["choice_image"]
    with app.test_request_context(
        "/x", environ_overrides={"SCRIPT_NAME": "/api/hassio_ingress/tok"}
    ):
        assert ci("/plugins/w/static/a.jpg") == "/api/hassio_ingress/tok/plugins/w/static/a.jpg"
        assert ci("https://example.com/a.jpg") == "https://example.com/a.jpg"
        assert (
            ci("//evil.example/a.jpg") == ""
            and ci("data:image/png;base64,xx") == ""
            and ci("") == ""
        )
    with app.app_context():
        assert ci("/plugins/w/static/a.jpg") == "/plugins/w/static/a.jpg"


def test_cell_widget_picker_replaces_the_select(app: Flask, tmp_path: Path) -> None:
    """The cell's widget field is a search box over a page-wide entry list,
    with the chosen id in a hidden input that keeps the reload-on-change
    behaviour of the old select, and the card head shows the widget's name."""
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="Home", layout="1_cell")
    cell_id = _store(tmp_path).get(pid).cells[0].id
    client.post(f"/pages/{pid}/cells/{cell_id}", data={"plugin": "widget_a"})
    html = client.get(f"/pages/{pid}").get_data(as_text=True)

    assert f'<select id="cell-{cell_id}-plugin"' not in html
    assert 'name="plugin" value="widget_a" data-reload-on-change="1" data-wp-value' in html
    assert 'role="combobox"' in html
    assert 'value="Widget A"' in html
    assert '<span class="cell-card-plugin">Widget A</span>' in html
    assert "widget-picker.js" in html

    blob = html.split('id="widget-picker-data">', 1)[1].split("</script>", 1)[0]
    picker = json.loads(blob)
    assert {c["id"] for c in picker["categories"]} >= {"utility", "time"}
    assert {w["id"] for w in picker["widgets"]} == {"widget_a", "widget_b", "widget_c"}


# -- delete asks first when a lineup uses the dashboard ----------


def _deck(app: Flask, deck_id: str):
    return app.config["DECK_STORE"].get(deck_id)


def _linked_lineup(app: Flask, a: str, b: str, c: str) -> None:
    """A lineup over a, b, c: a links to b, b links to a and c, home is b,
    and a is the advance fallback."""
    from app.state.deck_model import Deck, DeckLink, DeckPage

    app.config["DECK_STORE"].upsert(
        Deck(
            id="hall",
            name="Hall",
            pages=[
                DeckPage(page_id=a, links=[DeckLink(target_page_id=b, button="right")]),
                DeckPage(
                    page_id=b,
                    links=[
                        DeckLink(target_page_id=a, button="left"),
                        DeckLink(target_page_id=c, button="right"),
                    ],
                ),
                DeckPage(page_id=c),
            ],
            home_page_id=b,
            entry_page_id=b,
            advance_fallback_page_id=b,
        )
    )


def test_delete_warns_without_consent_and_deletes_nothing(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    pid = _new(client, name="In rotation")
    _add_lineup(app, "rot", "Rotation", [pid])
    resp = client.post(f"/pages/{pid}/delete")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert _store(tmp_path).get(pid) is not None and _deck(app, "rot") is not None
    # The no-JavaScript second step names the lineup and posts the consent.
    assert "In rotation" in html and "Rotation" in html
    assert 'name="remove_from_lineups" value="1"' in html
    assert f'name="page_ids" value="{pid}"' in html


def test_confirm_page_form_deletes_and_removes_from_the_lineup(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    keep = _new(client, name="Keep")
    pid = _new(client, name="Doomed")
    _add_lineup(app, "rot", "Rotation", [keep, pid])
    resp = client.post(
        "/pages/bulk/delete",
        data={"page_ids": [pid], "remove_from_lineups": "1"},
        follow_redirects=True,
    )
    assert _store(tmp_path).get(pid) is None
    assert _deck(app, "rot").page_ids == [keep]
    assert "Removed from the lineup &#39;Rotation&#39;" in resp.get_data(as_text=True)


def test_single_delete_with_consent_cleans_links_home_and_fallback(
    app: Flask, tmp_path: Path
) -> None:
    client = app.test_client()
    _sign_in(client)
    a, b, c = (_new(client, name=n) for n in ("A", "B", "C"))
    _linked_lineup(app, a, b, c)
    client.post(f"/pages/{b}/delete", data={"remove_from_lineups": "1"})
    assert _store(tmp_path).get(b) is None
    deck = _deck(app, "hall")
    assert deck.page_ids == [a, c]
    assert all(link.target_page_id != b for p in deck.pages for link in p.links)
    # Home, entry and fallback pointed at b; they fall back to the first page.
    assert deck.home_page_id is None and deck.entry_page_id is None
    assert deck.advance_fallback_page_id is None
    assert deck.resolved_home_page_id == a


def test_delete_that_empties_a_lineup_deletes_the_lineup_and_says_so(
    app: Flask, tmp_path: Path
) -> None:
    client = app.test_client()
    _sign_in(client)
    only = _new(client, name="Only")
    _add_lineup(app, "solo", "Solo", [only])
    resp = client.post(
        f"/pages/{only}/delete", data={"remove_from_lineups": "1"}, follow_redirects=True
    )
    assert _store(tmp_path).get(only) is None
    assert _deck(app, "solo") is None
    assert "Solo" in resp.get_data(as_text=True) and "deleted too" in resp.get_data(as_text=True)


def test_delete_forgets_a_display_parked_on_the_page(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    a, b = _new(client, name="A"), _new(client, name="B")
    _add_lineup(app, "rot", "Rotation", [a, b])
    nav = app.config["DECK_NAV_STORE"]
    nav.set("kobo", "rot", b)
    nav.set("other", "rot", a)
    client.post(f"/pages/{b}/delete", data={"remove_from_lineups": "1"})
    assert nav.get("kobo") is None and nav.current_page("other", "rot") == a


def test_bulk_delete_with_a_lineup_member_warns_for_the_whole_selection(
    app: Flask, tmp_path: Path
) -> None:
    client = app.test_client()
    _sign_in(client)
    free = _new(client, name="Free A")
    used = _new(client, name="Used B")
    _add_lineup(app, "hall", "Hall lineup", [used])
    resp = client.post("/pages/bulk/delete", data={"page_ids": [free, used]})
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    store = _store(tmp_path)
    assert store.get(free) is not None and store.get(used) is not None
    assert "Hall lineup" in html and "is in no lineup" in html


def test_bulk_delete_with_consent_deletes_free_and_used_pages(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    free = _new(client, name="Free A")
    used = _new(client, name="Used B")
    other = _new(client, name="Other")
    _add_lineup(app, "hall", "Hall lineup", [used, other])
    resp = client.post(
        "/pages/bulk/delete",
        data={"page_ids": [free, used], "remove_from_lineups": "1"},
        follow_redirects=True,
    )
    store = _store(tmp_path)
    assert store.get(free) is None and store.get(used) is None and store.get(other) is not None
    assert _deck(app, "hall").page_ids == [other]
    assert "Deleted 2 dashboards." in resp.get_data(as_text=True)


def test_bulk_delete_of_free_pages_needs_no_consent(app: Flask, tmp_path: Path) -> None:
    client = app.test_client()
    _sign_in(client)
    a, b = _new(client, name="Free A"), _new(client, name="Free B")
    client.post("/pages/bulk/delete", data={"page_ids": [a, b]})
    assert _store(tmp_path).get(a) is None and _store(tmp_path).get(b) is None


def test_delete_cleans_dangling_references_when_the_page_is_already_gone(
    app: Flask, tmp_path: Path
) -> None:
    client = app.test_client()
    _sign_in(client)
    keep = _new(client, name="Keep")
    gone = _new(client, name="Gone")
    _add_lineup(app, "rot", "Rotation", [keep, gone])
    _store(tmp_path).delete(gone)  # dangling in the lineup now
    resp = client.post(f"/pages/{gone}/delete", data={"remove_from_lineups": "1"})
    assert resp.status_code == 302
    assert _deck(app, "rot").page_ids == [keep]
    # Twice is harmless.
    assert (
        client.post(f"/pages/{gone}/delete", data={"remove_from_lineups": "1"}).status_code == 302
    )


def test_delete_button_asks_for_confirmation_naming_the_lineups(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    used = _new(client, name="Used B")
    free = _new(client, name="Free A")
    _add_lineup(app, "hall", "Hall lineup", [used])
    html = client.get("/pages").get_data(as_text=True)
    assert "Used B is in the lineup Hall lineup. Delete it and remove it from it?" in html
    assert 'data-lineups="Hall lineup"' in html and 'data-page-name="Used B"' in html
    assert f"/pages/{free}/delete" in html and "Delete this dashboard?" in html


def test_canvas_delete_needs_consent_then_removes_from_lineups(app: Flask) -> None:
    from app.state.page_store import Page

    client = app.test_client()
    _sign_in(client)
    app.config["PAGE_STORE"].save(Page(id="used", name="Used", layout_kind="canvas"))
    app.config["PAGE_STORE"].save(Page(id="keep", name="Keep", layout_kind="canvas"))
    _add_lineup(app, "rot", "Rotation", ["used", "keep"])
    resp = client.post("/pages/canvas/c/used/delete")
    body = resp.get_json()
    assert resp.status_code == 409 and body["deleted"] is False
    assert body["error"] == "page_in_lineups" and body["lineups"] == ["Rotation"]
    assert body["would_delete_lineups"] == []
    assert app.config["PAGE_STORE"].get("used") is not None
    ok = client.post("/pages/canvas/c/used/delete?remove_from_lineups=true").get_json()
    assert ok["deleted"] is True and ok["removed_from_lineups"] == ["Rotation"]
    assert app.config["PAGE_STORE"].get("used") is None
    assert _deck(app, "rot").page_ids == ["keep"]


def test_delete_button_warns_about_a_lineup_it_would_delete(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    only = _new(client, name="Only one")
    shared = _new(client, name="Shared")
    other = _new(client, name="Other")
    _add_lineup(app, "solo", "Solo", [only])
    _add_lineup(app, "pair", "Pair", [shared, other])
    html = client.get("/pages").get_data(as_text=True)
    assert (
        "Only one is in the lineup Solo. Delete it and remove it from it? "
        "Lineup Solo has no other dashboard and will be deleted too."
    ) in html
    # Pair keeps Other, so deleting Shared deletes no lineup.
    shared_msg = html.split("Shared is in the lineup Pair.", 1)[1].split('"', 1)[0]
    assert "will be deleted too" not in shared_msg
    # The bulk confirm reads each lineup's members to see what a selection empties.
    blob = html.split('id="dx-lineup-members">', 1)[1].split("</script>", 1)[0]
    assert {"name": "Pair", "pages": [shared, other]} in json.loads(blob)


def test_confirm_page_names_lineups_a_single_delete_would_take_down(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    only = _new(client, name="Only one")
    _add_lineup(app, "solo", "Solo", [only])
    html = client.post(f"/pages/{only}/delete").get_data(as_text=True)
    assert "Lineup &#39;Solo&#39; has no other dashboard and will be deleted too." in html


def test_confirm_page_bulk_counts_a_lineup_emptied_by_the_whole_selection(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    a, b, c = (_new(client, name=n) for n in ("A", "B", "C"))
    _add_lineup(app, "both", "Both", [a, b])
    _add_lineup(app, "keeps", "Keeps", [b, c])
    html = client.post("/pages/bulk/delete", data={"page_ids": [a, b]}).get_data(as_text=True)
    # Both loses A and B (empty); Keeps still has C.
    assert "Lineup &#39;Both&#39; has no other dashboard and will be deleted too." in html
    assert "Keeps&#39; has" not in html


def test_confirm_page_has_no_emptied_line_when_every_lineup_keeps_a_dashboard(
    app: Flask,
) -> None:
    client = app.test_client()
    _sign_in(client)
    a, b = _new(client, name="A"), _new(client, name="B")
    _add_lineup(app, "pair", "Pair", [a, b])
    html = client.post(f"/pages/{a}/delete").get_data(as_text=True)
    assert "will be deleted too" not in html and "data-delete-emptied" not in html


def test_select_alias_selects_its_successor(app: Flask) -> None:
    """A choice may list ``aliases``, the values an earlier manifest used for
    it. A saved alias selects the choice (no "Unavailable" duplicate), so a
    widget can rename a value without stranding every cell that holds the
    old one; the select then submits the current value on the next save."""
    html = _render_select(
        app,
        value="packed",
        options=[
            {"value": "cluster", "label": "Cluster", "aliases": ["packed", "scatter"]},
            {"value": "grid", "label": "Grid", "aliases": ["band"]},
        ],
    )
    assert "data-unmatched-option" not in html
    assert '<option value="cluster" selected>Cluster</option>' in html
    # an exact match outranks another choice's alias, whichever comes first
    for options in (
        [
            {"value": "cluster", "label": "Cluster", "aliases": ["grid"]},
            {"value": "grid", "label": "Grid"},
        ],
        [
            {"value": "grid", "label": "Grid"},
            {"value": "cluster", "label": "Cluster", "aliases": ["grid"]},
        ],
    ):
        html = _render_select(app, value="grid", options=options)
        assert '<option value="grid" selected>Grid</option>' in html
        assert '<option value="cluster" selected' not in html


def test_select_cell_option_coercion_writes_an_alias_as_its_choice() -> None:
    from app.page_routes import _coerce_cell_option

    field = {
        "name": "layout",
        "type": "select",
        "default": "cluster",
        "choices": [
            {"value": "cluster", "label": "Cluster", "aliases": ["packed"]},
            {"value": "grid", "label": "Grid"},
        ],
    }
    assert _coerce_cell_option(field, "packed", {"opt_layout": "packed"}) == "cluster"
    assert _coerce_cell_option(field, "grid", {"opt_layout": "grid"}) == "grid"
    assert _coerce_cell_option(field, "gone", {"opt_layout": "gone"}) == "gone"


def test_preview_invalidates_panel_render_when_widget_data_changes(app, monkeypatch):
    from app import page_routes
    from app.state.page_store import Page, Panel

    client = app.test_client()
    _sign_in(client)
    store = app.config["PAGE_STORE"]
    store.save(Page(id="live-data", name="Live data", panel=Panel(w=32, h=24)))
    frame = {"value": "first"}
    monkeypatch.setattr(page_routes, "_hydrate_page", lambda *a, **kw: dict(frame))
    captured = []
    monkeypatch.setattr(
        "app.preview_cache.submit", lambda **job: captured.append(job["cache_path"])
    )
    for value in ("first", "second", "second"):
        frame["value"] = value
        response = client.post(
            "/pages/live-data/preview",
            data={"panels[]": "32x24"},
            headers={"X-Requested-With": "fetch"},
        )
        assert response.status_code == 200
        assert client.get("/compose/live-data/panel.png?w=32&h=24").status_code == 202
    assert captured[0] != captured[1]
    assert captured[1] == captured[2]
    assert store.get("live-data").name == "Live data"
