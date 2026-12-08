"""A graph of several series, made in the control panel editor in a live
Chromium: added from the palette, each series picked from Home Assistant,
ordered and taken away, and a time range set with one tap. What is saved is
the graph's series and a history source for each, with no JSON written."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from flask import Flask

from app import native_routes
from tests.test_native_routes import _register
from tests.test_native_routes import app as app
from tests.test_native_share_browser import _EXE, _HAS_CHROMIUM

pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")

# Where to put pictures of the editor, when asked for (a path ending .png).
_SHOT = os.environ.get("TESSERAE_GRAPH_SHOT") or ""

SCENE: dict[str, Any] = {
    "scene": 0,
    "pages": [{"id": "home", "root": {"type": "grid", "cols": 2, "rows": 2, "children": []}}],
    "data": {},
    "sources": {},
    "actions": {},
}


class _Ha:
    """A Home Assistant with things that have a history."""

    @staticmethod
    def get_states() -> list[dict[str, Any]]:
        return [
            {
                "entity_id": "sensor.lounge_temp",
                "state": "21.4",
                "attributes": {"friendly_name": "Lounge", "unit_of_measurement": "°C"},
            },
            {
                "entity_id": "sensor.attic_temp",
                "state": "14.0",
                "attributes": {"friendly_name": "Attic", "unit_of_measurement": "°C"},
            },
            {
                "entity_id": "binary_sensor.back_door",
                "state": "off",
                "attributes": {"friendly_name": "Back door"},
            },
        ]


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


def _saved(page: Any, client: Any) -> dict[str, Any]:
    page.locator("[data-ne-save]").click()
    page.wait_for_timeout(600)
    got: dict[str, Any] = json.loads(client.get("/devices/native/sticky/scene.json").data)
    return got


def _graph(scene: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = next(
        n for n in scene["pages"][0]["root"]["children"] if n["type"] == "graph"
    )
    return found


def test_a_graph_of_two_series_is_made_without_json(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=_EXE)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.goto(base + "/login")
        page.fill('input[type="password"]', "abcdefgh")
        page.keyboard.press("Enter")
        page.wait_for_load_state("networkidle")
        page.goto(f"{base}/devices/native/sticky")
        page.wait_for_function("document.querySelector('[data-ne-overlay]')?.clientWidth > 0")
        page.wait_for_timeout(500)

        # A graph from the palette starts with one series, drawn as an area.
        page.locator("[data-ne-add-open]").first.click()
        page.locator("[data-ne-palette] button", has_text="Graph").click()
        inspector = page.locator("[data-ne-inspector]")
        series = inspector.locator("[data-ne-series]")
        expect(series).to_have_count(1)
        expect(series.nth(0).locator(".ne-seg [aria-pressed=true]")).to_have_text(["Area", "Left"])
        expect(inspector.locator(".ne-seg-range [aria-pressed=true]")).to_have_text("24 h")
        # Stacked is only offered for two lots of bars.
        expect(inspector.get_by_text("Stacked bars")).to_have_count(0)

        # The first series is picked from Home Assistant, a second added.
        series.nth(0).locator(".ne-entity").click()
        page.locator(".ne-ha-row[title='sensor.lounge_temp']").click()
        expect(series.nth(0).locator(".ne-entity")).to_contain_text("sensor.lounge_temp")
        if _SHOT:
            page.screenshot(path=_SHOT.replace(".png", "-first.png"))
        inspector.locator("[data-ne-series-add]").click()
        page.locator(".ne-ha-row[title='binary_sensor.back_door']").click()
        expect(series).to_have_count(2)
        # A door is on or off: it is drawn as steps, and on the right-hand scale.
        expect(series.nth(1).locator(".ne-seg [aria-pressed=true]").first).to_have_text("Step")
        series.nth(1).locator(".ne-seg button", has_text="Right").click()
        series.nth(0).locator("button.ne-swatch[title='Teal']").click()
        inspector.get_by_label("Average line").first.check()
        inspector.get_by_label("Legend").check()

        # A week, in one tap, for every series.
        inspector.locator(".ne-seg-range button", has_text="7 days").click()
        expect(inspector.locator(".ne-seg-range [aria-pressed=true]")).to_have_text("7 days")
        if _SHOT:
            page.screenshot(path=_SHOT)
            inspector.screenshot(path=_SHOT.replace(".png", "-inspector.png"))

        saved = _saved(page, client)
        graph = _graph(saved)
        assert "history" not in graph
        assert graph["axes"] is True and graph["legend"] is True
        first, second = graph["series"]
        assert first["label"] == "Lounge" and first["kind"] == "area"
        assert first["unit"] == "°C" and first["color"] == "#12A594" and first["average"]
        assert second["label"] == "Back door" and second["kind"] == "step"
        assert second["axis"] == "right"
        for one, entity in ((first, "sensor.lounge_temp"), (second, "binary_sensor.back_door")):
            assert saved["sources"][one["history"]] == {
                "history": entity,
                "hours": 168,
                "points": 168,
                "detail": True,
            }

        # Ordered: the door first. Picked again: the same key follows the attic.
        series.nth(1).locator("[title='Move up']").click()
        series.nth(1).locator(".ne-entity").click()
        page.locator(".ne-ha-row[title='sensor.attic_temp']").click()
        expect(series.nth(1).locator(".ne-entity")).to_contain_text("sensor.attic_temp")
        # Taken away: the door's source goes with it, nothing else names it.
        series.nth(0).locator("[title='Remove this series']").click()
        expect(series).to_have_count(1)
        saved = _saved(page, client)
        (only,) = _graph(saved)["series"]
        assert only["history"] == first["history"] and only["label"] == "Attic"
        assert saved["sources"] == {
            first["history"]: {
                "history": "sensor.attic_temp",
                "hours": 168,
                "points": 168,
                "detail": True,
            }
        }
        if _SHOT:
            inspector.screenshot(path=_SHOT.replace(".png", "-one.png"))
        browser.close()
