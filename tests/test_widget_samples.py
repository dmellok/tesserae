"""Gallery data and saved cell contracts. No browser or live services."""

from __future__ import annotations

import base64
import json
from urllib.parse import unquote
from xml.etree import ElementTree

import pytest

from app.composer import _parallel_fetch_plugin_data, _resolved_options
from app.main import REPO_ROOT
from app.state.page_store import Page, PageStore
from app.widget_samples import get_sample, webpage_sample_options


@pytest.mark.parametrize("legacy", [True, False])
def test_media_saved_cell_keeps_art_and_progress(app, monkeypatch, legacy):
    page = Page.model_validate(
        {
            "id": "demo",
            "name": "Demo",
            "cells": [
                {
                    "id": "player",
                    "plugin": "ha_media",
                    "x": 0,
                    "y": 0,
                    "w": 640,
                    "h": 400,
                    "options": {"entity_id": "media_player.demo", "show_waveform": legacy},
                }
            ],
        }
    )
    registry = app.config["PLUGIN_REGISTRY"]
    media = registry.get("ha_media")
    assert "show_waveform" not in media.cell_option_defaults()
    core = registry.get("ha_core").server_module
    state = {
        "state": "playing",
        "attributes": {
            "friendly_name": "Studio",
            "entity_picture": "https://example.test/cover.jpg",
            "media_position": 60,
            "media_duration": 240,
        },
    }
    monkeypatch.setattr(core, "get_state", lambda entity_id: state)
    with app.app_context():
        options = _resolved_options("ha_media", page.cells[0].options)
        assert options["show_progress"] and options["show_art_bleed"]
        data = media.server_module.fetch(options, {}, ctx={})
        assert data["position_pct"] == 25
        assert data["art_url"] == state["attributes"]["entity_picture"]
        options.pop("show_waveform", None)
        assert media.server_module.fetch(options, {}, ctx={}) == data


def test_energy_readout_distinguishes_missing_from_zero(app, monkeypatch):
    registry = app.config["PLUGIN_REGISTRY"]
    energy = registry.get("ha_energy")
    assert energy.cell_option_defaults()["solar_first"] is False
    core = registry.get("ha_core").server_module
    states = [
        {"entity_id": "sensor.sun", "state": "0"},
        {"entity_id": "sensor.storage", "state": "unavailable"},
        {"entity_id": "sensor.grid", "state": "-800"},
    ]
    monkeypatch.setattr(core, "get_states", lambda: states)
    monkeypatch.setattr(core, "history", lambda *args, **kwargs: [])
    options = {
        "solar_entity": "sensor.sun",
        "battery_entity": "sensor.storage",
        "grid_entity": "sensor.grid",
    }
    with app.app_context():
        default = energy.server_module.fetch(options, {}, ctx={})
        readout = energy.server_module.fetch({**options, "solar_first": True}, {}, ctx={})
    assert "missing_power" not in default
    assert readout["missing_power"] == ["house", "battery"]
    assert readout["solar_w"] == default["solar_w"] == 0
    assert readout["grid_w"] == default["grid_w"] == -800


def test_history_sample_selects_the_chart():
    data = get_sample("ha_history")
    (item,) = data["items"]
    values = item["values"]
    assert len(values) == len(item["times"]) == 2 * data["hours"]
    assert float(item["current"]) == values[-1]
    assert float(item["min"]) == min(values) == values[item["min_idx"]]
    assert float(item["max"]) == max(values) == values[item["max_idx"]]


def test_gallery_images_short_circuit_live_fetch():
    # Only the sample branch can answer without a registry or a live service.
    cells = [{"plugin_id": key} for key in ("picture_apod", "ha_camera", "ha_media")]
    data = _parallel_fetch_plugin_data(cells, 1200, 800, preview=True, sample=True)
    assert data[0]["copyright"] == "Sample illustration"
    svg = data[0]["url"].removeprefix("data:image/svg+xml,")
    assert ElementTree.fromstring(unquote(svg)).tag == "{http://www.w3.org/2000/svg}svg"
    tour = REPO_ROOT / "docs/screenshots/tour"
    for url, name in [
        (data[1]["items"][0]["image_url"], "coast.jpg"),
        (data[2]["art_url"], "cranes.jpg"),
    ]:
        assert (
            base64.b64decode(url.removeprefix("data:image/jpeg;base64,"), validate=True)
            == (tour / name).read_bytes()
        )
    assert data[2]["position_pct"] == round(
        100 * data[2]["media_position"] / data[2]["media_duration"], 1
    )


def test_webpage_sample_is_a_local_snippet():
    options = webpage_sample_options()
    assert options["source"] == "html"
    assert "Sample timetable" in options["html"]
    assert "<script" not in options["html"] and "http" not in options["html"]


@pytest.mark.parametrize(
    ("plugin", "field"),
    [
        ("picture_apod", "url"),
        ("news_reddit", "posts"),
        ("news_rss", "items"),
        ("news_hacker_news", "stories"),
    ],
)
def test_gallery_fixtures_never_mask_a_live_feed_failure(plugin, field):
    assert get_sample(plugin) is None
    assert get_sample(plugin, gallery=True)[field]


def test_gallery_news_has_distinct_feeds():
    hacker = get_sample("news_hacker_news", gallery=True)["stories"]
    rss = get_sample("news_rss", gallery=True)["items"]
    reddit = get_sample("news_reddit", gallery=True)["posts"]
    assert len({item["title"] for item in hacker + rss + reddit}) == 18
    assert all(item["published"] for item in rss)
    assert len({post["author"] for post in reddit}) == len(reddit)
    assert all(not post["author"].startswith("sample_") for post in reddit)


def test_bento_gallery_samples_are_complete():
    from datetime import date, timedelta

    cells = [
        {"plugin_id": key} for key in ("ha_entities", "weather_now", "calendar_month", "ha_energy")
    ]
    data = _parallel_fetch_plugin_data(cells, 380, 240, preview=True, sample=True)
    assert len(data[0]["items"]) == 5
    assert data[1]["sun"]["riseMin"] < data[1]["sun"]["nowMin"] < data[1]["sun"]["setMin"]
    assert len(data[1]["metrics"]) == 4
    assert get_sample("calendar_month") is None
    days = data[2]["days"]
    first = date.fromisoformat(days[0]["date"])
    assert first.weekday() == 0 and data[2]["week_start"] == "monday"
    assert len(days) == 42
    assert all(day["date"] == (first + timedelta(days=i)).isoformat() for i, day in enumerate(days))
    (today,) = [day for day in days if day["is_today"]]
    assert len({event["colour"] for event in today["events"]}) > 1
    energy = data[3]
    assert energy["solar_w"] + energy["grid_w"] == energy["house_w"] + energy["battery_w"]
    assert len(energy["sparkline"]) == 48


def test_bento_is_a_style_override_not_a_widget_option():
    from app.composer import _MATRIX_STYLES

    assert [s["id"] for s in _MATRIX_STYLES].count("bento") == 1
    cell = {"id": "month", "plugin": "calendar_month", "x": 0, "y": 0, "w": 380, "h": 240}
    page = Page.model_validate({"name": "Demo", "id": "demo", "cells": [cell]})
    assert page.style == "bento" and page.cells[0].style is None
    for style, override in (("bento", "standard"), ("standard", "bento")):
        saved = {**page.model_dump(), "style": style, "cells": [{**cell, "style": override}]}
        restored = Page.model_validate(saved)
        assert restored.style == style
        assert restored.cells[0].style == override
        assert restored.cells[0].options == page.cells[0].options


def test_upgrade_pins_missing_styles_on_next_normal_save(tmp_path):
    path = tmp_path / "pages.json"
    original = {
        "old": {
            "id": "old",
            "name": "Grid",
            "cells": [
                {"id": "a", "x": 0, "y": 0, "w": 180, "h": 180},
                {"id": "b", "x": 180, "y": 0, "w": 180, "h": 180, "style": "mono"},
            ],
        },
        "canvas": {"id": "canvas", "name": "Canvas", "layout_kind": "canvas", "canvas": {}},
        "styled": {
            "id": "styled",
            "name": "Styled",
            "style": "editorial",
            "layout_kind": "canvas",
            "canvas": {"style": "display"},
        },
    }
    path.write_text(json.dumps(original))
    store = PageStore(path)
    assert json.loads(path.read_text()) == original
    old = store.get("old")
    assert old.style == "standard" and [c.style for c in old.cells] == [None, "mono"]
    assert store.get("canvas").canvas.style == "standard"
    store.save(Page(id="new", name="New"))
    persisted = json.loads(path.read_text())
    assert persisted["old"]["style"] == persisted["canvas"]["canvas"]["style"] == "standard"
    reopened = PageStore(path)
    assert reopened.get("new").style == "bento"
    assert reopened.get("styled").style == "editorial"
    assert reopened.get("styled").canvas.style == "display"


def test_featured_entity_tracks_selection_without_reordering_standard(app, monkeypatch):
    registry = app.config["PLUGIN_REGISTRY"]
    monkeypatch.setattr(registry.get("ha_core").server_module, "get_states", lambda: [])
    entities = registry.get("ha_entities").server_module
    with app.app_context():
        opts = {"entities": ["light.test", "sensor.air"], "hero_entity": "sensor.air"}
        data = entities.fetch(opts, {}, ctx={})
        assert data["hero_index"] == 1
        assert [item["name"] for item in data["items"]] == opts["entities"]
        opts["entities"].reverse()
        assert entities.fetch(opts, {}, ctx={})["hero_index"] == 0
        opts["hero_entity"] = "removed"
        assert entities.fetch(opts, {}, ctx={})["hero_index"] == 0


def test_bento_gallery_never_needs_live_data():
    plugins = [
        "ha_entities",
        "weather_now",
        "calendar_month",
        "ha_energy",
        "ha_battery",
        "ha_lights",
        "ha_locks",
        "ha_sensor",
        "ha_zones",
        "ha_history",
        "news_hacker_news",
        "news_reddit",
        "news_rss",
        "news_wikipedia_otd",
        "todo",
        "ha_todo",
        "ha_climate",
        "ha_automation_history",
        "device_battery",
        "countdown_date",
        "calendar_day",
        "calendar_week",
        "clock_word",
        "clock_analog",
        "clock_sunrise_sunset",
        "ha_media",
        "ha_camera",
        "weather_forecast",
        "weather_hourly",
        "gtfs",
        "tesserae_status",
    ]
    cells = [{"plugin_id": plugin} for plugin in plugins]
    data = _parallel_fetch_plugin_data(cells, 1200, 800, preview=True, sample=True)
    for i, plugin in enumerate(plugins):
        assert data[i] is not None and not data[i].get("error"), plugin
        if plugin not in ("clock_word", "clock_analog", "countdown_date"):
            assert data[i], plugin
    assert len(data[plugins.index("calendar_week")]["days"]) == 7
    assert len(data[plugins.index("weather_hourly")]["temps"]) == 12
    assert len(data[plugins.index("weather_forecast")]["days"]) == 5
