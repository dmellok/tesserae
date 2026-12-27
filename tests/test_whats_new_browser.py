"""The "what's new" dialog in a live Chromium: it keeps one size from the first
page to the last, so the Next button stays under the pointer while it is
clicked through, and it never loses the keyboard on the way.

The pages are of different heights (most have a picture, the last has none),
and the dialog used to grow and shrink with them, which moved the button out
from under the mouse between clicks. Measured from rendered geometry, at a
desktop, a short and a phone window, in both UI designs."""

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


_HAS_CHROMIUM = _chromium_available()
if not _HAS_CHROMIUM and os.environ.get("TESSERAE_REQUIRE_BROWSER_TESTS") == "1":
    raise RuntimeError(
        "Playwright Chromium is required; run playwright install --with-deps chromium"
    )
pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")


@pytest.fixture(params=["paper", "classic"])
def base_url(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[str]:
    from werkzeug.serving import make_server

    app: Flask = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    app.config["TESTING"] = True
    store = app.config["SETTINGS_STORE"]
    store.patch_section("app", {"onboarded": True, "ui_design": request.param})
    store.patch_section("auth", {"disabled": True})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)


@pytest.fixture
def browser() -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=_EXE) if _EXE else p.chromium.launch()
        yield b
        b.close()


def _box(page: Any, selector: str) -> tuple[float, float, float, float]:
    box = page.locator(selector).bounding_box()
    assert box is not None, selector
    return (round(box["x"]), round(box["y"]), round(box["width"]), round(box["height"]))


def _near(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    """The same box, give or take a pixel. A button under the pointer lifts by
    half a pixel (its hover style), and where the dialog happens to sit on a
    half pixel that rounds to one: measured, 733.53 at rest and 733.03 under
    the pointer, with nothing else in the dialog changing. A click aimed at
    the middle of a 34 px button does not miss by that."""
    return all(abs(x - y) <= 1 for x, y in zip(a, b, strict=True))


@pytest.mark.parametrize(
    ("width", "height"),
    [(1280, 900), (1280, 560), (390, 844)],
    ids=["desktop", "short", "phone"],
)
def test_the_dialog_and_its_next_button_stay_put(
    browser: Any, base_url: str, width: int, height: int
) -> None:
    ctx = browser.new_context(viewport={"width": width, "height": height})
    page = ctx.new_page()
    # ``?whats-new=1`` raises it whatever has been seen (the suite keeps the
    # unasked dialog closed, see tests/conftest.py).
    page.goto(f"{base_url}/settings/about?whats-new=1")
    page.wait_for_selector("[data-whats-new]")
    # Let the pictures load: an image arriving late would be a size change
    # of its own, and is not what this test is about.
    page.wait_for_load_state("load")
    for picture in page.locator("img.whats-new-picture").all():
        picture.evaluate("img => img.decode()")
        assert picture.evaluate("img => img.naturalWidth > 0")
    # The same for the fonts: text set in a font that arrives a moment later
    # is laid out again, once, whichever page is showing.
    page.evaluate("document.fonts.ready")
    page.wait_for_timeout(250)

    pages = page.locator("[data-whats-new-panel]").count()
    assert pages >= 2

    card = _box(page, ".whats-new-card")
    button = _box(page, "[data-whats-new-next]")
    # The whole of the button is on screen, so it can be clicked at all.
    assert button[1] + button[3] <= height

    for index in range(1, pages):
        # Click where the pointer already is: the middle of the button as it
        # stood on the first page. If the button had moved, this would miss.
        page.mouse.click(button[0] + button[2] / 2, button[1] + button[3] / 2)
        assert page.locator(f'[data-whats-new-panel="{index}"]').is_visible()
        assert _box(page, ".whats-new-card") == card, f"the dialog changed size on page {index + 1}"
        assert _near(_box(page, "[data-whats-new-next]"), button), f"Next moved on page {index + 1}"
        # The keyboard is still on the button that was clicked.
        assert page.evaluate("document.activeElement.hasAttribute('data-whats-new-next')")

    # Back, which was not there on the first page, has not pushed anything.
    page.click("[data-whats-new-back]")
    assert _near(_box(page, "[data-whats-new-next]"), button)

    # And one more click on the last page, in the same place, closes it.
    for _ in range(pages - 1):
        page.mouse.click(button[0] + button[2] / 2, button[1] + button[3] / 2)
    assert page.locator("[data-whats-new]").count() == 0
    ctx.close()


def test_pages_that_are_not_showing_are_out_of_reach(browser: Any, base_url: str) -> None:
    """Hidden pages keep their room, so they must not keep their links: Tab
    goes round what is on screen and nothing else."""
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    page.goto(f"{base_url}/settings/about?whats-new=1")
    page.wait_for_selector("[data-whats-new]")

    seen: list[str] = []
    for _ in range(14):
        page.keyboard.press("Tab")
        seen.append(
            page.evaluate(
                "(() => { const el = document.activeElement;"
                " const panel = el.closest('[data-whats-new-panel]');"
                " return (el.closest('[data-whats-new]') ? 'in' : 'out') + ':'"
                " + (panel ? panel.dataset.whatsNewPanel : '-'); })()"
            )
        )

    assert all(s.startswith("in:") for s in seen), seen
    # Only the first page's own link, never one from a page behind it.
    assert {s.split(":")[1] for s in seen} <= {"-", "0"}, seen
    ctx.close()
