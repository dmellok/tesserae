"""The Dashboards page's read-only "Display sleep interval" (#629): each
display a dashboard is bound to, how often it wakes, where that is set, and
what the page is told so it can warn when the dashboard is sent or redrawn
there more often than the display wakes (static/dashboard_wake.js, whose
words are run in node by tests/dashboard_wake_check.mjs)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import dashboard_wake
from app.main import REPO_ROOT, create_app
from app.state.deck_model import Deck, DeckPage
from app.state.page_store import Page


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=True,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    store = a.config["SETTINGS_STORE"]
    store.patch_section("app", {"onboarded": True})
    store.patch_section("auth", {"disabled": True})
    return a


def _register(app: Flask, device_id: str, kind: str = "esp32_client", **stored: Any) -> None:
    code = app.config["PAIRING_STORE"].issue(note="t").code
    resp = app.test_client().post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": device_id, "kind": kind}),
    )
    assert resp.status_code == 201
    if stored:
        app.config["SETTINGS_STORE"].patch_section("devices", {device_id: stored})


def _rows(app: Flask, page_id: str) -> list[dict[str, Any]]:
    with app.test_request_context():
        pages = app.config["PAGE_STORE"].list()
        return dashboard_wake.bound_displays(pages, app.config["DEVICE_REGISTRY"])[page_id]


def test_each_bound_display_says_how_often_it_wakes_and_where_to_change_it(app: Flask) -> None:
    _register(app, "door", sleep_interval_s=3600, always_on=False)
    _register(app, "hall", sleep_interval_s=300, always_on=False)
    _register(app, "desk", always_on=True, awake_poll_s=10)
    app.config["PAGE_STORE"].save(
        Page(id="a", name="A", device_ids=["door", "hall", "desk", "gone"])
    )
    rows = {r["id"]: r for r in _rows(app, "a")}
    assert list(rows) == ["door", "hall", "desk"]  # a display that no longer exists is skipped
    assert (rows["door"]["wake_minutes"], rows["door"]["text"]) == (60, "every 60 min")
    assert rows["door"]["url"] == "/settings/devices/door#timing"
    assert (rows["hall"]["wake_minutes"], rows["hall"]["text"]) == (5, "every 5 min")
    # An always-on display has no sleep interval to show, but still links.
    assert (rows["desk"]["sleeps"], rows["desk"]["wake_minutes"]) == (False, None)
    assert rows["desk"]["text"] == "stays on"
    assert rows["desk"]["url"] == "/settings/devices/desk#timing"


def test_a_trmnl_wakes_at_its_refresh_rate(app: Flask) -> None:
    # #793: a TRMNL sets its cadence with refresh_rate_s, not
    # sleep_interval_s, and said "stays on" although it deep-sleeps.
    _register(app, "trmnl", kind="trmnl_client", refresh_rate_s=300)
    _register(app, "fresh", kind="trmnl_client")
    app.config["PAGE_STORE"].save(Page(id="a", name="A", device_ids=["trmnl", "fresh"]))
    rows = {r["id"]: r for r in _rows(app, "a")}
    assert (rows["trmnl"]["sleeps"], rows["trmnl"]["text"]) == (True, "every 5 min")
    # Not set yet: the manifest's default, 60 s
    assert (rows["fresh"]["wake_minutes"], rows["fresh"]["text"]) == (1, "every 1 min")


def test_the_interval_shown_is_the_displays_not_a_stored_dashboard_value(app: Flask) -> None:
    _register(app, "door", sleep_interval_s=900, always_on=False)
    app.config["PAGE_STORE"].save(
        Page(id="a", name="A", device_ids=["door"], sleep_interval_s=86400)
    )
    assert _rows(app, "a")[0]["wake_minutes"] == 15


def test_what_feeds_the_dashboard_on_a_display(app: Flask) -> None:
    """Its own Updates, a lineup that sends it again on a timer, and a
    rotation's time for it. A lineup that sends just before each wake, a daily
    one, a manual one, a disabled one and one on another display say nothing."""
    _register(app, "door", sleep_interval_s=3600, always_on=False)
    _register(app, "hall", sleep_interval_s=3600, always_on=False)
    pages = app.config["PAGE_STORE"]
    pages.save(Page(id="a", name="A", device_ids=["door"], refresh_minutes=5))
    pages.save(Page(id="b", name="B"))
    decks = app.config["DECK_STORE"]
    one = [DeckPage(page_id="a")]
    timer: dict[str, Any] = {"advance": "timer", "device_ids": ["door"]}
    decks.upsert(Deck(id="again", name="Again", pages=one, advance_interval_minutes=15, **timer))
    decks.upsert(
        Deck(
            id="loop",
            name="Loop",
            pages=[DeckPage(page_id="a", dwell_minutes=10), DeckPage(page_id="b")],
            **timer,
        )
    )
    decks.upsert(Deck(id="jit", name="Jit", pages=one, advance_smart_sync=True, **timer))
    decks.upsert(
        Deck(
            id="daily",
            name="Daily",
            pages=one,
            advance_trigger="daily",
            advance_fires_at="08:00",
            **timer,
        )
    )
    decks.upsert(Deck(id="taps", name="Taps", pages=one, device_ids=["door"]))
    decks.upsert(Deck(id="off", name="Off", pages=one, enabled=False, **timer))
    decks.upsert(Deck(id="else", name="Else", pages=one, advance="timer", device_ids=["hall"]))

    assert _rows(app, "a")[0]["feeds"] == [
        {"every": 5, "noun": "updates"},
        {"every": 15, "noun": "sends", "lineup": "Again"},
        {"dwell": 10, "lineup": "Loop"},
    ]


def test_the_table_cell_sums_up_the_displays() -> None:
    row = {"sleeps": True, "wake_minutes": 60}
    assert dashboard_wake.wake_summary([row]) == {"text": "60 min", "sort": 60}
    assert dashboard_wake.wake_summary([row, {"sleeps": True, "wake_minutes": 1440}]) == {
        "text": "60 min to 1 day",
        "sort": 60,
    }
    assert dashboard_wake.wake_summary([{"sleeps": False, "wake_minutes": None}])["text"] == (
        "stays on"
    )
    assert dashboard_wake.wake_summary([]) == {"text": "-", "sort": ""}
    assert [dashboard_wake.wake_label(n) for n in (5, 90, 120, 150, 1440, 2880)] == [
        "5 min",
        "90 min",
        "2 h",
        "2 h 30 min",
        "1 day",
        "2 days",
    ]


def test_the_dashboards_page_lists_them_read_only(app: Flask) -> None:
    _register(app, "door", sleep_interval_s=3600, always_on=False)
    pages = app.config["PAGE_STORE"]
    pages.save(Page(id="a", name="A", device_ids=["door"], refresh_minutes=5))
    pages.save(Page(id="loose", name="Loose"))
    html = app.test_client().get("/pages?opened=a").get_data(as_text=True)

    assert "Display sleep interval" in html
    assert 'href="/settings/devices/door#timing"' in html
    row = html.split("data-wake-display='", 1)[1].split("'", 1)[0]
    data = json.loads(unescape(row))
    assert (data["id"], data["wake_minutes"]) == ("door", 60)
    assert data["feeds"] == [{"every": 5, "noun": "updates"}]
    assert "Not on a display yet." in html  # the unbound dashboard
    # The editable override is gone from the page.
    assert "Device wake-up interval" not in html
    assert 'name="sleep_interval_s"' not in html
    assert "sleep_interval_s_custom" not in html
    assert "dashboard_wake.js" in html and "lineup_wake.js" in html


def test_the_warning_words() -> None:
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("node is not on PATH in CI, so dashboard_wake_check.mjs did not run")
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, str(REPO_ROOT / "tests" / "dashboard_wake_check.mjs")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr or result.stdout
