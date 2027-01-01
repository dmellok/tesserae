"""The Send page's "Hold for" in a real browser (#663).

The choice keeps a lineup off the display, so it is on offer only while a
ticked display is in a lineup; ticking and unticking switches it on and off
and changes the line under it. Screenshots land in $SEND_HOLD_SHOTS when set.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.state.page_store import Page
from app.state.rotation_model import Rotation, RotationStep

_EXE = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
_SHOTS = os.environ.get("SEND_HOLD_SHOTS")


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return Path(_EXE or p.chromium.executable_path).exists()
    except Exception:
        return False


_HAS_CHROMIUM = _chromium_available()
if not _HAS_CHROMIUM and os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
    raise RuntimeError(
        "Playwright Chromium is required; run playwright install --with-deps chromium"
    )
pytestmark = [
    pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed"),
    pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning"),
]


@pytest.fixture(scope="module")
def pw() -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    from werkzeug.serving import make_server

    root = tmp_path_factory.mktemp("send-hold")
    app: Flask = create_app(
        testing=False,
        data_root=root,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    app.config["TESTING"] = True
    settings = app.config["SETTINGS_STORE"]
    settings.patch_section("app", {"onboarded": True})
    settings.patch_section("auth", {"disabled": True})
    client = app.test_client()
    for device_id in ("kitchen_frame", "study_frame"):
        added = client.post("/settings/devices/add", data={"id": device_id, "kind": "esp32_client"})
        assert added.status_code == 302
    app.config["PAGE_STORE"].save(
        Page(id="morning", name="Morning", device_ids=["study_frame", "kitchen_frame"])
    )
    # Only the kitchen frame is in a lineup.
    app.config["ROTATION_STORE"].upsert(
        Rotation(
            id="loop",
            name="Kitchen loop",
            device_ids=["kitchen_frame"],
            steps=[
                RotationStep(page_id="morning", dwell_minutes=15),
                RotationStep(page_id="evening", dwell_minutes=15),
            ],
        )
    )
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        thread.join(timeout=10)


def _shot(page: Any, name: str) -> None:
    if _SHOTS:
        Path(_SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(_SHOTS) / f"{name}.png"), full_page=True)


def test_hold_for_follows_the_ticked_displays(pw: Any, server: str) -> None:
    browser = pw.chromium.launch(executable_path=_EXE)
    try:
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(f"{server}/send", wait_until="domcontentloaded")
        hold = page.locator("[data-send-hold]")
        help_line = page.locator("[data-send-hold-help]")

        # Nothing ticked: switched off, and it says why.
        assert hold.is_disabled()
        assert "None of the ticked displays is in a lineup" in help_line.inner_text()
        _shot(page, "1-nothing-ticked")

        # A display that is in no lineup changes nothing.
        page.locator('.send-tile:has(input[value="study_frame"])').click()
        assert hold.is_disabled()

        # The one in a lineup switches it on; no hold is still the default.
        page.locator('.send-tile:has(input[value="kitchen_frame"])').click()
        assert hold.is_enabled()
        assert hold.input_value() == ""
        assert "next step unless you pick a time" in help_line.inner_text()
        labels = hold.locator("option").all_inner_texts()
        assert labels[0] == "Until the lineup's next step"
        assert "1 hour" in labels and "7 days" in labels
        hold.select_option("240")
        _shot(page, "2-lineup-display-ticked")

        # Unticked again: off, so the form would post no hold.
        page.locator('.send-tile:has(input[value="kitchen_frame"])').click()
        assert hold.is_disabled()
        assert hold.input_value() == ""
        _shot(page, "3-unticked-again")

        # Phone width: the field stays inside the page.
        page.set_viewport_size({"width": 390, "height": 900})
        page.locator('.send-tile:has(input[value="kitchen_frame"])').click()
        box = hold.bounding_box()
        assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= 390
        _shot(page, "4-phone")
        assert errors == []
    finally:
        browser.close()


def test_dashboard_review_offers_hold_for_selected_lineup(pw: Any, server: str) -> None:
    from playwright.sync_api import expect

    browser = pw.chromium.launch(executable_path=_EXE)
    try:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(f"{server}/send?dashboard=morning&device=kitchen_frame")
        hold = page.get_by_label("Hold for")
        expect(hold).to_be_visible()
        hold.select_option("30")
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        page.locator('[data-review] input[value="study_frame"]').check()
        page.locator('[data-review] input[value="kitchen_frame"]').uncheck()
        expect(hold).to_be_hidden()
        expect(hold).to_be_disabled()
    finally:
        browser.close()
