"""Starter dashboards: the bundled files and the pages that offer them (#541)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from markupsafe import escape

from app import bundle, starters
from app.state.page_store import Page

SLUGS = ["weather-now", "weather-today", "week", "agenda-today", "todo", "apod"]
# Widgets a starter may use that come from the catalog, not with the server.
CATALOG = {"calendar_schedule", "caldav_todo"}


def _sign_in(client: Any) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


def _stores(app: Flask) -> dict[str, Any]:
    return {
        "page_store": app.config["PAGE_STORE"],
        "deck_store": app.config["DECK_STORE"],
        "registry": app.config["PLUGIN_REGISTRY"],
    }


def _token(body: str) -> str:
    return body.split('name="token" value="')[1].split('"')[0]


def test_every_bundled_starter_is_offered_in_order() -> None:
    found = starters.list_starters()
    assert [s.slug for s in found] == SLUGS
    assert len({s.title for s in found}) == len(found)
    for s in found:
        assert s.description and s.author == "Bernhard Bablok"
        assert s.author_url == "https://github.com/bablokb"


@pytest.mark.parametrize("slug", SLUGS)
def test_a_starter_is_a_clean_export_that_imports(app: Flask, slug: str) -> None:
    starter = starters.get_starter(slug)
    assert starter is not None
    doc = bundle.read_bundle(starter.raw)
    assert doc["tesserae_bundle"] == 1 and not doc["lineups"] and "devices" not in doc
    registry = app.config["PLUGIN_REGISTRY"]
    for entry in doc["dashboards"]:
        page = entry["page"]
        # Nothing of the install it was made on: no display, no pictures, no
        # addresses, and no place or calendar picked.
        assert "device_ids" not in page and "assets" not in entry
        assert "http" not in json.dumps(page)
        for cell in page["cells"]:
            assert cell["options"].get("location", {}) == {}
            assert cell["options"].get("feeds_filter", "") == ""
    # A widget the server does not ship is named, with its catalog name.
    missing = {p for p in starter.requires if registry.get(p) is None}
    assert missing <= CATALOG and missing <= set(starter.catalog_widgets)
    assert sorted(doc["requires"]) == list(starter.requires)

    report = bundle.apply_bundle(
        doc,
        replace_pages=set(),
        replace_lineups=set(),
        data_root=Path(app.config["DATA_ROOT"]),
        **_stores(app),
    )
    (page_id,) = report.page_ids.values()
    saved = app.config["PAGE_STORE"].get(page_id)
    assert saved is not None and saved.device_ids == [] and len(saved.cells) >= 1
    assert saved.style == "bento"
    assert report.missing == sorted(missing)


def test_starter_ids_do_not_collide() -> None:
    ids = [
        entry["page"]["id"]
        for s in starters.list_starters()
        for entry in bundle.read_bundle(s.raw)["dashboards"]
    ]
    assert len(ids) == len(set(ids))


def test_a_broken_or_plain_file_is_not_offered(tmp_path: Path) -> None:
    good = starters.get_starter("apod")
    assert good is not None
    (tmp_path / "apod.json").write_bytes(good.raw)
    (tmp_path / "broken.json").write_text("nope", encoding="utf-8")
    plain = json.loads(good.raw)
    del plain["starter"]
    (tmp_path / "plain.json").write_text(json.dumps(plain), encoding="utf-8")
    (tmp_path / "Bad Name.json").write_bytes(good.raw)
    assert [s.slug for s in starters.list_starters(tmp_path)] == ["apod"]
    assert starters.get_starter("../apod", tmp_path) is None
    assert starters.get_starter("missing", tmp_path) is None


def test_starters_are_offered_and_import_like_a_file(app: Flask) -> None:
    store = app.config["PAGE_STORE"]
    client = app.test_client()
    _sign_in(client)

    # Reachable from the Dashboards page, including while it is empty.
    listing = client.get("/pages").get_data(as_text=True)
    assert listing.count("/bundles/starters") >= 2 and "No dashboards yet" in listing

    page = client.get("/bundles/starters")
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    for starter in starters.list_starters():
        assert f'data-starter="{starter.slug}"' in body
        assert starter.title in body and str(escape(starter.description)) in body
    assert "Bernhard Bablok" in body
    # The two that need a catalog widget say so, with a way to get it.
    assert body.count("data-starter-missing") == 2
    assert "Calendar, Schedule" in body and "CalDAV Todo" in body and "/plugins/browse?q=" in body
    # Looking at the list imports nothing.
    assert store.list() == []

    preview = client.post("/bundles/starters/weather-now")
    body = preview.get_data(as_text=True)
    assert preview.status_code == 200
    assert "Weather Now" in body and "New" in body and "pick a location" in body
    assert store.list() == []

    done = client.post("/bundles/import/apply", data={"token": _token(body)})
    assert done.status_code == 302
    (made,) = store.list()
    assert made.name == "Weather Now" and made.device_ids == [] and not made.archived
    assert [c.plugin for c in made.cells] == ["tesserae_status", "weather_now"]
    assert made.status_bar_enabled and made.status_bar_cell_id == made.cells[0].id

    # A second time it is the same dashboard: Replace by default, keeping the
    # display it was put on, or a copy beside it when Replace is not chosen.
    store.save(Page.model_validate({**made.model_dump(), "device_ids": ["panel_one"]}))
    body = client.post("/bundles/starters/weather-now").get_data(as_text=True)
    assert "Replace “Weather Now”" in body
    client.post("/bundles/import/apply", data={"token": _token(body), "replace_page": made.id})
    (kept,) = store.list()
    assert kept.id == made.id and kept.device_ids == ["panel_one"]
    body = client.post("/bundles/starters/weather-now").get_data(as_text=True)
    client.post("/bundles/import/apply", data={"token": _token(body)})
    assert sorted(p.name for p in store.list()) == ["Weather Now", "Weather Now (imported)"]

    # A starter that needs a catalog widget still imports, and says so.
    body = client.post("/bundles/starters/agenda-today").get_data(as_text=True)
    assert "Needs widgets not installed here: calendar_schedule" in body

    assert client.post("/bundles/starters/nope").status_code == 302
    assert client.post("/bundles/starters/..%2Fbundle").status_code in (302, 404)
    assert len(store.list()) == 2


def test_bundle_navigation_returns_to_the_origin(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    for source, target in (
        ("manage", "/pages"),
        ("archive", "/pages?tab=archived"),
        ("devices", "/settings/devices"),
    ):
        html = client.get("/bundles/import", query_string={"return_to": source}).text
        assert f'href="{target}">Cancel' in html
        assert f'action="/bundles/import?return_to={source}"' in html
        html = client.get("/bundles/starters", query_string={"return_to": source}).text
        assert f'href="{target}"' in html
    html = client.get("/bundles/import?return_to=https://foreign.example").text
    assert 'href="/pages/library/">Cancel' in html
    assert 'action="/bundles/import"' in html
