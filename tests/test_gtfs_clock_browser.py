"""In a live Chromium: the GTFS widget's "Show times as: Clock time" (#701).

The client is imported from the server and drawn into a shadow root with a
made-up board, so what is checked is the markup a panel would be given: the
clock time where the countdown was, no "min" after it, and the time to leave
worked out from the walk."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app

_EXE = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(_EXE or p.chromium.executable_path).exists()
    except Exception:
        return False


def _launch(p: Any) -> Any:
    return p.chromium.launch(executable_path=_EXE) if _EXE else p.chromium.launch()


_HAS_CHROMIUM = _chromium_available()
if not _HAS_CHROMIUM and os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
    raise RuntimeError(
        "Playwright Chromium is required; run playwright install --with-deps chromium"
    )
pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")


@pytest.fixture
def served(tmp_path: Path) -> Iterator[str]:
    from werkzeug.serving import make_server

    app: Flask = create_app(
        testing=False,
        data_root=tmp_path / "data",
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    app.config["TESTING"] = True
    store = app.config["SETTINGS_STORE"]
    store.patch_section("app", {"onboarded": True, "timezone": "UTC"})
    store.patch_section("auth", {"disabled": True})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)


_ARRIVALS = [
    {"route": "A", "headsign": "Inwood", "minutes": 4, "time": "14:05", "delay": 0},
    {"route": "A", "headsign": "Inwood", "minutes": 16, "time": "14:17", "delay": 2},
    {"route": "C", "headsign": "168 St", "minutes": 28, "time": "14:29", "delay": 0},
]

# Draws the widget once and reads back what a reader would see.
_DRAW = """async ({ size, options, arrivals }) => {
  const mod = await import("/plugins/gtfs/client.js");
  const host = document.createElement("div");
  host.style.width = "480px";
  host.style.height = "320px";
  document.body.appendChild(host);
  const shadow = host.attachShadow({ mode: "open" });
  mod.default(shadow, {
    cell: { size, options, w: 480, h: 320 },
    data: { arrivals, stop_name: "Canal St" },
    t: (key, fallback) => fallback ?? key,
    locale: "en",
  });
  const text = (sel) => [...shadow.querySelectorAll(sel)].map((n) => n.textContent.trim());
  const out = {
    pills: text(".gt-min .v"),
    units: text(".gt-min .u"),
    when: text(".gt-row .gt-when"),
    hero: text(".gt-hero-min"),
    heroUnit: text(".gt-hero-unit"),
    then: text(".gt-then").map((s) => s.replace(/\\s+/g, " ")),
  };
  host.remove();
  return out;
}"""


def _draw(base: str, size: str, options: dict[str, Any], arrivals: list[dict] | None = None):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page()
        page.goto(f"{base}/settings/devices")
        got = page.evaluate(
            _DRAW, {"size": size, "options": options, "arrivals": arrivals or _ARRIVALS}
        )
        browser.close()
    return got


def test_countdown_is_still_the_default(served: str) -> None:
    got = _draw(served, "md", {})
    assert got["pills"] == ["4", "16", "28"]
    assert got["units"] == ["min", "min", "min"]
    assert got["when"][0].startswith("14:05")


def test_clock_time_replaces_the_countdown_in_the_list(served: str) -> None:
    got = _draw(served, "md", {"time_display": "clock"})
    assert got["pills"] == ["14:05", "14:17", "14:29"]
    assert got["units"] == []
    # The time is in the pill, so the lead does not say it again; a delay does.
    assert not any("14:05" in w for w in got["when"])
    assert "2 min late" in got["when"][1]


def test_clock_time_in_the_hero(served: str) -> None:
    got = _draw(served, "sm", {"time_display": "clock"})
    assert got["hero"] == ["14:05"]
    assert got["heroUnit"] == ["arrives"]
    assert got["then"] == ["then 14:17 · 14:29"]

    got = _draw(served, "sm", {"time_display": "clock", "time_basis": "departure"})
    assert got["heroUnit"] == ["departs"]


def test_clock_time_with_a_walk_says_when_to_leave(served: str) -> None:
    got = _draw(served, "sm", {"time_display": "clock", "walk_minutes": 3})
    assert got["hero"] == ["14:02"]
    assert got["heroUnit"] == ["leave by"]

    # Leaving before midnight for a train just after it.
    late = [{"route": "A", "headsign": "Inwood", "minutes": 9, "time": "00:01", "delay": 0}]
    got = _draw(served, "sm", {"time_display": "clock", "walk_minutes": 5}, late)
    assert got["hero"] == ["23:56"]


def test_saved_stop_walk_uses_the_first_uncancelled_arrival(served: str) -> None:
    rows = [
        {**_ARRIVALS[0], "canceled": True, "walk_minutes": 1},
        {**_ARRIVALS[1], "walk_minutes": 6},
    ]
    got = _draw(served, "sm", {"time_display": "clock", "walk_minutes": 3}, rows)
    assert got["hero"] == ["14:11"]
