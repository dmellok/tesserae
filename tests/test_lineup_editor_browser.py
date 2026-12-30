"""The lineup editor in a live Chromium, against the real routes: the header's
slice of the day, 1 When it runs (an end time turns a push into a rotation),
2 Dashboards (Alt+Arrow reorder, a gallery's items and their searchable grid,
add and remove, Discard), 3 Timing (options only where the display has them;
Smart sync switches off), the new-lineup flow, and a phone-width page."""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.state.deck_model import Deck, DeckPage
from app.state.page_store import Cell, Page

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

ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize("width", [1280, 390])
def test_duplicate_dashboard_copies_the_step_and_keeps_tile_controls(real, width):
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    deck = decks.get("morning")
    deck.pages[0] = DeckPage(
        page_id="weather",
        dwell_minutes=45,
        refresh_interval_minutes=60,
        conditions=[
            {
                "source_kind": "ha_entity",
                "source_id": "sensor.example_state",
                "operator": "==",
                "value": "on",
            }
        ],
    )
    decks.upsert(deck)
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit", width, touch=width == 390)
        duplicate = page.get_by_role("button", name="Duplicate Weather", exact=True)
        expect(duplicate).to_be_visible()
        assert float(duplicate.evaluate("e => getComputedStyle(e).opacity")) > 0
        assert duplicate.get_attribute("title") == "Duplicate Weather"
        if width == 390:
            box = duplicate.bounding_box()
            assert box["width"] >= 44 and box["height"] >= 44
        if width == 1280:
            duplicate.focus()
            page.keyboard.press("Enter")
        else:
            duplicate.tap()
        expect(page.locator("[data-step]")).to_have_count(3)
        copy_id = _steps(page)[1]
        assert _steps(page) == ["weather", copy_id, "agenda"]
        copied = app.config["PAGE_STORE"].get(copy_id)
        assert copied.name == "Weather copy"
        assert decks.get("morning").page_ids == ["weather", "agenda"]
        expect(page.locator("#dxe-save-state")).to_have_text("Unsaved changes")
        expect(page.locator("#dxe-live")).to_have_text("Duplicated Weather.")
        if width == 390:
            expect(page.locator(".ds-close")).to_be_focused()
        else:
            expect(page.locator(f'[data-step="{copy_id}"] .dxe-sel')).to_be_focused()
        assert (
            page.get_by_role("link", name="Edit dashboard Weather copy", exact=True)
            .get_attribute("href")
            .endswith(copy_id)
        )
        if width == 390:
            page.keyboard.press("Escape")
        page.locator(f'[data-step="{copy_id}"] .dxe-sel').press("Alt+ArrowRight")
        if width == 390:
            page.locator(f'[data-step="{copy_id}"] .dxe-sel').click()
            page.keyboard.press("Escape")
            page.locator(f'[data-step="{copy_id}"] .dxe-sel').click()
        assert _steps(page) == ["weather", "agenda", copy_id]
        if width != 390:
            page.locator(f'[data-step="{copy_id}"] .dxe-sel').click()
            expect(page.locator(f'[data-panel="{copy_id}"]')).to_have_count(0)
            page.locator(f'[data-step="{copy_id}"] .dxe-sel').click()
        expect(page.locator(f'[data-panel="{copy_id}"]')).to_be_visible()
        page.get_by_role("button", name="Zoom Weather copy preview", exact=True).click()
        expect(page.locator(".lu-lb")).to_be_visible()
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        _save(page)
        saved = decks.get("morning")
        assert saved.page_ids == ["weather", "agenda", copy_id]
        assert saved.pages[-1].dwell_minutes == 45
        assert saved.pages[-1].refresh_interval_minutes == 60
        assert saved.pages[-1].conditions == deck.pages[0].conditions
        assert not errors
        browser.close()


def test_duplicate_dashboard_in_a_new_lineup(real):
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/new?display=hall&page_id=weather")
        page.locator("[data-goto='3']").click()
        page.get_by_role("button", name="Duplicate Weather", exact=True).click()
        expect(page.locator("[data-step]")).to_have_count(2)
        copy_id = _steps(page)[1]
        assert app.config["PAGE_STORE"].get(copy_id).name == "Weather copy"
        assert len(app.config["DECK_STORE"].all()) == 2
        assert not errors
        _settle(page)
        browser.close()


def test_duplicate_missing_dashboard_is_hidden_and_deleted_source_explained(real):
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    app.config["PAGE_STORE"].delete("agenda")
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        assert page.locator('[data-step="agenda"] [data-duplicate]').count() == 0
        app.config["PAGE_STORE"].delete("weather")
        page.get_by_role("button", name="Duplicate Weather", exact=True).click()
        expect(page.locator("#dxe-save-state")).to_contain_text("deleted")
        assert _steps(page) == ["weather", "agenda"]
        expect(page.get_by_role("button", name="Duplicate Weather", exact=True)).to_be_enabled()
        assert not errors
        _settle(page)
        browser.close()


@pytest.mark.parametrize("offline", [False, True])
def test_duplicate_failure_keeps_edits_and_allows_retry(real, offline):
    from playwright.sync_api import expect, sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        page.locator("#dxe-title").fill("Changed lineup")
        page.locator("#dxe-title").blur()
        pending = []
        page.route("**/pages/weather/duplicate", lambda route: pending.append(route))
        page.get_by_role("button", name="Duplicate Weather", exact=True).click()
        expect(page.locator("[data-save]")).to_be_disabled()
        expect(page.locator("[data-discard]")).to_be_disabled()
        expect(page.get_by_role("button", name="Duplicate Weather", exact=True)).to_be_disabled()
        assert len(pending) == 1
        if offline:
            pending[0].abort()
        else:
            pending[0].fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps(
                    {"ok": False, "error": "Storage is full. Free some space and try again."}
                ),
            )
        expect(page.locator("#dxe-save-state")).to_contain_text("Couldn't duplicate Weather")
        assert _steps(page) == ["weather", "agenda"]
        assert page.locator("#dxe-title").input_value() == "Changed lineup"
        expect(page.get_by_role("button", name="Duplicate Weather", exact=True)).to_be_enabled()
        expect(page.locator("[data-save]")).to_be_enabled()
        page.unroute("**/pages/weather/duplicate")
        page.get_by_role("button", name="Duplicate Weather", exact=True).click()
        expect(page.locator("[data-step]")).to_have_count(3)
        assert page.locator("#dxe-title").input_value() == "Changed lineup"
        assert not errors
        _settle(page)
        browser.close()


@pytest.mark.parametrize("conditional", [False, True])
@pytest.mark.parametrize("width", [1280, 390])
def test_add_dashboard_offers_optional_conditions(real, conditional, width):
    """Picking a dashboard adds it at once, selected; a condition is optional
    and lives in its details."""
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    pages = app.config["PAGE_STORE"]
    pages.save(pages.get("clock").model_copy(update={"device_ids": ["hall"]}))
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit", width=width)
        page.locator("[data-picker]").click()
        page.locator('[data-add="clock"]').click()
        # Optional, in the picker, closed until asked for.
        cond = page.locator("#dxe-picker .dxe-pick-cond")
        assert cond.get_by_text("Only show while", exact=False).is_visible()
        assert cond.get_attribute("open") is None
        assert "clock" not in _steps(page)
        if conditional:
            cond.locator("> summary").click()
            assert "Skipped while a condition fails" in cond.inner_text()
            page.locator("#dxe-picker").get_by_role(
                "button", name="Add condition", exact=True
            ).click()
            page.locator("#dxe-picker .cp-row input[list]").fill("sensor.example_state")
        page.locator("[data-add-confirm]").click()
        assert "clock" in _steps(page)
        assert page.locator("[data-add-confirm]").count() == 0
        assert page.locator("#dxe-picker").count() == 0
        tile = page.locator('[data-expand="clock"]')
        if width == 390:
            expect(tile).to_have_attribute("aria-expanded", "false")
            tile.click()
        expect(page.locator('[data-panel="clock"]')).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#dxe-live")).to_have_text("Added Clock.")
        # Adding a conditioned dashboard never changes how the lineup picks,
        # and the legacy pick mode is not offered where it isn't already set.
        assert page.locator("[data-add-mode]").count() == 0
        assert page.locator("[data-mode-sel]").count() == 0
        _save(page)
        saved = app.config["DECK_STORE"].get("morning")
        step = next(s for s in saved.pages if s.page_id == "clock")
        assert bool(step.conditions) is conditional
        if conditional:
            assert step.conditions[0].source_id == "sensor.example_state"
        assert saved.advance_mode == "scheduled"
        assert not errors
        browser.close()


@pytest.fixture
def real(tmp_path: Path) -> Iterator[tuple[str, Flask]]:
    from PIL import Image
    from werkzeug.serving import make_server

    app: Flask = create_app(
        testing=False,
        data_root=tmp_path / "data",
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    app.config["TESTING"] = True
    app.config["SCHEDULER"].stop()  # These browser tests drive the routes themselves.
    settings = app.config["SETTINGS_STORE"]
    settings.patch_section("app", {"onboarded": True, "locale": "en-US"})
    settings.patch_section("auth", {"disabled": True})
    c = app.test_client()
    for dev, kind in (("hall", "esp32_client"), ("tv", "opendisplay_ha")):
        code = app.config["PAIRING_STORE"].issue(note="t").code
        resp = c.post(
            "/api/v1/device/register",
            headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
            data=json.dumps({"device_id": dev, "kind": kind}),
        )
        assert resp.status_code == 201
    # A TV that takes pushes: no buttons, never sleeps.
    app.config["DEVICE_REGISTRY"].get("tv").manifest["buttons"] = False
    folder = tmp_path / "data" / "plugins" / "picture_gallery" / "trip"
    folder.mkdir(parents=True)
    for i in range(30):
        Image.new("RGB", (32, 20), (i * 8, 90, 120)).save(folder / f"IMG_{i:03d}.jpg")
    Image.new("RGB", (32, 20), (200, 180, 90)).save(folder / "zz_beach.jpg")
    pages = app.config["PAGE_STORE"]
    gallery = Cell(
        id="g", plugin="picture_gallery", x=0, y=0, w=10, h=10, options={"folder": "trip"}
    )
    pages.save(
        Page(id="photos", name="Photos", device_ids=["tv"], refresh_minutes=30, cells=[gallery])
    )
    for pid, name, dev in (
        ("clock", "Clock", "tv"),
        ("climate", "Climate", "tv"),
        ("weather", "Weather", "hall"),
        ("agenda", "Agenda", "hall"),
    ):
        pages.save(Page(id=pid, name=name, device_ids=[dev]))
    decks = app.config["DECK_STORE"]
    decks.upsert(
        Deck(
            id="art", name="Art", device_ids=["tv"], advance="timer", advance_trigger="daily",
            advance_fires_at="06:00",
            pages=[DeckPage(page_id="photos"), DeckPage(page_id="clock"), DeckPage(page_id="climate")],
        )
    )  # fmt: skip
    decks.upsert(
        Deck(
            id="morning", name="Morning", device_ids=["hall"], advance="both",
            advance_trigger="cycle", advance_anchor="00:00", advance_smart_sync=True,
            pages=[DeckPage(page_id="weather"), DeckPage(page_id="agenda")],
        )
    )  # fmt: skip
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", app
    finally:
        server.shutdown()
        thread.join(timeout=10)


def _open(
    p: Any, base: str, path: str, width: int = 1280, *, touch: bool = False
) -> tuple[Any, Any, list[str]]:
    browser = _launch(p)
    page = browser.new_page(
        viewport={"width": width, "height": 900}, has_touch=touch, is_mobile=touch
    )
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + path, wait_until="load")
    return browser, page, errors


def _settle(page: Any) -> None:
    """Let the thumbnails finish (closing mid-response leaves a file handle open)."""
    page.wait_for_function("() => [...document.images].every(i => i.complete)")


def _save(page: Any) -> None:
    with page.expect_navigation():
        page.locator("[data-save]").click()
    _settle(page)


def _steps(page: Any) -> list[str]:
    return [r.get_attribute("data-step") for r in page.locator("[data-step]").all()]


def test_header_shows_this_lineups_slice_of_the_day(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        assert page.locator("#dxe-crumb-here").inner_text() == "hall"
        assert page.locator("#dxe-title").input_value() == "Morning"
        # The Lineups page's own bar, this lineup in the accent.
        assert page.locator(".dxe-daybar .lu-trk .lu-blk.is-mine").count() >= 1
        assert page.locator(".dxe-daybar .lu-scale").count() == 1
        assert page.locator(".dxe-live-line").count() == 1
        # Turning it off says so, and is an unsaved change.
        page.locator("#dxe-enabled").click()
        assert "Off" in page.locator(".dxe-live-line").inner_text()
        assert page.locator("#dxe-save-state").inner_text() == "Unsaved changes"
        _settle(page)
        assert errors == []
        browser.close()


def test_the_day_bar_drops_a_lineup_switched_off_or_set_to_by_hand(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    mine = ".dxe-daybar .lu-trk .lu-blk.is-mine"
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        assert page.locator(mine).count() >= 1
        page.locator("#dxe-enabled").click()
        assert page.locator(mine).count() == 0
        page.locator("#dxe-enabled").click()
        assert page.locator(mine).count() >= 1
        page.locator('[data-when="manual"]').click()
        assert page.locator(mine).count() == 0
        page.locator('[data-when="between"]').click()
        assert page.locator(mine).count() >= 1
        _settle(page)
        assert errors == []
        browser.close()


def test_a_redraw_from_an_item_list_keeps_the_raw_conditions_open(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    art = decks.get("art")
    sun = {"source_kind": "sun", "operator": "is_day", "value": {}}
    decks.upsert(
        art.model_copy(
            update={
                "pages": [
                    DeckPage.model_validate({"page_id": "photos", "conditions": [sun]}),
                    *art.pages[1:],
                ]
            }
        )
    )
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        held: list[Any] = []
        page.route("**/decks/dashboard-items?**", lambda route: held.append(route))
        page.locator('[data-expand="photos"]').click()
        page.locator("[data-ds-section=conditions]").click()
        picker = page.locator('[data-panel="photos"] [data-condition-picker]')
        picker.locator("summary").click()
        raw = picker.locator("textarea")
        raw.focus()
        assert raw.is_visible() and _fk(page) == "cond-photos"
        assert held, "the item list should still be on its way"
        held[0].continue_()  # its response redraws the editor
        page.wait_for_function("() => document.querySelector('[data-panel=photos] .dxe-strip img')")
        page.wait_for_timeout(100)  # the pickers start just after the redraw
        assert page.locator('[data-cond="photos"]').is_visible()
        assert _fk(page) == "cond-photos"
        _settle(page)
        assert errors == []
        browser.close()


def test_a_dashboard_without_conditions_can_be_given_one(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    sun = {"source_kind": "sun", "operator": "is_day", "value": {}}
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        page.locator('[data-expand="clock"]').click()
        page.locator("[data-ds-section=conditions]").click()
        page.locator('[data-add-cond="clock"]').click()
        picker = page.locator('[data-panel="clock"] [data-condition-picker]')
        picker.locator("summary").click()
        picker.locator("textarea").fill(json.dumps([sun]))
        assert page.locator("#dxe-save-state").inner_text() == "Unsaved changes"
        _save(page)
        assert errors == []
        browser.close()
    clock = next(pg for pg in app.config["DECK_STORE"].get("art").pages if pg.page_id == "clock")
    assert [(c.source_kind, c.operator) for c in clock.conditions] == [("sun", "is_day")]


def test_a_rotation_cut_to_one_dashboard_carries_its_cadence(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    morning = decks.get("morning")
    decks.upsert(
        morning.model_copy(
            update={
                "pages": [
                    morning.pages[0].model_copy(update={"dwell_minutes": 5}),
                    morning.pages[1],
                ]
            }
        )
    )
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        page.locator('[data-expand="weather"]').click()
        assert page.locator('[data-dwell="weather"]').count() == 1  # a cycle: its own time
        page.locator('[data-expand="agenda"]').click()
        page.locator('[data-remove="agenda"]').click()
        # Now an interval: its one cadence is what the dashboard showed for
        # (hall sends just before it wakes, every minute: a floor of 5 min).
        assert "at most every 5 min" in page.locator("#dxe-sections").inner_text()
        assert page.locator("[data-interval]").input_value() == "5"
        assert page.locator("[data-dwell]").count() == 0
        _save(page)
        d = decks.get("morning")
        assert (d.advance_trigger, d.advance_interval_minutes) == ("interval", 5)
        assert [x.dwell_minutes for x in d.pages] == [None]
        assert errors == []
        browser.close()


def test_when_an_end_time_turns_a_push_into_a_rotation(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        lead = page.locator("#dxe-h-when + .dxe-lead")
        assert lead.inner_text().startswith("Sends at ")
        warn = page.locator(".dxe-warn")
        assert warn.count() == 1 and "Only the first dashboard is sent." in warn.inner_text()
        assert page.locator(".dxe-step.is-muted").count() == 2  # not sent by a push
        warn.locator("[data-end=add]").click()
        assert page.locator(".dxe-warn").count() == 0
        page.locator('[data-time="end"]').fill("16:30")
        page.locator('[data-time="end"]').dispatch_event("change")
        assert lead.inner_text().startswith("Runs ")
        # A day off, with the Lineups tiles' mark.
        page.locator('.lu-dt[data-day="6"]').click()
        assert page.locator('.lu-dt[data-day="6"]').get_attribute("aria-pressed") == "false"
        assert "is-edited" in page.locator('.lu-dt[data-day="6"]').get_attribute("class")
        _save(page)
        d = app.config["DECK_STORE"].get("art")
        assert (d.advance_trigger, d.advance_anchor, d.advance_end_at) == (
            "cycle",
            "06:00",
            "16:30",
        )
        assert d.advance_days_of_week == [0, 1, 2, 3, 4, 5]
        assert page.locator("[data-flash]").first.inner_text().startswith("Saved Art")
        assert page.locator("#dxe-save-state").inner_text() == "All changes saved"
        # And back: x removes the end, a push at the start again.
        page.locator("[data-end=rm]").click()
        _save(page)
        d = app.config["DECK_STORE"].get("art")
        assert (d.advance_trigger, d.advance_fires_at) == ("daily", "06:00")
        assert errors == []
        browser.close()


def test_dashboards_reorder_items_add_remove_and_discard(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        assert _steps(page) == ["photos", "clock", "climate"]
        row = page.locator('[data-step="photos"]')
        assert row.locator(".lu-count").inner_text() == "×31"
        assert row.locator(".lu-tile.stacked").count() == 1
        # Alt+Down moves it; the live region says where it went.
        row.locator("[data-grip]").focus()
        page.keyboard.press("Alt+ArrowDown")
        assert _steps(page) == ["clock", "photos", "climate"]
        assert page.locator("[data-step]:focus-within").get_attribute("data-step") == "photos"
        # Its items: the first eight, then every one in a searchable, paged grid.
        page.locator('[data-expand="photos"]').click()
        head = page.locator('[data-panel="photos"] .ds-header')
        assert "Gallery · 31 photos" in head.inner_text()
        strip = page.locator('[data-panel="photos"] .dxe-strip .dxe-it')
        page.locator('[data-panel="photos"] .dxe-strip .dxe-it img').first.wait_for()
        assert strip.count() == 9
        page.locator('[data-grid="photos"]').click()
        grid = page.locator('[data-grid-for="photos"] .dxe-grid-items .dxe-it')
        grid.first.wait_for()
        assert grid.count() == 18
        assert page.locator(".dxe-range").text_content() == "1–18 of 31"
        page.locator('[data-gpage="2"]').first.click()
        page.wait_for_function(
            "() => document.querySelector('.dxe-range')?.textContent === '19–31 of 31'"
        )
        page.locator('[data-grid-q="photos"]').fill("beach")
        page.wait_for_function(
            "() => document.querySelector('.dxe-range')?.textContent === '1–1 of 1'"
        )
        assert page.locator('[data-grid-for="photos"] [aria-label$="zz_beach.jpg"]').count() == 1
        # Remove one, add one from the picker, then Discard puts it all back.
        page.locator('[data-remove="photos"]').click()
        page.locator("[data-picker]").click()
        assert page.locator('#dxe-picker [data-add="photos"]').count() == 1
        page.locator('#dxe-picker [data-add="photos"]').click()
        page.locator("#dxe-picker .wizard-footer [data-add-cancel]").click()
        assert _steps(page) == ["clock", "climate"]
        page.locator("[data-picker]").click()
        page.locator('#dxe-picker [data-add="photos"]').click()
        page.locator("[data-add-confirm]").click()
        assert _steps(page) == ["clock", "climate", "photos"]
        page.locator("[data-discard]").click()
        assert _steps(page) == ["photos", "clock", "climate"]
        assert page.locator("#dxe-save-state").inner_text() == "All changes saved"
        # A move that is saved persists.
        page.locator('[data-step="climate"] [data-grip]').focus()
        page.keyboard.press("Alt+ArrowUp")
        _save(page)
        assert app.config["DECK_STORE"].get("art").page_ids == ["photos", "climate", "clock"]
        assert errors == []
        browser.close()


def test_pace_shows_only_the_options_a_display_has(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        # A push-only TV: one line, no options.
        assert "always on, no buttons" in page.locator(".dxe-opts-none").inner_text()
        assert page.locator('[data-fold="options"]').count() == 0
        # A push of several: no time per dashboard, just the way to a rotation.
        pace = page.locator(".dxe-pace").inner_text()
        assert "Add end time to show them in turn." in pace and "shows for" not in pace
        _settle(page)
        page.goto(base + "/decks/morning/edit", wait_until="load")
        page.locator('[data-fold="options"] summary').click()
        opts = page.locator('[data-fold="options"]').inner_text()
        # Buttons always flip; the touch switch is only for a display with touch.
        assert "Touch also flips" not in opts and page.locator("[data-taps]").count() == 0
        # Sending just before it wakes is the Timing card's own line; the
        # timer is the way out of it.
        assert "How far ahead of a wake" in opts
        page.locator("[data-wake-timer]").click()
        assert page.locator("[data-wake-timer]").count() == 0
        assert "Send just before each wake" in page.locator(".dxe-pace").inner_text()
        _save(page)
        d = app.config["DECK_STORE"].get("morning")
        assert d.advance_smart_sync is False and d.advance == "both"
        assert errors == []
        browser.close()


def test_new_lineup_steps_and_creates(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    before = {d.id for d in app.config["DECK_STORE"].all()}
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/new")
        create = page.locator("[data-create]")
        assert create.is_disabled()
        assert page.locator("#dxe-save-state").inner_text() == "Step 1 of 3: pick a display."
        page.locator('[data-pick-display="tv"]').click()
        assert page.locator(".dxe-done").first.inner_text().startswith("")
        assert "Display" in page.locator(".dxe-done").first.inner_text()
        page.locator('[data-when="between"]').click()
        # Art pushes on the TV at 06:00. Explicit priority allows this window.
        page.locator('[data-time="start"]').fill("05:00")
        page.locator('[data-time="end"]').fill("16:30")
        page.locator('[data-time="end"]').dispatch_event("change")
        assert "Clashes with Art" in page.locator("#dxe-prio-why").inner_text()
        page.locator("#dxe-prio").fill("5")
        assert "This lineup keeps the display" in page.locator("#dxe-prio-why").inner_text()
        page.locator("[data-goto='3']").click()
        assert page.locator(".dxe-done").count() == 2
        assert "No dashboards yet" in page.locator(".dxe-none").inner_text()
        assert create.is_disabled()
        page.locator("[data-picker]").click()
        page.locator('#dxe-picker [data-add="photos"]').click()
        page.locator("[data-add-confirm]").click()
        page.locator("[data-picker]").click()
        page.locator('#dxe-picker [data-add="clock"]').click()
        page.locator("#dxe-picker .dxe-pick-cond > summary").click()
        page.locator("#dxe-picker").get_by_role("button", name="Add condition", exact=True).click()
        page.locator("#dxe-picker .cp-row").get_by_role("combobox").first.select_option(
            "time_window"
        )
        assert page.locator("[data-add-mode]").count() == 0
        page.locator("[data-add-confirm]").click()
        assert create.is_enabled()
        page.locator("#dxe-title").fill("Day art")
        with page.expect_navigation():
            create.click()
        _settle(page)
        made = [d for d in app.config["DECK_STORE"].all() if d.id not in before]
        assert len(made) == 1
        d = made[0]
        assert page.url.endswith(f"/decks/{d.id}/edit")
        assert (d.name, d.device_ids, d.page_ids) == ("Day art", ["tv"], ["photos", "clock"])
        assert d.advance_mode == "scheduled"
        assert d.advance_priority == 5
        assert len(d.pages[1].conditions) == 1
        assert (d.advance_trigger, d.advance_anchor, d.advance_end_at) == (
            "cycle",
            "05:00",
            "16:30",
        )
        assert errors == []
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_new_lineup_adds_a_picked_dashboard_in_one_step(
    real: tuple[str, Flask], width: int
) -> None:
    """The new lineup's Dashboards step: picking adds at once (no second
    confirm), the condition is optional and closed, and Create lineup is the
    one primary action, saying what is missing until it can run."""
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    before = {d.id for d in app.config["DECK_STORE"].all()}
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/new", width=width)
        page.locator('[data-pick-display="tv"]').click()
        page.locator('[data-time="start"]').fill("07:00")
        page.locator("[data-goto='3']").click()
        create = page.locator("[data-create]")
        state = page.locator("#dxe-save-state")
        # Empty: one add tile and a line; Create can't run and says why.
        assert "No dashboards yet" in page.locator(".dxe-none").inner_text()
        assert create.is_disabled()
        assert state.inner_text() == "Add at least one dashboard to create it."
        create.click(force=True)
        assert page.url.endswith("/decks/new")
        assert page.evaluate("() => document.activeElement.dataset.picker !== undefined")
        # Picking a dashboard adds it, selected, with nothing else to confirm.
        page.locator("[data-picker]").click()
        assert (
            page.locator("#dxe-picker").get_by_role("heading", name="Add a dashboard").is_visible()
        )
        page.locator('#dxe-picker [data-add="photos"]').click()
        page.locator("[data-add-confirm]").click()
        assert _steps(page) == ["photos"]
        assert page.locator("#dxe-picker").count() == 0
        assert page.locator("[data-add-confirm], [data-add-cancel]").count() == 0
        tile = page.locator('[data-expand="photos"]')
        expect(tile).to_be_focused()
        if width == 390:
            expect(tile).to_have_attribute("aria-expanded", "false")
            tile.click()
        expect(tile).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#dxe-live")).to_have_text("Added Photos.")
        # The condition is optional and closed: no editor, no raw JSON, until asked.
        panel = page.locator('[data-panel="photos"]')
        assert panel.locator("[data-condition-picker]").count() == 0
        assert page.get_by_text("Edit raw JSON").count() == 0
        panel.locator("[data-ds-section=conditions]").click()
        panel.locator('[data-add-cond="photos"]').click()
        assert panel.locator("[data-condition-picker]").is_visible()
        panel.locator('[data-clear-cond="photos"]').click()
        assert panel.locator("[data-condition-picker]").count() == 0
        page.keyboard.press("Escape")
        # Ready: one primary action on the page, the Cancel link before it.
        assert create.is_enabled()
        ready = " ".join(state.inner_text().replace("\u202f", " ").split())
        assert ready == "Ready: 1 dashboard on tv, at 7 AM, every day."
        prim = page.locator("#deck-editor .lu-btn-primary:visible")
        assert prim.count() == 1 and prim.get_attribute("data-create") is not None
        cancel = page.locator('[data-fk="f-cancel"]')
        assert cancel.evaluate("e => e.tagName") == "A"
        c, b = cancel.bounding_box(), create.bounding_box()
        assert c and b and c["x"] + c["width"] <= b["x"]
        assert b["height"] >= 44 and c["height"] >= 44
        over = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert over <= 0, over
        with page.expect_navigation():
            create.click()
        _settle(page)
        made = [d for d in app.config["DECK_STORE"].all() if d.id not in before]
        assert len(made) == 1 and made[0].page_ids == ["photos"]
        assert not made[0].pages[0].conditions
        assert errors == []
        browser.close()


@pytest.mark.parametrize(
    "path", ["/decks/art/edit", "/decks/morning/edit", "/decks/new?display=hall"]
)
def test_a_phone_width_page_never_scrolls_sideways(real: tuple[str, Flask], path: str) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, path, width=420)
        tile = page.locator("[data-expand]").first
        if tile.count():
            tile.click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.keyboard.press("Escape")
        picker = page.locator("[data-picker]").first
        if picker.count():
            picker.click()
        over = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert over <= 0, over
        # Every control is reachable by keyboard and labelled.
        unlabelled = page.evaluate(
            """() => [...document.querySelectorAll('#deck-editor button, #deck-editor input, #deck-editor select')]
                .filter((e) => !e.closest('[hidden]') && e.type !== 'hidden')
                .filter((e) => !(e.getAttribute('aria-label') || e.textContent.trim() || e.labels?.length || e.title))
                .map((e) => e.outerHTML.slice(0, 80))"""
        )
        assert unlabelled == []
        _settle(page)
        assert errors == []
        browser.close()


# -- review fixes ------------------------------------------------------------------


def _fk(page: Any) -> str | None:
    return page.evaluate("() => document.activeElement?.dataset?.fk || null")


def test_a_lineup_on_two_displays_keeps_both_and_a_stale_save_is_refused(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    app.config["PAGE_STORE"].save(Page(id="both", name="Both", device_ids=["hall", "tv"]))
    store = app.config["DECK_STORE"]
    store.upsert(
        Deck(
            id="shared", name="Shared", device_ids=["hall", "tv"], pages=[DeckPage(page_id="both")]
        )
    )
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/shared/edit")
        assert page.locator("#dxe-crumb-here").inner_text() == "hall + tv"
        assert "hall + tv" in page.locator("#dxe-loc").inner_text()
        _save(page)  # no edits
        assert store.get("shared").device_ids == ["hall", "tv"]
        # Renamed elsewhere (another tab) after this page loaded: refused.
        store.upsert(store.get("shared").model_copy(update={"name": "Theirs"}))
        page.locator("#dxe-title").fill("Mine")
        page.locator("[data-save]").click()
        state = page.locator("#dxe-save-state")
        page.wait_for_function(
            "() => document.querySelector('#dxe-save-state').textContent.startsWith('Changed')"
        )
        assert state.inner_text() == "Changed elsewhere; reload to see it."
        assert page.locator("[data-reload]").is_visible()
        assert store.get("shared").name == "Theirs"
        # Deleted elsewhere: refused, not made again.
        store.delete("shared")
        page.locator("[data-save]").click()
        page.wait_for_function(
            "() => document.querySelector('#dxe-save-state').textContent.includes('deleted')"
        )
        assert store.get("shared") is None
        _settle(page)
        assert errors == []
        browser.close()


def test_keyboard_focus_stays_put_through_a_redraw(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        page.locator('[data-when="at"]').focus()
        page.keyboard.press("Enter")
        assert _fk(page) == "when-at"
        page.locator('[data-when="between"]').focus()
        page.keyboard.press("Enter")
        assert _fk(page) == "when-between"
        page.locator('[data-expand="agenda"]').click()
        page.locator('[data-home="agenda"]').focus()
        page.keyboard.press("Enter")
        assert _fk(page) == "ds-close"
        assert (
            page.locator('[data-panel="agenda"] .ds-status')
            .get_by_text("Home", exact=True)
            .is_visible()
        )
        assert page.locator('[data-home="agenda"]').count() == 0
        # 12:00 AM as an end is midnight, not a window that ends before it starts.
        page.locator('[data-time="end"]').fill("00:00")
        page.locator('[data-time="end"]').dispatch_event("change")
        assert page.locator("#dxe-end-err").count() == 0
        # Discard puts the On word back with the switch.
        page.locator("#dxe-enabled").click()
        assert page.locator("#dxe-on-word").inner_text() == "Off"
        page.locator("[data-discard]").click()
        assert page.locator("#dxe-on-word").inner_text() == "On"
        page.locator('[data-when="between"]').click()  # discard put it back to between
        page.locator('[data-time="end"]').fill("00:00")
        page.locator('[data-time="end"]').dispatch_event("change")
        _save(page)
        d = app.config["DECK_STORE"].get("morning")
        assert (d.advance_trigger, d.advance_anchor, d.advance_end_at) == ("cycle", "00:00", None)
        assert errors == []
        browser.close()


def test_quiet_hours_say_what_really_happens(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    app.config["SETTINGS_STORE"].patch_section(
        "app",
        {
            "locale": "en-US",  # 12-hour times, whatever the host's locale is
            "quiet_hours_enabled": True,
            "quiet_hours_start": "23:00",
            "quiet_hours_end": "08:08",
        },
    )
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        # A daily push in quiet hours is skipped, and the header says so.
        assert (
            page.locator(".dxe-live-line").inner_text() == "Skipped: 6 AM is in tv's quiet hours."
        )
        # + End time doesn't make a window that is all quiet hours.
        page.locator('.dxe-time [data-end="add"]').click()
        assert page.locator('[data-time="end"]').input_value() == "09:45"
        page.locator('[data-time="end"]').fill("07:00")
        page.locator('[data-time="end"]').dispatch_event("change")
        assert "Sends nothing: all of it is in " in page.locator(".dxe-warn").inner_text()
        _settle(page)
        # A new lineup starts after quiet hours; an end equal to the start is said
        # at once, and Continue waits for it.
        page.goto(base + "/decks/new?display=hall", wait_until="load")
        assert page.locator('[data-time="start"]').input_value() == "08:15"
        page.locator('[data-when="between"]').click()
        page.locator('[data-time="end"]').fill("08:15")
        page.locator('[data-time="end"]').dispatch_event("change")
        assert page.locator("#dxe-end-err").inner_text() == "Start and end must differ."
        page.locator("[data-goto='3']").click(force=True)  # aria-disabled: still focusable
        assert page.locator(".dxe-done").count() == 1
        assert page.locator("#dxe-save-state").inner_text() == "Start and end must differ."
        # Started from a display's +: its display can't be changed.
        assert page.locator(".dxe-done [data-goto='1']").count() == 0
        _settle(page)
        assert errors == []
        browser.close()


def test_a_save_in_flight_a_cancelled_drag_and_a_double_push(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        # Esc (dropEffect none) puts the rows back; a real drop keeps the move.
        drag = """(effect) => {
            const rows = [...document.querySelectorAll('[data-step]')];
            const dt = new DataTransfer();
            rows[0].dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
            const r = rows[2].getBoundingClientRect();
            rows[2].dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true,
                dataTransfer: dt, clientX: r.right - 1, clientY: r.top + 5}));
            dt.dropEffect = effect;
            rows[0].dispatchEvent(new DragEvent('dragend', {bubbles: true, dataTransfer: dt}));
        }"""
        page.evaluate(drag, "none")
        assert _steps(page) == ["photos", "clock", "climate"]
        assert page.locator("#dxe-save-state").inner_text() == "All changes saved"
        climate = page.locator('[data-step="climate"]')
        climate.evaluate("(e) => e.scrollIntoView({ block: 'center' })")
        box = climate.bounding_box()
        assert box is not None
        page.locator('[data-step="photos"] [data-grip]').drag_to(
            climate, target_position={"x": box["width"] - 30, "y": 40}
        )
        assert _steps(page) == ["clock", "climate", "photos"]
        assert page.locator("#dxe-save-state").inner_text() == "Unsaved changes"
        page.locator("[data-discard]").click()
        # Push now (in the open dashboard's details): one request however fast it is clicked.
        page.locator('[data-step="photos"] .dxe-sel').click()
        pushes: list[Any] = []
        page.route("**/push-step", lambda route: pushes.append(route))
        page.locator('[data-push="photos"]').click()
        page.locator('[data-push="photos"]').click(force=True)
        page.wait_for_timeout(200)
        assert len(pushes) == 1
        assert page.locator('[data-push="photos"]').is_disabled()
        pushes[0].fulfill(json={"ok": True, "message": "Sent."})
        page.wait_for_function("() => !document.querySelector('[data-push=\"photos\"]').disabled")
        # Nothing can be edited while a save is on its way.
        held: list[Any] = []
        page.route("**/decks/editor-save", lambda route: held.append(route))
        page.locator("#dxe-title").fill("Before")
        page.locator("[data-save]").click()
        page.wait_for_function("() => document.getElementById('dxe-sections').inert")
        assert page.evaluate("() => document.getElementById('dxe-hero').inert")
        assert page.locator("[data-discard]").is_disabled()
        with page.expect_navigation():
            held[0].continue_()
        _settle(page)
        assert app.config["DECK_STORE"].get("art").name == "Before"
        assert errors == []
        browser.close()


def test_the_audit_hides_what_does_nothing(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    app.config["DECK_STORE"].upsert(
        Deck(id="hand", name="Hand", device_ids=["hall"], pages=[DeckPage(page_id="weather")])
    )
    with sync_playwright() as p:
        # A daily push on a TV: no Keep ready, no pre-render claim, no Mode,
        # no Min hold. Priority stays, saying nothing overlaps it (#625).
        browser, page, errors = _open(p, base, "/decks/art/edit")
        text = page.locator("#dxe-sections").inner_text()
        assert "Nothing else runs at this time" in text
        for gone in ("Keep ready", "Picks", "Min hold", "pre-rendered", "Advanced"):
            assert gone not in text, gone
        page.locator('[data-expand="clock"]').click()
        page.locator("[data-ds-section=conditions]").click()
        # No conditions: the editor stays shut behind "Add a condition".
        assert page.locator('[data-cond="clock"]').count() == 0
        assert page.locator('[data-add-cond="clock"]').count() == 1
        _settle(page)
        # By hand: no days, no timer row, and the header says how it flips.
        page.goto(base + "/decks/hand/edit", wait_until="load")
        assert page.locator(".dxe-days").count() == 0
        assert "shows for" not in page.locator(".dxe-pace").inner_text()
        assert page.locator(".dxe-live-line").inner_text() == "By hand: buttons flip it."
        _settle(page)
        assert errors == []
        browser.close()


def test_the_phone_bar_shows_the_lineups_name(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit", width=420)
        assert page.locator("[data-page-bar-title]").text_content() == "Art"
        page.locator("#dxe-title").fill("Art day")
        assert page.locator("[data-page-bar-title]").text_content() == "Art day"
        _settle(page)
        assert errors == []
        browser.close()


# -- the Dashboards strip: the Lineups page's tiles, bigger ---------------------------

_TILE_GEOMETRY = """(id) => {
  const tile = document.querySelector(`[data-step="${id}"]`);
  const box = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, w: r.width, h: r.height, r: r.right, b: r.bottom };
  };
  const sheet = getComputedStyle(tile.querySelector('.lu-tile'), '::before');
  return {
    thumb: box(tile.querySelector('.lu-thumb')),
    count: box(tile.querySelector('.lu-count')),
    stacked: tile.querySelector('.lu-tile').classList.contains('stacked'),
    sheet: { transform: sheet.transform, opacity: sheet.opacity, border: sheet.borderTopColor },
  };
}"""


def _register(app: Flask, dev: str, kind: str) -> None:
    code = app.config["PAIRING_STORE"].issue(note="t").code
    resp = app.test_client().post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": dev, "kind": kind}),
    )
    assert resp.status_code == 201


@pytest.mark.parametrize("width", [1280, 420])
def test_dashboards_are_big_display_shaped_tiles_that_open_their_details(
    real: tuple[str, Flask], width: int
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    # A portrait panel (Visionect 1440x2560) next to the landscape TV.
    _register(app, "frame", "visionect")
    folder = {"folder": "trip"}
    gallery = Cell(id="g", plugin="picture_gallery", x=0, y=0, w=10, h=10, options=folder)
    pages = app.config["PAGE_STORE"]
    pages.save(Page(id="tall", name="Tall photos", device_ids=["frame"], cells=[gallery]))
    long = "A very long dashboard name that never runs past its tile in the strip"
    pages.save(Page(id="note", name=long, device_ids=["frame"]))
    app.config["DECK_STORE"].upsert(
        Deck(id="hallway", name="Hallway", device_ids=["frame"], advance="timer",
             advance_trigger="cycle", advance_anchor="06:00",
             pages=[DeckPage(page_id="tall"), DeckPage(page_id="note")])
    )  # fmt: skip
    with sync_playwright() as p:
        for path, first, other, portrait in (
            ("/decks/art/edit", "photos", "clock", False),
            ("/decks/hallway/edit", "tall", "note", True),
        ):
            browser, page, errors = _open(p, base, path, width=width)
            a = page.evaluate(_TILE_GEOMETRY, first)
            b = page.evaluate(_TILE_GEOMETRY, other)
            th = a["thumb"]
            # The tile is the display's shape, and much bigger than a Lineups tile.
            if portrait:
                assert th["h"] > th["w"] and abs(th["w"] / th["h"] - 1440 / 2560) < 0.03, th
                assert th["h"] >= (140 if width < 600 else 190), th
            else:
                assert th["w"] > th["h"] and abs(th["w"] / th["h"] - 800 / 480) < 0.03, th
                assert th["w"] >= (150 if width < 600 else 200), th
            assert abs(b["thumb"]["h"] - th["h"]) < 1 and abs(b["thumb"]["y"] - th["y"]) < 1
            # Many items: a stacked card with real edges and the count on its corner.
            assert a["stacked"] and not b["stacked"]
            assert a["sheet"]["opacity"] == "1" and a["sheet"]["transform"] != "none"
            c = a["count"]
            assert page.locator(f'[data-step="{first}"] .lu-count').inner_text() == "×31"
            assert th["x"] < c["x"] < th["r"] < c["r"] <= th["r"] + 14, (c, th)
            assert th["y"] < c["y"] < th["b"] < c["b"] <= th["b"] + 14, (c, th)
            # Desktop wraps onto more lines; a phone scrolls the strip sideways, not the page.
            wrap = page.evaluate(
                "() => getComputedStyle(document.getElementById('dxe-steps')).flexWrap"
            )
            assert wrap == ("nowrap" if width < 600 else "wrap")
            assert page.evaluate(
                "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"
            )
            if portrait:
                name = page.locator(f'[data-step="{other}"] .lu-step-name')
                assert name.evaluate("(e) => e.getBoundingClientRect().height") < 44  # two lines
            # The selected dashboard carries its picture and stack into the sidebar.
            page.locator(f'[data-step="{first}"] .dxe-sel').click()
            panel = page.locator(f'[data-panel="{first}"]')
            assert "is-open" in page.locator(f'[data-step="{first}"]').get_attribute("class")
            head = panel.locator(".ds-header")
            assert "Gallery · 31 photos" in head.inner_text()
            assert head.locator(".ds-widget-icon.ph-images").count() == 1
            assert panel.locator(".lu-tile.stacked .lu-thumb").count() == 1
            if width < 701:
                assert panel.get_attribute("aria-modal") == "true"
                page.keyboard.press("Escape")
            else:
                assert panel.get_attribute("role") == "complementary"
            page.locator(f'[data-step="{other}"] .lu-step-name').click()
            assert page.locator("[data-panel]").count() == 1
            assert page.locator(f'[data-panel="{other}"]').count() == 1
            page.keyboard.press("Escape")
            assert page.locator("[data-panel]").count() == 0
            assert page.evaluate("() => document.activeElement.dataset.fk") == f"sel-{other}"
            # Alt+Right moves the focused tile along the strip.
            page.keyboard.press("Alt+ArrowLeft")
            assert _steps(page)[0] == other
            _settle(page)
            assert errors == []
            browser.close()


def test_a_tiles_arrows_choose_the_item_that_push_now_sends(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    asked: list[str] = []
    pushed: list[dict[str, Any]] = []

    def item(route: Any) -> None:
        from urllib.parse import parse_qs, urlparse

        key = parse_qs(urlparse(route.request.url).query)["item"][0]
        asked.append(key)
        route.fulfill(
            json={"ok": True, "state": "ready", "item": key, "thumb_url": f"/_img/{key}.png",
                  "large_url": f"/_img/{key}.png?lg=1", "sig": key}
        )  # fmt: skip

    def push(route: Any) -> None:
        pushed.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(json={"ok": True, "message": "Sent."})

    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        page.route(
            "**/_img/**", lambda r: r.fulfill(path=str(REPO_ROOT / "static/brand/icon-192.png"))
        )
        page.route("**/step-item?**", item)
        page.route("**/push-step", push)
        tile = page.locator('[data-step="photos"]')
        # Only a dashboard with items has the arrows, inside its picture, named for them.
        assert page.locator('[data-step="clock"] .lu-items').count() == 0
        nxt = tile.locator('.lu-it[aria-label="Next photo"]')
        prev = tile.locator('.lu-it[aria-label="Previous photo"]')
        assert nxt.count() == 1 and prev.count() == 1
        assert tile.locator(".lu-items").evaluate("(e) => getComputedStyle(e).opacity") == "0"
        tile.hover()
        page.wait_for_function(
            "() => getComputedStyle(document.querySelector('[data-step=photos] .lu-items')).opacity === '1'"
        )
        th = tile.locator(".lu-thumb").bounding_box()
        it = tile.locator(".lu-items").bounding_box()
        assert th["x"] <= it["x"] and it["x"] + it["width"] <= th["x"] + th["width"]
        assert th["y"] <= it["y"] and it["y"] + it["height"] <= th["y"] + th["height"]
        nxt.click()
        nxt.click()
        page.wait_for_function(
            "() => document.querySelector('[data-step=photos] .lu-thumb img')?.getAttribute('src') === '/_img/IMG_001.jpg.png'"
        )
        assert asked == ["IMG_001.jpg"]  # the arrows rested on the second photo
        assert tile.locator(".lu-it-pos").inner_text() == "2/31"
        # Push now sends the photo shown.
        tile.locator(".dxe-sel").click()
        page.locator('[data-push="photos"]').click()
        page.wait_for_function("() => !document.querySelector('[data-push=\"photos\"]').disabled")
        assert pushed == [{"page_id": "photos", "display_id": "tv", "item": "IMG_001.jpg"}]
        # The keyboard reaches them too.
        prev.focus()
        page.keyboard.press("Enter")
        page.wait_for_function(
            "() => document.querySelector('[data-step=photos] .lu-thumb img')?.getAttribute('src') === '/_img/IMG_000.jpg.png'"
        )
        _settle(page)
        assert errors == []
        browser.close()


def test_a_drawing_dashboards_arrows_draw_another_and_go_back(
    real: tuple[str, Flask], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright

    base, app = real
    reg = app.config["PLUGIN_REGISTRY"]
    real_get = reg.get
    album = SimpleNamespace(manifest={"name": "Google album"}, server_module=SimpleNamespace())
    monkeypatch.setattr(
        reg, "get", lambda pid: album if pid == "picture_google_album" else real_get(pid)
    )
    cell = Cell(id="a", plugin="picture_google_album", x=0, y=0, w=10, h=10, options={})
    app.config["PAGE_STORE"].save(Page(id="album", name="Album", device_ids=["tv"], cells=[cell]))
    decks = app.config["DECK_STORE"]
    art = decks.get("art")
    decks.upsert(art.model_copy(update={"pages": [*art.pages, DeckPage(page_id="album")]}))
    drawn: list[str] = []

    def item(route: Any) -> None:
        from urllib.parse import parse_qs, urlparse

        key = parse_qs(urlparse(route.request.url).query)["item"][0]
        drawn.append(key)
        n = len(drawn)
        route.fulfill(
            json={"ok": True, "state": "ready", "item": key, "thumb_url": f"/_img/d{n}.png",
                  "large_url": f"/_img/d{n}.png", "sig": f"s{n}"}
        )  # fmt: skip

    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        icon = str(REPO_ROOT / "static/brand/icon-192.png")
        page.route("**/_img/**", lambda r: r.fulfill(path=icon))
        page.route("**/step-item?**", item)
        tile = page.locator('[data-step="album"]')
        # It is a collection that cannot count its photos: a stack, badged "random".
        assert tile.locator(".lu-count").inner_text() == "random"
        assert tile.locator(".lu-tile.stacked").count() == 1
        back = tile.locator('.lu-it[aria-label="Previous picture"]')
        assert back.is_disabled()  # nothing drawn here yet
        tile.hover()
        tile.locator('.lu-it[aria-label="Draw another"]').click()
        src = "() => document.querySelector('[data-step=album] .lu-thumb img')?.getAttribute('src')"
        page.wait_for_function(f"({src})() === '/_img/d1.png'")
        assert drawn[0].startswith("draw:")
        # Its details list what was drawn; Draw another there, in one action
        # row with Push now (× apart), draws one more.
        tile.locator(".dxe-sel").click()
        acts = page.locator(".ds-footer > div:last-child")
        assert acts.locator('[data-draw="album"]').count() == 1
        assert acts.locator('[data-push="album"]').count() == 1
        assert acts.locator(".ds-close").count() == 0
        page.locator('[data-draw="album"]').click()
        page.wait_for_function(f"({src})() === '/_img/d2.png'")
        assert page.locator('[data-panel="album"] .dxe-strip .dxe-it').count() == 3
        kids = page.locator('[data-panel="album"] .dxe-kids')
        assert kids.locator(".dxe-mono").text_content() == "Recent photos"
        assert "A random photo each time it's sent." in kids.inner_text()
        # Newest first: the second draw leads, the picture as sent is last.
        labels = kids.locator(".dxe-it-l").all_inner_texts()
        assert labels == ["Draw 2", "Draw 1", "Last sent"]
        # Back walks through them without drawing again, then to the picture as sent.
        tile.hover()
        back.click()
        page.wait_for_function(f"({src})() === '/_img/d1.png'")
        back.click()
        page.wait_for_function(f"!({src})()?.startsWith('/_img/')")
        assert len(drawn) == 2
        _settle(page)
        assert errors == []
        browser.close()


def test_collection_widgets_stack_and_plain_ones_do_not(
    real: tuple[str, Flask], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright

    import app.deck_routes as routes

    base, app = real
    reg = app.config["PLUGIN_REGISTRY"]
    real_get = reg.get
    widgets = {
        "fake_draw": ({"lineups": {"draw": True}}, SimpleNamespace()),
        "fake_counted": (
            {"lineups": {"draw": True}},
            SimpleNamespace(lineup_item_count=lambda options: 212),
        ),
        "fake_plain": ({}, SimpleNamespace()),
        "fake_list": (
            {"lineups": {"pin_option": "pick"}},
            SimpleNamespace(lineup_items=lambda options: []),
        ),
        "fake_listdraw": (
            {"lineups": {"pin_option": "pick", "draw": True}},
            SimpleNamespace(lineup_items=lambda options: []),
        ),
        "fake_list_cold": (
            {"lineups": {"pin_option": "pick"}},
            SimpleNamespace(lineup_items=lambda options: []),
        ),
    }

    def get(pid: str) -> Any:
        if pid in widgets:
            manifest, module = widgets[pid]
            return SimpleNamespace(manifest=manifest, server_module=module)
        return real_get(pid)

    monkeypatch.setattr(reg, "get", get)
    recent = [{"thumb": f"/_img/r{i}.png", "at": 100.0 - i} for i in range(1, 10)]
    monkeypatch.setattr(
        routes,
        "_recent_sent",
        lambda page_id, limit=8, device_id=None: recent[:limit] if page_id != "list_cold" else [],
    )
    pages = app.config["PAGE_STORE"]
    decks = app.config["DECK_STORE"]
    ids = {"draw": "fake_draw", "counted": "fake_counted", "plain": "fake_plain",
           "listdraw": "fake_listdraw", "list": "fake_list", "list_cold": "fake_list_cold"}  # fmt: skip
    for pid, plugin in ids.items():
        cell = Cell(id="c", plugin=plugin, x=0, y=0, w=10, h=10, options={})
        pages.save(Page(id=pid, name=pid, device_ids=["tv"], cells=[cell]))
    art = decks.get("art")
    decks.upsert(
        art.model_copy(update={"pages": [*art.pages, *[DeckPage(page_id=i) for i in ids]]})
    )

    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        icon = str(REPO_ROOT / "static/brand/icon-192.png")
        page.route("**/_img/**", lambda r: r.fulfill(path=icon))

        def step(pid: str) -> Any:
            return page.locator(f'[data-step="{pid}"]')

        assert step("draw").locator(".lu-count").inner_text() == "random"
        assert step("draw").locator(".lu-tile.stacked").count() == 1
        assert step("counted").locator(".lu-count").inner_text() == "×212"
        assert step("counted").locator(".lu-tile.stacked").count() == 1
        # Declares a list and a draw, lists nothing: it draws, with arrows.
        assert step("listdraw").locator(".lu-count").inner_text() == "random"
        assert step("listdraw").locator(".lu-it").count() == 2
        assert step("plain").locator(".lu-count").count() == 0
        assert step("plain").locator(".lu-tile.stacked").count() == 0
        # A list widget that listed nothing: a stack only because it has sent before,
        # no arrows, and its recent pictures can be looked at but not chosen.
        assert step("list").locator(".lu-tile.stacked").count() == 1
        assert step("list").locator(".lu-it").count() == 0
        assert step("list_cold").locator(".lu-tile.stacked").count() == 0
        step("list").locator(".dxe-sel").click()
        kids = page.locator('[data-panel="list"] .dxe-kids')
        assert kids.locator(".dxe-mono").text_content() == "Recent photos"
        assert "No matches to list right now." in kids.inner_text()
        assert kids.locator(".dxe-it").count() == 8
        assert kids.locator("[data-pin-item], [data-draw-pos]").count() == 0
        assert kids.locator(".dxe-it-l").first.inner_text() in ("Last sent", "On screen")
        step("listdraw").locator(".dxe-sel").click()
        dd = page.locator('[data-panel="listdraw"]')
        assert "No matches" not in dd.inner_text()
        assert dd.locator('[data-draw="listdraw"]').count() == 1
        step("list_cold").locator(".dxe-sel").click()
        cold = page.locator('[data-panel="list_cold"] .dxe-kids')
        assert "No matches to list right now." in cold.inner_text()
        assert cold.locator(".dxe-it").count() == 0
        # A draw widget's details: up to eight recent photos, newest first.
        step("draw").locator(".dxe-sel").click()
        strip = page.locator('[data-panel="draw"] .dxe-strip .dxe-it')
        assert strip.count() == 8
        assert page.locator('[data-panel="draw"] .dxe-it-l').first.inner_text() in (
            "Last sent",
            "On screen",
        )
        _settle(page)
        assert errors == []
        browser.close()


def _loc(page: Any) -> str:
    return page.locator("#dxe-loc").inner_text().replace("\n", " ")


def _open_move(page: Any) -> Any:
    # The menu eases shut after a choice; open it again once it has closed.
    page.wait_for_function("() => !document.querySelector('.dxe-top-ctl details.lu-more').open")
    page.locator("[data-loc-more]").click()
    page.locator("[data-move]").click()
    dlg = page.locator("dialog.dxe-move-dialog")
    dlg.wait_for(state="visible")
    return dlg


def test_the_header_holds_push_now_and_a_menu_with_move_and_delete(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        assert page.locator("[data-display-select], [data-change-display]").count() == 0
        assert "Display" not in page.locator(".dxe-sections").inner_text()
        assert _loc(page).startswith("On hall")
        # Push now and the menu are gone from the footer.
        assert (
            page.locator(".dxe-actionbar [data-push-lineup], .dxe-actionbar summary").count() == 0
        )
        assert [b.inner_text() for b in page.locator(".dxe-actionbar-btns button").all()] == [
            "Discard",
            "Save lineup",
        ]
        push = page.locator("[data-push-lineup]")
        assert push.inner_text() == "Push now"
        move = page.locator("[data-move]")
        menu = page.locator(".dxe-top-ctl details.lu-more")
        assert menu.evaluate("n => n.open") is False
        # Beside the On switch, top right, and the menu opens from the keyboard.
        a, b = push.bounding_box(), page.locator("#dxe-enabled").locator("xpath=..").bounding_box()
        assert abs((a["y"] + a["height"] / 2) - (b["y"] + b["height"] / 2)) < 20
        assert a["x"] < b["x"] and a["x"] > 600
        page.locator("[data-loc-more]").focus()
        page.keyboard.press("Enter")
        assert menu.evaluate("n => n.open") is True
        assert move.inner_text() == "Move to another display…"
        assert page.locator(".dxe-top-ctl .lu-more-menu .danger").inner_text() == "Delete lineup"
        assert page.locator(".dxe-top-ctl .lu-more-sep").count() == 1
        page.wait_for_timeout(300)
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('.dxe-top-ctl details.lu-more').open")
        assert _fk(page) == "loc-more"
        page.locator("[data-loc-more]").click()
        page.wait_for_timeout(300)
        page.screenshot(
            path="/tmp/lu-shots/header-menu.png",
            clip={"x": 0, "y": 0, "width": 1280, "height": 360},
        )
        _settle(page)
        assert errors == []
        browser.close()


def test_move_stages_shows_pending_saves_and_cancel_and_discard_reset(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    store = app.config["DECK_STORE"]
    state = "#dxe-save-state"
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        # Cancel (and Escape) leave everything as it was.
        dlg = _open_move(page)
        assert dlg.locator("select option").all_inner_texts() == ["tv"]
        assert dlg.locator("#dxe-move-lines").inner_text().startswith("Stops on hall; runs on tv.")
        assert "bind 2 dashboards to tv" in dlg.inner_text()
        dlg.locator("[data-cancel]").click()
        dlg.wait_for(state="detached")
        assert _fk(page) == "loc-more"
        assert _loc(page).startswith("On hall") and page.locator(state).inner_text() == (
            "All changes saved"
        )
        _open_move(page)
        page.keyboard.press("Escape")
        page.locator("dialog.dxe-move-dialog").wait_for(state="detached")
        assert _loc(page).startswith("On hall")
        # Confirm asks to bind the dashboards, then only stages it.
        dlg = _open_move(page)
        dlg.locator("[data-ok]").click()
        _bind_move(page)
        page.locator("#dxe-loc .is-pending").wait_for()
        assert _loc(page).startswith("Moving to tv")
        assert page.locator(state).inner_text() == "Unsaved changes"
        assert store.get("morning").device_ids == ["hall"]
        assert page.locator("#dxe-crumb-here").inner_text() == "tv"
        # Discard resets the move, and the bind answer with it.
        page.locator("[data-discard]").click()
        assert _loc(page).startswith("On hall")
        assert page.locator(state).inner_text() == "All changes saved"
        assert page.locator("[data-move-undo]").count() == 0
        # Undo drops it too.
        dlg = _open_move(page)
        dlg.locator("[data-ok]").click()
        _bind_move(page)
        page.locator("[data-move-undo]").click()
        assert _loc(page).startswith("On hall")
        assert page.locator(state).inner_text() == "All changes saved"
        # Discard asks again: nothing was remembered. Then Save moves it.
        dlg = _open_move(page)
        dlg.locator("[data-ok]").click()
        page.locator("dialog.bind-dialog:not(.dxe-move-dialog)").wait_for(state="visible")
        _bind_move(page)
        # Art runs on the destination at 6 AM. Resolve the new tie before saving.
        assert "Clashes with Art" in page.locator("#dxe-prio-why").inner_text()
        page.locator("#dxe-prio").fill("1")
        _save(page)
        assert store.get("morning").advance_priority == 1
        assert store.get("morning").device_ids == ["tv"]
        assert app.config["PAGE_STORE"].get("weather").device_ids == ["tv"]
        assert _loc(page).startswith("On tv")
        assert errors == []
        browser.close()


def _bind_move(page: Any) -> None:
    """Answer the bind prompt with a move: untick every display but the
    lineup's own (they start ticked, which keeps them), then confirm."""
    dlg = page.locator("dialog.bind-dialog:not(.dxe-move-dialog)")
    dlg.wait_for(state="visible")
    for box in dlg.locator(".bind-row:not(.is-target) input").all():
        box.uncheck()
    dlg.get_by_role("button", name=re.compile(r"^Move to ")).click()
    dlg.wait_for(state="detached")


def test_move_cancelled_at_the_bind_prompt_stays_put(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        dlg = _open_move(page)
        dlg.locator("[data-ok]").click()
        page.locator("dialog.bind-dialog:not(.dxe-move-dialog)").get_by_role(
            "button", name="Cancel"
        ).click()
        page.locator("dialog.bind-dialog:not(.dxe-move-dialog)").wait_for(state="detached")
        assert _loc(page).startswith("On hall")
        assert page.locator("#dxe-save-state").inner_text() == "All changes saved"
        assert errors == []
        browser.close()


def test_move_says_only_the_first_display_moves_on_a_shared_lineup(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    app.config["PAGE_STORE"].save(Page(id="both", name="Both", device_ids=["hall", "tv"]))
    app.config["DECK_STORE"].upsert(
        Deck(
            id="shared", name="Shared", device_ids=["hall", "tv"], pages=[DeckPage(page_id="both")]
        )
    )
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/shared/edit")
        assert _loc(page).startswith("On hall + tv")
        dlg = _open_move(page)
        assert "Only hall moves; tv stays." in dlg.locator("#dxe-move-lines").inner_text()
        assert errors == []
        browser.close()


def test_move_is_readable_in_a_phone_width_dark_page_and_labelled(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit", 420)
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
        assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path="/tmp/lu-move/header-420.png")
        dlg = _open_move(page)
        assert dlg.get_attribute("aria-labelledby") == "dxe-move-title"
        assert dlg.locator("label[for=dxe-move-to]").inner_text() == "Move to"
        # Focus starts in the dialog, on the display choice, and Escape gives it back.
        assert page.evaluate("() => document.activeElement.id") == "dxe-move-to"
        page.screenshot(path="/tmp/lu-move/dialog-420.png")
        page.keyboard.press("Escape")
        dlg.wait_for(state="detached")
        assert _fk(page) == "loc-more"
        assert errors == []
        browser.close()


# -- the "On screen now" thumbnail takes the display's shape ----------------------------


def _frame(app: Flask) -> None:
    c = app.test_client()
    code = app.config["PAIRING_STORE"].issue(note="t").code
    resp = c.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": "frame", "kind": "visionect"}),
    )
    assert resp.status_code == 201
    app.config["PAGE_STORE"].save(Page(id="fp", name="Frame page", device_ids=["frame"]))
    app.config["DECK_STORE"].upsert(
        Deck(id="fd", name="Frame lineup", device_ids=["frame"], pages=[DeckPage(page_id="fp")])
    )


_BOXES = """(sel) => [...document.querySelectorAll(sel)].map((t) => {
    const r = t.getBoundingClientRect();
    return [r.width, r.height, t.style.getPropertyValue('--arw') / t.style.getPropertyValue('--arh')];
})"""


@pytest.mark.parametrize("width", [1280, 420])
def test_the_header_thumbnail_is_the_displays_exact_shape(
    real: tuple[str, Flask], width: int
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    _frame(app)
    with sync_playwright() as p:
        for path, portrait in (("/decks/fd/edit", True), ("/decks/art/edit", False)):
            browser, page, errors = _open(p, base, path, width)
            ((w, h, ratio),) = page.evaluate(_BOXES, "#dxe-now .lu-thumb")
            assert abs(w / h - ratio) < 0.02
            assert (h > w) is portrait
            assert h <= 200
            if portrait and width == 1280:
                page.screenshot(path="/tmp/lu-move/header-portrait.png")
            assert errors == []
            browser.close()


def test_the_new_lineup_display_cards_keep_each_displays_shape(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    _frame(app)
    with sync_playwright() as p:
        for width in (1280, 420):
            browser, page, _errors = _open(p, base, "/decks/new", width)
            boxes = page.evaluate(_BOXES, ".dxe-dcard-th .lu-thumb")
            assert len(boxes) == 3
            for w, h, ratio in boxes:
                assert abs(w / h - ratio) < 0.02
            assert any(h > w for w, h, _r in boxes)
            browser.close()


# -- the header's day bar: this lineup's block drags and resizes into When it runs -----


def _window_lineup(app: Flask) -> None:
    app.config["DECK_STORE"].upsert(
        Deck(
            id="mid", name="Midday", device_ids=["tv"], advance="timer", advance_trigger="cycle",
            advance_anchor="09:00", advance_end_at="12:00",
            pages=[DeckPage(page_id="clock"), DeckPage(page_id="climate")],
        )
    )  # fmt: skip


def _times(page: Any) -> tuple[str, str]:
    return (
        page.locator('[data-time="start"]').input_value(),
        page.locator('[data-time="end"]').input_value(),
    )


def test_dragging_this_lineups_block_stages_the_time_and_nothing_else(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    _window_lineup(app)
    store = app.config["DECK_STORE"]
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/mid/edit")
        seen: list[str] = []
        page.on("request", lambda r: r.method == "POST" and seen.append(r.url))
        blk = page.locator(".dxe-daybar .lu-blk[data-edit]")
        # Only this lineup's block is draggable; the day's other blocks are inert.
        assert blk.count() == 1 and blk.get_attribute("data-lineup") == "mid"
        assert page.locator(".dxe-daybar .lu-blk:not([data-edit])").count() >= 1
        assert (
            page.locator(".dxe-daybar .lu-blk:not([data-edit]):not(.is-link)[tabindex]").count()
            == 0
        )
        assert blk.get_attribute("role") == "button"
        assert "Shift+arrows to resize the end" in blk.get_attribute("aria-label")
        assert _times(page) == ("09:00", "12:00")
        box = blk.bounding_box()
        track = page.locator(".dxe-daybar .lu-trk").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        hour = track["width"] / 24
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + hour * 1.1, y, steps=5)
        assert page.locator(".lu-drag-tip").inner_text().startswith("10\u202fAM")
        page.mouse.up()
        # The fields follow, the footer says unsaved, nothing was saved.
        assert _times(page) == ("10:00", "13:00")
        assert page.locator("#dxe-save-state").inner_text() == "Unsaved changes"
        assert store.get("mid").advance_anchor == "09:00"
        assert not [u for u in seen if "/window" in u or "/edits" in u]
        # A handle resizes the end alone.
        box = page.locator(".dxe-daybar .lu-blk[data-edit]").bounding_box()
        page.mouse.move(box["x"] + box["width"] - 3, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] - 3 + hour * 0.5, box["y"] + 5, steps=5)
        page.mouse.up()
        assert _times(page) == ("10:00", "13:30")
        # Discard puts the bar and the fields back.
        page.locator("[data-discard]").click()
        assert _times(page) == ("09:00", "12:00")
        assert page.locator("#dxe-save-state").inner_text() == "All changes saved"
        # Save applies a drag.
        box = page.locator(".dxe-daybar .lu-blk[data-edit]").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + hour * 2.1, y, steps=5)
        page.mouse.up()
        _save(page)
        d = store.get("mid")
        assert (d.advance_anchor, d.advance_end_at) == ("11:00", "14:00")
        assert not [u for u in seen if "/window" in u or "/edits" in u]
        assert errors == []
        browser.close()


def test_the_block_takes_the_lineups_keys_and_stops_at_the_next_lineup(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    _window_lineup(app)
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/mid/edit")
        page.locator(".dxe-daybar .lu-blk[data-edit]").focus()
        page.keyboard.press("ArrowRight")
        assert _times(page) == ("09:15", "12:15")
        assert _fk(page) == "bar-mine"
        page.keyboard.press("Shift+ArrowRight")
        assert _times(page) == ("09:15", "12:30")
        page.keyboard.press("Alt+Shift+ArrowLeft")
        assert _times(page) == ("09:00", "12:30")
        assert page.locator("#dxe-save-state").inner_text() == "Unsaved changes"
        # Enter goes to the start field.
        page.keyboard.press("Enter")
        assert _fk(page) == "start"
        # The 06:00 push on the same display is a wall: the start stops after it.
        page.locator(".dxe-daybar .lu-blk[data-edit]").focus()
        for _ in range(20):
            page.keyboard.press("Alt+Shift+ArrowLeft")
        assert _times(page)[0] == "06:15"
        assert errors == []
        browser.close()


def test_a_pushes_block_only_moves_and_the_bar_is_read_only_when_narrow(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, _errors = _open(p, base, "/decks/art/edit")
        blk = page.locator(".dxe-daybar .lu-blk[data-edit]")
        assert blk.count() == 1
        assert "resize" not in blk.get_attribute("aria-label")
        assert page.locator(".dxe-daybar .lu-h").count() == 0
        blk.focus()
        page.keyboard.press("ArrowRight")
        assert page.locator('[data-time="start"]').input_value() == "06:15"
        page.keyboard.press("Shift+ArrowRight")  # no end to resize
        assert page.locator('[data-time="start"]').input_value() == "06:30"
        browser.close()
        browser, page, _errors = _open(p, base, "/decks/art/edit", 420)
        assert page.locator(".dxe-daybar .lu-blk[data-edit]").count() == 0
        browser.close()


def test_another_lineups_block_opens_its_editor_and_guards_unsaved_edits(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    _window_lineup(app)
    app.config["DECK_STORE"].upsert(
        Deck(
            id="eve", name="Evening", device_ids=["tv"], advance="timer", advance_trigger="cycle",
            advance_anchor="18:00", advance_end_at="21:00",
            pages=[DeckPage(page_id="clock"), DeckPage(page_id="climate")],
        )
    )  # fmt: skip
    other = '.dxe-daybar .lu-blk.is-link[data-lineup="eve"]'
    with sync_playwright() as p:
        browser, page, _errors = _open(p, base, "/decks/mid/edit")
        link = page.locator(other)
        assert link.get_attribute("role") == "link"
        assert link.get_attribute("title") == "Edit Evening"
        assert "Edit Evening" in link.get_attribute("aria-label")
        # This lineup's own block and holds never navigate.
        assert page.locator(".dxe-daybar .lu-blk[data-edit]").get_attribute("role") == "button"
        assert page.locator(".dxe-daybar .lu-blk.hold.is-link").count() == 0
        page.locator(".dxe-daybar .lu-blk[data-edit]").click()
        assert page.url.endswith("/decks/mid/edit")
        # A click opens the other lineup's editor.
        link.click()
        page.wait_for_url("**/decks/eve/edit")
        _settle(page)
        # Keyboard: focus and Enter.
        page.goto(base + "/decks/mid/edit")
        _settle(page)
        page.locator(other).focus()
        page.keyboard.press("Enter")
        page.wait_for_url("**/decks/eve/edit")
        # With unsaved edits the leave-page prompt appears; dismissing stays.
        page.goto(base + "/decks/mid/edit")
        _settle(page)
        page.locator("#dxe-enabled").click()
        assert page.locator("#dxe-save-state").inner_text() == "Unsaved changes"
        dialogs: list[str] = []
        page.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
        page.locator(other).evaluate("(n) => n.click()")
        page.wait_for_timeout(300)
        assert dialogs == ["beforeunload"]
        assert page.url.endswith("/decks/mid/edit")
        browser.close()


def test_show_all_edits_the_whole_week_from_one_page(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    app.config["DECK_STORE"].upsert(
        Deck(
            id="wk", name="Weekdays", device_ids=["tv"], advance="timer", advance_trigger="cycle",
            advance_anchor="09:00", advance_end_at="12:00", advance_days_of_week=[0, 1, 2, 3, 4],
            pages=[DeckPage(page_id="clock"), DeckPage(page_id="climate")],
        )
    )  # fmt: skip
    app.config["DECK_STORE"].upsert(
        Deck(
            id="eve", name="Evening", device_ids=["tv"], advance="timer", advance_trigger="cycle",
            advance_anchor="18:00", advance_end_at="21:00",
            pages=[DeckPage(page_id="clock"), DeckPage(page_id="climate")],
        )
    )  # fmt: skip
    mine = ".dxe-daybar .lu-blk[data-edit]"
    with sync_playwright() as p:
        browser, page, _errors = _open(p, base, "/decks/wk/edit")
        assert page.locator(".dxe-wk-row").count() == 0
        toggle = page.locator("[data-week-toggle]")
        assert toggle.inner_text() == "Show all"
        toggle.click()
        assert page.locator("[data-week-toggle]").inner_text() == "Show today"
        labels = page.locator(".dxe-wk-row:not(.dxe-wk-scale) .dxe-wk-lab").all_inner_texts()
        assert [t.lower() for t in labels] == ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        assert page.locator(".dxe-wk-row.is-today").count() == 1
        # Its block is on its five days only, each draggable.
        assert page.locator(mine).count() == 5
        assert page.locator(".dxe-wk-row .lu-blk.is-link").count() >= 5
        # Dragging a block on a day that is not today edits the same start and end.
        today = int(page.locator(".dxe-wk-row.is-today").get_attribute("data-day"))
        day = next(d for d in range(5) if d != today)
        blk = page.locator(f'.dxe-wk-row[data-day="{day}"] .lu-blk[data-edit]')
        box = blk.bounding_box()
        hour = page.locator(f'.dxe-wk-row[data-day="{day}"] .lu-trk').bounding_box()["width"] / 24
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + hour * 1.1, y, steps=5)
        page.mouse.up()
        assert _times(page) == ("10:00", "13:00")
        # An empty cell on a day it does not run never adds the day.
        off = page.locator('.dxe-wk-row[data-day="6"] .lu-trk')
        before = page.locator("[data-day].lu-dt.on").count()
        off.click(position={"x": 60, "y": 8})
        assert page.locator("[data-day].lu-dt.on").count() == before
        assert page.locator(mine).count() == 5
        # The state is remembered per browser and survives a switch to another lineup.
        page.evaluate("window.scrollTo(0, 40)")
        dialogs: list[str] = []
        page.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
        page.locator(".dxe-wk-row .lu-blk.is-link[data-lineup='eve']").first.evaluate(
            "(n) => n.click()"
        )
        page.wait_for_timeout(300)
        assert dialogs == ["beforeunload"]  # unsaved edits still guard the switch
        page.locator("[data-discard]").click()
        page.reload()
        _settle(page)
        assert page.locator("[data-week-toggle]").inner_text() == "Show today"
        page.locator(".dxe-wk-row .lu-blk.is-link[data-lineup='eve']").first.click()
        page.wait_for_url("**/decks/eve/edit")
        _settle(page)
        assert page.locator(".dxe-wk-row").count() == 8
        # Show today collapses it again.
        page.locator("[data-week-toggle]").click()
        assert page.locator(".dxe-wk-row").count() == 0
        browser.close()


def test_pace_names_the_dashboards_with_their_own_time_and_links_to_them(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    morning = decks.get("morning")
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        # No dashboard has its own time: nothing is said.
        assert page.locator(".dxe-overridden").count() == 0
        assert "its own time" not in page.locator("#dxe-sections").inner_text()
        browser.close()
        decks.upsert(
            morning.model_copy(
                update={
                    "pages": [
                        morning.pages[0].model_copy(update={"dwell_minutes": 50}),
                        morning.pages[1].model_copy(update={"dwell_minutes": 63}),
                    ]
                }
            )
        )
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        line = page.locator(".dxe-overridden")
        assert line.inner_text() == "Overridden by: Weather (50 min), Agenda (1 h 3 min)"
        # Every dashboard has its own time: the default greyed, a warning icon
        # (the lead states the sleeping display's facts first).
        assert page.locator("#dxe-h-timing + .dxe-lead").inner_text() == (
            "hall sleeps and wakes every 1 min. Changes show at its next wake."
        )
        assert "is-unused" in page.locator("[data-interval]").get_attribute("class")
        assert line.locator(".lu-ico").count() == 1
        line.locator('[data-overridden="agenda"]').click()
        assert page.locator('[data-step="agenda"].is-open').count() == 1
        assert page.locator('[data-step="agenda"].is-flash').count() == 1
        _settle(page)
        assert errors == []
        browser.close()


def test_the_item_control_says_rotate_items_and_show_chosen(real: tuple[str, Flask]) -> None:
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright

    base, app = real
    papers = [{"key": k, "label": k.upper()} for k in ("nyt", "wsj", "ft")]
    reg = app.config["PLUGIN_REGISTRY"]
    real_get = reg.get
    fake = SimpleNamespace(
        manifest={"lineups": {"pin_option": "paper", "noun": "papers"}},
        server_module=SimpleNamespace(lineup_items=lambda options: papers),
    )
    reg.get = lambda pid: fake if pid == "papers" else real_get(pid)
    app.config["PAGE_STORE"].save(
        Page(
            id="news",
            name="News",
            device_ids=["tv"],
            cells=[Cell(id="n", plugin="papers", x=0, y=0, w=10, h=10, options={"paper": "nyt"})],
        )
    )
    app.config["DECK_STORE"].upsert(
        Deck(id="readers", name="Readers", device_ids=["tv"], pages=[DeckPage(page_id="news")])
    )
    app.config["DECK_STORE"].upsert(
        Deck(id="more", name="More", device_ids=["tv"], pages=[DeckPage(page_id="news")])
    )  # a dashboard in two lineups says its choice applies to both
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/readers/edit")
        page.locator('[data-expand="news"]').click()
        seg = page.locator("[data-pin-mode]")
        assert [b.inner_text() for b in seg.all()] == ["Rotate all", "Only chosen"]
        assert (
            "Applies to this dashboard in every lineup."
            in page.locator("#dashboard-sidebar").inner_text()
        )
        # The items arrive after the panel opens: wait for the chosen one.
        page.locator(".ds-pin[aria-pressed=true] .ds-item-check").first.wait_for()
        assert page.locator(".ds-pin[aria-pressed=true] .ds-item-check").count() == 1
        # The panel's wording matches the two choices, and its gear opens the dashboard editor.
        text = page.locator("#dashboard-sidebar").inner_text()
        assert "Shows the chosen one." in text or "Rotates through them." in text
        assert "One per visit" not in text
        gear = page.locator("#dashboard-sidebar .ds-name a[data-edit-dashboard]")
        assert gear.get_attribute("href") == "/pages/news"
        assert gear.get_attribute("aria-label") == "Edit dashboard News"
        page.locator('[data-pin-mode="news"][data-mode="walk"]').click()
        assert "Rotates through them." in page.locator("#dashboard-sidebar").inner_text()
        _settle(page)
        assert errors == []
        browser.close()


def _listing_widget(app: Flask, n_by_plugin: dict[str, int]) -> None:
    """Fake list-walking widgets (plugin id -> item count) whose items carry a preview."""
    from types import SimpleNamespace

    reg = app.config["PLUGIN_REGISTRY"]
    real_get = reg.get

    def fake(n: int) -> Any:
        return SimpleNamespace(
            manifest={"lineups": {"pin_option": "paper", "noun": "papers"}},
            server_module=SimpleNamespace(
                lineup_items=lambda options, n=n: [
                    {"key": f"k{i}", "label": f"Paper {i}", "thumb": f"/_img/{i}.png"}
                    for i in range(n)
                ]
            ),
        )

    fakes = {pid: fake(n) for pid, n in n_by_plugin.items()}
    reg.get = lambda pid: fakes.get(pid) or real_get(pid)


def test_items_show_the_first_eight_in_the_displays_shape_and_stack_only_when_many(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    _frame(app)
    _listing_widget(app, {"papers": 12, "oneshot": 1})
    pages, decks = app.config["PAGE_STORE"], app.config["DECK_STORE"]
    for pid, plugin, dev in (
        ("np", "papers", "frame"),
        ("nl", "papers", "tv"),
        ("one", "oneshot", "tv"),
    ):
        pages.save(
            Page(
                id=pid, name=pid.upper(), device_ids=[dev],
                cells=[Cell(id="c", plugin=plugin, x=0, y=0, w=10, h=10, options={})],
            )
        )  # fmt: skip
    decks.upsert(
        Deck(id="portrait", name="P", device_ids=["frame"], pages=[DeckPage(page_id="np")])
    )
    decks.upsert(
        Deck(
            id="land", name="L", device_ids=["tv"],
            pages=[DeckPage(page_id="nl"), DeckPage(page_id="one")],
        )
    )  # fmt: skip
    icon = str(REPO_ROOT / "static/brand/icon-192.png")
    boxes = "[...document.querySelectorAll('.dxe-strip .dxe-it-pic')].map(e => { const r = e.getBoundingClientRect(); return [r.width, r.height]; })"
    with sync_playwright() as p:
        for deck, step, portrait in (("portrait", "np", True), ("land", "nl", False)):
            browser, page, errors = _open(p, base, f"/decks/{deck}/edit")
            page.route("**/_img/**", lambda r: r.fulfill(path=icon))
            tile = page.locator(f'[data-step="{step}"]')
            # Many items: a stack with ×N.
            assert tile.locator(".lu-tile.stacked").count() == 1
            assert tile.locator(".lu-count").inner_text() == "×12"
            tile.locator(".dxe-sel").click()
            page.locator(".dxe-strip .dxe-it img").first.wait_for()
            # First eight up front, then one "+4 more" tile that opens the grid.
            assert page.locator(".dxe-strip .dxe-it").count() == 9
            assert page.locator(".dxe-more b").inner_text() == "+3"
            img = page.locator(".dxe-strip .dxe-it img").first
            assert img.get_attribute("referrerpolicy") == "no-referrer"
            assert img.get_attribute("loading") == "lazy"
            # Every box is the display's shape: tall on the portrait frame, wide on the TV.
            for w, h in page.evaluate(boxes):
                assert (h > w) is portrait, (w, h)
            page.locator("[data-grid]").click()
            page.locator(".dxe-grid-items .dxe-it").first.wait_for()
            for w, h in page.evaluate(
                "[...document.querySelectorAll('.dxe-grid-items .dxe-it-pic')].map(e => { const r = e.getBoundingClientRect(); return [r.width, r.height]; })"
            ):
                assert (h > w) is portrait, (w, h)
            _settle(page)
            if deck == "land":
                # One item: a plain tile, no stack, no badge, no arrows.
                one = page.locator('[data-step="one"]')
                assert one.locator(".lu-tile.stacked").count() == 0
                assert one.locator(".lu-count").count() == 0
                assert one.locator(".lu-items").count() == 0
            assert errors == []
            browser.close()


def test_the_item_stack_follows_the_dark_theme(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import sync_playwright

    base, app = real
    _listing_widget(app, {"papers": 5})
    app.config["PAGE_STORE"].save(
        Page(
            id="np", name="NP", device_ids=["tv"],
            cells=[Cell(id="c", plugin="papers", x=0, y=0, w=10, h=10, options={})],
        )
    )  # fmt: skip
    app.config["DECK_STORE"].upsert(
        Deck(id="d", name="D", device_ids=["tv"], pages=[DeckPage(page_id="np")])
    )
    # The cards' computed colours are oklab(L a b / alpha); L is the lightness.
    js = """() => {
        const t = document.querySelector('[data-step="np"] .lu-tile');
        const v = (el, pseudo) =>
            getComputedStyle(el, pseudo).backgroundColor.match(/[\\d.]+/g).map(Number);
        const probe = document.body.appendChild(document.createElement('i'));
        probe.style.backgroundColor = 'color-mix(in oklab, var(--t-bg) 100%, var(--t-bg))';
        const page = v(probe)[0];
        probe.remove();
        return { page, far: v(t, '::before'), near: v(t, '::after'),
                 op: [getComputedStyle(t, '::before').opacity, getComputedStyle(t, '::after').opacity] };
    }"""
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/d/edit")
        _settle(page)
        light = page.evaluate(js)
        assert min(light["far"][0], light["near"][0]) > 0.7  # paper sheets in the light theme
        page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
        dark = page.evaluate(js)
        # Dark: filled, opaque cards a step lighter than the page, the nearer one lighter still.
        assert dark["op"] == ["1", "1"], dark
        for card in (dark["far"], dark["near"]):
            assert len(card) < 4 or card[3] == 1, dark  # not transparent
            assert card[0] - dark["page"] > 0.05, dark  # distinct from the page
            assert card[0] < 0.5, dark  # still dark, not cream
        assert dark["near"][0] > dark["far"][0], dark
        assert errors == []
        browser.close()


def test_day_bar_blocks_keep_a_gap_and_a_minimum_width(real: tuple[str, Flask]) -> None:
    """A short slot before another block is a sliver of its own: at least the
    minimum width, its end where it was, a 1px gap to the next block, never
    drawn under it. On the Lineups page and in the editor (today and all days)."""
    from playwright.sync_api import sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    decks.upsert(decks.get("morning").model_copy(update={"enabled": False}))
    for did, start, end in (
        ("early", "05:50", "06:00"),
        ("day", "06:00", "12:00"),
        ("blip", "12:00", "12:02"),
    ):
        decks.upsert(
            Deck(
                id=did, name=did.title(), device_ids=["hall"], advance="timer",
                advance_trigger="cycle", advance_anchor=start, advance_end_at=end,
                advance_days_of_week=ALL_DAYS, pages=[DeckPage(page_id="weather")],
            )
        )  # fmt: skip
    # Each lineup's block on the first bar under `host`: its box, and whether
    # it is the topmost element at its own middle.
    js = """(host) => {
        const trk = document.querySelector(host + ' .lu-trk');
        const out = {};
        for (const b of trk.querySelectorAll('.lu-blk:not(.hold)')) {
            const r = b.getBoundingClientRect();
            const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            out[b.dataset.lineup] = {l: r.left, r: r.right, w: r.width, top: !!top && b.contains(top)};
        }
        return out;
    }"""

    def check(boxes: dict[str, dict[str, Any]]) -> None:
        early, day, blip = boxes["early"], boxes["day"], boxes["blip"]
        assert early["w"] >= 4 and blip["w"] >= 4, boxes
        assert early["top"] and blip["top"] and day["top"], boxes
        # The fill stops a pixel short of the next block: the 1px of track.
        assert early["r"] <= day["l"] + 0.01, boxes
        assert blip["l"] >= day["r"] - 0.01, boxes

    with sync_playwright() as p:
        for width in (1280, 700):
            browser, page, errors = _open(p, base, "/decks/day/edit", width)
            check(page.evaluate(js, ".dxe-daybar"))
            # The fill: the transparent end edge is the gap.
            gap = page.evaluate(
                "() => getComputedStyle(document.querySelector('.dxe-daybar .lu-blk[data-lineup=early]')).borderRightWidth"
            )
            assert gap == "1px"
            page.locator("[data-week-toggle]").click()
            check(page.evaluate(js, ".dxe-wk-row"))
            _settle(page)
            page.goto(base + "/decks", wait_until="load")
            check(page.evaluate(js, '[data-display="hall"]'))
            page.wait_for_timeout(300)
            assert errors == []
            browser.close()


def test_priority_says_whether_it_applies_and_min_hold_shows_when_it_does(
    real: tuple[str, Flask],
) -> None:
    """Priority sits in When it runs on every lineup with a time, as the
    dashboard's lineup form offers it (#625), and its note says whether
    another lineup on the display runs at the same time; Min hold sits under
    Timing only for a rotation that a rule or another lineup can cut short. A new equal-priority overlap is refused on Save, and the edit says so."""
    from playwright.sync_api import sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]

    def eve(start: str) -> Deck:
        return Deck(
            id="eve", name="Eve", device_ids=["tv"], advance="timer", advance_trigger="cycle",
            advance_anchor=start, advance_end_at="23:00", advance_days_of_week=ALL_DAYS,
            pages=[DeckPage(page_id="clock"), DeckPage(page_id="climate")],
        )  # fmt: skip

    nbsp = "\u202f"
    decks.upsert(eve("18:00"))
    with sync_playwright() as p:
        # A TV with no buttons, nothing overlapping, no rules: neither.
        browser, page, errors = _open(p, base, "/decks/eve/edit")
        assert page.locator("#dxe-prio-why").inner_text() == (
            "Nothing else runs at this time. "
            "Where lineups overlap, the higher priority keeps the display."
        )
        assert page.locator("#dxe-hold").count() == 0
        # Moved over Art's 6 AM push: a clash the save would refuse.
        page.locator('[data-time="start"]').fill("05:00")
        page.locator('[data-time="start"]').dispatch_event("change")
        warn = page.locator(".dxe-warn.is-err").inner_text().replace(nbsp, " ")
        assert "Clashes with Art at 6 AM (priority 0)" in warn
        assert "different priority" in warn
        page.locator("#dxe-prio").fill("-2")
        assert page.locator(".dxe-warn.is-err").count() == 0
        assert "Art wins when both are due" in page.locator("#dxe-prio-why").inner_text()
        page.locator("#dxe-prio").fill("3")
        assert "This lineup keeps the display while it runs, so Art is not sent." in (
            page.locator("#dxe-prio-why").inner_text()
        )
        _settle(page)
        browser.close()
        # An overlap it already has: Priority and Min hold, each saying why.
        decks.upsert(eve("05:00"))
        browser, page, errors = _open(p, base, "/decks/eve/edit")
        assert page.locator(".dxe-warn.is-err").count() == 0
        assert page.locator("#dxe-prio-why").inner_text().replace(nbsp, " ") == (
            "Overlaps Art at 6 AM (priority 0). When both are due together, Art goes."
        )
        # A once-a-day send doesn't wait for a minimum hold; a rotation does.
        assert page.locator("#dxe-hold").count() == 0
        decks.upsert(eve("20:00").model_copy(update={"id": "late", "name": "Late"}))
        page.goto(base + "/decks/eve/edit", wait_until="load")
        assert "They take turns; when both are due together, Late goes." in (
            page.locator("#dxe-prio-why").inner_text()
        )
        assert page.locator("#dxe-hold-why").inner_text() == (
            "Stays at least 5 min before another lineup of the same or a lower priority "
            "can replace it."
        )
        page.locator("#dxe-prio").fill("3")
        page.locator("#dxe-hold").fill("10")
        _save(page)
        saved = decks.get("eve")
        assert saved.advance_priority == 3 and saved.advance_min_hold_minutes == 10
        # A daily push: Min hold does nothing there.
        page.goto(base + "/decks/art/edit", wait_until="load")
        assert page.locator("#dxe-hold").count() == 0
        assert "Overlaps Eve" in page.locator("#dxe-prio-why").inner_text()
        _settle(page)
        decks.delete("late")
        # A rotation on a display with buttons: a press is never held back.
        page.goto(base + "/decks/morning/edit", wait_until="load")
        assert "Nothing else runs at this time" in page.locator("#dxe-prio-why").inner_text()
        assert page.locator("#dxe-hold").count() == 0
        _settle(page)
        # Nothing can cut it short, but the hold is longer than a dashboard's
        # time, which lengthens each one: shown, saying so (#632). It stays
        # while it is brought down, so the lower number is saved.
        decks.upsert(
            eve("01:00").model_copy(
                update={"id": "quick", "name": "Quick", "advance_end_at": "04:00",
                        "advance_interval_minutes": 3}
            )
        )  # fmt: skip
        page.goto(base + "/decks/quick/edit", wait_until="load")
        assert page.locator("#dxe-hold-why").inner_text().replace(nbsp, " ") == (
            "Stays at least 5 min before the next dashboard replaces it. "
            "A dashboard set for less stays up 5 min, then the next one follows."
        )
        page.locator("#dxe-hold").fill("3")
        assert page.locator("#dxe-hold-why").inner_text().replace(nbsp, " ") == (
            "Stays at least 3 min before the next dashboard replaces it."
        )
        _save(page)
        assert decks.get("quick").advance_min_hold_minutes == 3
        # An hour each, but the lineup ends first: it says so, and offers the
        # time that fits them all.
        decks.upsert(
            eve("01:00").model_copy(
                update={"id": "short", "name": "Short", "advance_end_at": "01:30",
                        "advance_interval_minutes": 60}
            )
        )  # fmt: skip
        page.goto(base + "/decks/short/edit", wait_until="load")
        assert "the lineup ends before its turn" in page.locator("#dxe-late").inner_text()
        assert page.locator(".dxe-tiles .lu-never").count() == 1
        page.locator("[data-fit]").click()
        assert page.locator("#dxe-late").count() == 0
        assert page.locator(".dxe-tiles .lu-never").count() == 0
        _save(page)
        assert decks.get("short").advance_interval_minutes == 15
        assert errors == []
        browser.close()


def test_updates_are_said_on_the_dashboard_not_in_timing(real: tuple[str, Flask]) -> None:
    """No "Fresh pictures" line: a dashboard that updates while shown says so
    on its tile and in its details; the usual "drawn when sent" is not said."""
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        text = page.locator("#dxe-sections").inner_text()
        assert "Fresh pictures" not in text and "pre-rendered" not in text
        tag = page.locator('[data-step="photos"] .dxe-step-tags .dxe-tag.time')
        assert tag.inner_text() == "30 min"
        assert tag.get_attribute("title") == "Updates every 30 min while shown"
        assert page.locator('[data-step="clock"] .dxe-step-tags .lu-ico').count() == 0
        page.locator('[data-step="photos"] .dxe-sel').click()
        assert "30 min" in page.locator(".ds-preview-meta").inner_text()
        page.locator('[data-step="clock"] .dxe-sel').click()
        detail = page.locator("#dashboard-sidebar").inner_text()
        assert "Redrawn" not in detail and "no, only when sent" in detail
        _settle(page)
        assert errors == []
        browser.close()


def test_quiet_hours_count_only_on_their_days(real: tuple[str, Flask]) -> None:
    """Quiet hours on other days than the push runs don't skip it; on some of
    its days, the warning names them."""
    from playwright.sync_api import sync_playwright

    base, app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        today = int(page.locator(".dxe-days .lu-dt.is-today").get_attribute("data-day"))
        _settle(page)
        browser.close()
        others = [d for d in ALL_DAYS if d != today]
        app.config["DEVICE_REGISTRY"].get("tv").manifest["quiet_hours"] = {
            "enabled": True, "start": "23:00", "end": "08:00", "days": others,
        }  # fmt: skip
        decks = app.config["DECK_STORE"]
        decks.upsert(decks.get("art").model_copy(update={"advance_days_of_week": [today]}))
        browser, page, errors = _open(p, base, "/decks/art/edit")
        # Today it isn't quiet at 6 AM: not skipped.
        assert "Skipped" not in page.locator("#dxe-status-lines").inner_text()
        assert "quiet hours" not in page.locator("#dxe-sections").inner_text()
        # Run it every day: skipped on the quiet ones, and only those are named.
        for d in others:
            page.locator(f'.dxe-days [data-day="{d}"]').click()
        warn = page.locator(".dxe-warn", has_text="quiet").inner_text().replace("\u202f", " ")
        assert "Skipped: 6 AM is in " in warn and "quiet hours on " in warn
        assert "Start at 8:15 AM" in warn
        _settle(page)
        assert errors == []
        browser.close()


def test_edited_timing_drops_next_until_it_is_saved(real: tuple[str, Flask]) -> None:
    """NOW and NEXT are the saved plan's: a timing edit keeps NOW and drops
    NEXT and the header's next time until Save."""
    from playwright.sync_api import sync_playwright

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        assert page.locator(".dxe-tiles .lu-pill.p-now").count() == 1
        assert page.locator(".dxe-tiles .lu-pill.p-next").count() == 1
        page.locator("[data-interval]").select_option("45")
        assert page.locator(".dxe-tiles .lu-pill.p-now").count() == 1
        assert page.locator(".dxe-tiles .lu-pill.p-next").count() == 0
        assert page.locator(".dxe-next-line").inner_text() == "New times start when you save."
        assert page.locator(".dxe-daybar .lu-nflag").count() == 0
        page.locator("[data-discard]").click()
        assert page.locator(".dxe-tiles .lu-pill.p-next").count() == 1
        _settle(page)
        assert errors == []
        browser.close()


def test_the_open_tile_is_framed_round_its_stack_in_the_accent(real: tuple[str, Flask]) -> None:
    """The open dashboard's frame goes round the tile and its stacked back
    cards (never through them), in the accent, light and dark."""
    from playwright.sync_api import sync_playwright

    base, _app = real
    js = """() => {
        const step = document.querySelector('[data-step="photos"]');
        const sel = step.querySelector('.dxe-sel').getBoundingClientRect();
        const pic = step.querySelector('.lu-thumb').getBoundingClientRect();
        const cs = getComputedStyle(step.querySelector('.dxe-sel'));
        const acc = getComputedStyle(document.getElementById('deck-editor'))
            .getPropertyValue('--lu-acc').trim();
        const probe = document.createElement('i');
        probe.style.color = acc;
        document.body.append(probe);
        const accRgb = getComputedStyle(probe).color;
        probe.remove();
        return {
            above: pic.top - sel.top, right: sel.right - pic.right,
            style: cs.outlineStyle, color: cs.outlineColor, acc: accRgb,
        };
    }"""
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        page.locator('[data-step="photos"] .dxe-sel').click()
        for theme in ("light", "dark"):
            if theme == "dark":
                page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
            box = page.evaluate(js)
            assert box["style"] == "solid" and box["color"] == box["acc"], box
            # The frame's box takes in the back cards, up and to the right.
            assert box["above"] >= 11 and box["right"] >= 11, box
        _settle(page)
        assert errors == []
        browser.close()


def test_now_and_next_pills_sit_above_the_stack_and_the_selection_outline(
    real: tuple[str, Flask], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright

    base, app = real
    reg = app.config["PLUGIN_REGISTRY"]
    real_get = reg.get
    draw = SimpleNamespace(manifest={"lineups": {"draw": True}}, server_module=SimpleNamespace())
    monkeypatch.setattr(reg, "get", lambda pid: draw if pid == "fake_draw" else real_get(pid))
    pages = app.config["PAGE_STORE"]
    for pid in ("weather", "agenda"):  # both tiles are stacks, so the stack and frame are tall
        cell = Cell(id="c", plugin="fake_draw", x=0, y=0, w=10, h=10, options={})
        pages.save(Page(id=pid, name=pid.title(), device_ids=["hall"], cells=[cell]))

    visible = """(sel) => {
        const pill = document.querySelector(sel);
        if (!pill) return "missing";
        const r = pill.getBoundingClientRect();
        for (const [x, y] of [[r.left + 1, r.top + 1], [r.right - 1, r.top + 1],
                              [r.left + 1, r.bottom - 1], [r.right - 1, r.bottom - 1]]) {
          const hit = document.elementFromPoint(x, y);
          if (!hit || !(hit === pill || pill.contains(hit))) return `covered by ${hit && hit.className}`;
        }
        return "ok";
    }"""
    with sync_playwright() as p:
        for width in (1280, 420):
            for theme in ("light", "dark"):
                browser, page, errors = _open(p, base, "/decks/morning/edit", width=width)
                page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
                for pick in (None, "now", "next"):
                    if pick:
                        page.locator(f".dxe-tiles .lu-step:has(.lu-pill.p-{pick}) .dxe-sel").click()
                        assert page.locator(".dxe-tiles .lu-step.is-open").count() == 1
                    for kind in ("now", "next"):
                        sel = f".dxe-tiles .lu-pill.p-{kind}"
                        page.locator(sel).scroll_into_view_if_needed()
                        if width > 700 or not pick:
                            assert page.evaluate(visible, sel) == "ok", (width, theme, pick, kind)
                    if width <= 700 and pick:
                        page.locator(f".ds-status .lu-pill.p-{pick}").wait_for()
                        page.keyboard.press("Escape")
                _settle(page)
                assert errors == []
                browser.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_unreadable_condition_choice_survives_save_and_reload(real, width):
    from playwright.sync_api import sync_playwright

    base, app = real
    pages = app.config["PAGE_STORE"]
    pages.save(pages.get("clock").model_copy(update={"device_ids": ["hall"]}))
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit", width=width)
        page.locator("[data-picker]").click()
        page.locator('[data-add="clock"]').click()
        picker = page.locator("#dxe-picker")
        picker.locator(".dxe-pick-cond > summary").click()
        picker.get_by_role("button", name="Add condition", exact=True).click()
        picker.locator(".cp-row input[list]").fill("sensor.example_state")
        choice = picker.get_by_label("Not met when it can't be read")
        assert not choice.is_checked()
        choice.check()
        page.locator("[data-add-confirm]").click()
        _save(page)
        step = next(
            s for s in app.config["DECK_STORE"].get("morning").pages if s.page_id == "clock"
        )
        assert step.conditions[0].if_unknown == "fail"
        page.reload()
        row = page.locator('[data-panel="clock"]')
        page.locator('[data-expand="clock"]').click()
        page.locator("[data-ds-section=conditions]").click()
        assert row.get_by_label("Not met when it can't be read").is_checked()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        browser.close()


@pytest.mark.parametrize("native_dialog", [False, True])
@pytest.mark.parametrize("width", [1280, 390])
def test_picker_adds_and_cancels_without_dialog_support(real, native_dialog, width):
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    pages = app.config["PAGE_STORE"]
    pages.save(pages.get("clock").model_copy(update={"device_ids": ["hall"]}))
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit", width=width)
        if not native_dialog:
            page.evaluate("window.HTMLDialogElement = undefined")
        requests = []
        page.on("request", lambda r: requests.append(r) if "/picker-previews" in r.url else None)
        page.locator("[data-picker]").click()
        picker = page.locator("#dxe-picker")
        expect(picker).to_be_visible()
        expect(picker.locator('[data-add="clock"]')).to_be_focused()
        page.wait_for_function("() => !!document.querySelector('#dxe-picker')")
        picker.locator('[data-add="clock"]').press("Escape")
        expect(picker).to_have_count(0)
        expect(page.locator("[data-picker]")).to_be_focused()
        assert _steps(page) == ["weather", "agenda"]
        page.locator("[data-picker]").click()
        page.locator('[data-add="clock"]').click()
        page.locator("[data-add-confirm]").click()
        expect(page.locator('[data-step="clock"]')).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert requests
        assert "clock" in requests[0].post_data_json["page_ids"]
        _save(page)
        assert app.config["DECK_STORE"].get("morning").page_ids == ["weather", "agenda", "clock"]
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1280, 390])
def test_editor_saves_an_overnight_window(real: tuple[str, Flask], width: int) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    app.config["DECK_STORE"].delete("morning")
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit", width)
        page.locator('.dxe-time [data-end="add"]').click()
        page.locator('[data-time="start"]').fill("08:30")
        page.locator('[data-time="start"]').dispatch_event("change")
        page.locator('[data-time="end"]').fill("03:59")
        page.locator('[data-time="end"]').dispatch_event("change")
        expect(page.locator("#dxe-end-err")).to_have_count(0)
        expect(page.locator("#dxe-h-when + .dxe-lead")).to_contain_text("next day")
        expect(page.locator("#dxe-daybar .lu-blk[data-edit]")).to_have_count(0)
        _save(page)
        deck = app.config["DECK_STORE"].get("art")
        assert (deck.advance_trigger, deck.advance_anchor, deck.advance_end_at) == (
            "cycle",
            "08:30",
            "03:59",
        )
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_dashboard_sidebar_switch_close_and_save(real: tuple[str, Flask], width: int) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit", width, touch=width == 390)
        first = page.locator('[data-expand="weather"]')
        second = page.locator('[data-expand="agenda"]')
        first.click()
        panel = page.locator('[data-panel="weather"]')
        expect(panel).to_have_attribute("role", "dialog" if width == 390 else "complementary")
        if width == 390:
            close = panel.locator(".ds-close")
            expect(close).to_be_focused()
            gear = panel.locator(".ds-gear")
            page.keyboard.press("Shift+Tab")
            expect(gear).to_be_focused()
            page.keyboard.press("Shift+Tab")
            expect(panel.locator("[data-push]")).to_be_focused()
            page.keyboard.press("Tab")
            expect(gear).to_be_focused()
        timing = panel.get_by_role("button", name="Timing", exact=False)
        expect(timing).to_have_attribute("aria-expanded", "true")
        timing.click()
        expect(timing).to_have_attribute("aria-expanded", "false")
        timing.click()
        panel.get_by_label("Shows for").select_option("45")
        assert decks.get("morning").pages[0].dwell_minutes is None
        if width == 1440:
            second.click()
            expect(page.locator('[data-panel="agenda"]')).to_be_visible()
            second.click()
            expect(second).to_be_focused()
            first.click()
        page.keyboard.press("Escape")
        expect(first).to_be_focused()
        expect(first).to_have_attribute("aria-expanded", "false")
        _save(page)
        assert decks.get("morning").pages[0].dwell_minutes == 45
        assert errors == []
        browser.close()


def test_dashboard_sidebar_widget_links_open_the_grid_and_canvas_widgets(
    real: tuple[str, Flask],
) -> None:
    from playwright.sync_api import expect, sync_playwright

    from app.state.panel_store import CanvasLayout, Element

    base, app = real
    pages = app.config["PAGE_STORE"]
    pages.save(
        Page(
            id="weather",
            name="Weather",
            device_ids=["hall"],
            cells=[
                Cell(id="weather2", plugin="clock_word", x=0, y=0, w=120, h=100),
                Cell(id="date2", plugin="clock_word", x=120, y=0, w=120, h=100),
            ],
        )
    )
    pages.save(
        Page(
            id="agenda",
            name="Agenda",
            device_ids=["hall"],
            layout_kind="canvas",
            canvas=CanvasLayout(
                els=[
                    Element(id="caption", kind="text", text="Caption", x=0, y=0, w=200, h=80),
                    Element(id="clock-a", widget="clock_word", x=0, y=80, w=200, h=100),
                    Element(id="clock-b", widget="clock_word", x=400, y=280, w=200, h=100),
                ]
            ),
        )
    )
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/morning/edit")
        page.locator('[data-expand="weather"]').click()
        widgets = page.locator(".ds-widgets")
        expect(widgets.locator("li")).to_have_count(2)
        widgets.locator('a[href$="?widget=date2"]').click()
        expect(
            page.locator('.ev2-step[data-step="widgets"] [data-cell-id="date2"] [data-ev2-row]')
        ).to_have_attribute("aria-expanded", "true")
        page.goto(base + "/decks/morning/edit")
        page.locator('[data-expand="agenda"]').click()
        expect(widgets.locator("li")).to_have_count(2)
        expect(widgets.locator("li").last).to_contain_text("Bottom right · 200 × 100 px")
        widgets.locator('a[href$="?widget=clock-b"]').click()
        expect(page.locator('.el.psel[data-id="clock-b"]')).to_be_visible()
        assert errors == []
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_lineups_dashboard_sidebar_saves_timing_and_conditions(
    real: tuple[str, Flask], width: int
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks", width, touch=width == 390)
        if width == 390:
            page.locator('.lu-ds[data-display="hall"] [data-collapse="hall"]').click()
        row = page.locator('.lu-row[data-lineup="morning"]')
        fold = row.locator("[data-fold]")
        if fold.get_attribute("aria-expanded") == "false":
            fold.click()
        first, second = row.locator("[data-ds-open]").first, row.locator("[data-ds-open]").last
        first.press("Enter")
        panel = page.locator('[data-panel="weather"]')
        expect(panel).to_have_attribute("role", "dialog" if width == 390 else "complementary")
        expect(panel.get_by_role("status").filter(has_text="Saved")).to_be_visible()
        with page.expect_response(
            lambda r: "/sidebar/weather" in r.url and r.request.method == "POST"
        ):
            panel.get_by_label("Shows for").select_option("45")
        expect(panel.get_by_role("status").filter(has_text="Saved")).to_be_visible()
        assert decks.get("morning").pages[0].dwell_minutes == 45
        conditions = panel.locator("[data-ds-section=conditions]")
        expect(conditions).to_have_attribute("aria-expanded", "false")
        conditions.click()
        panel.get_by_role("button", name="Add a condition for Weather").click()
        panel.get_by_text("Edit raw JSON").click()
        raw = panel.get_by_label("Conditions for Weather")
        rows = [{"source_kind": "sun", "operator": "is_day", "value": {}}]
        with page.expect_response(
            lambda r: "/sidebar/weather" in r.url and r.request.method == "POST"
        ):
            raw.fill(json.dumps(rows))
            raw.press("Tab")
        expect(panel.get_by_role("status").filter(has_text="Saved")).to_be_visible()
        assert decks.get("morning").pages[0].conditions[0].operator == "is_day"
        if width == 1440:
            second.press("Enter")
            expect(page.locator('[data-panel="agenda"]')).to_be_visible()
            second.press("Enter")
            expect(second).to_be_focused()
            first.press("Enter")
        page.keyboard.press("Escape")
        expect(first).to_be_focused()
        expect(first).to_have_attribute("aria-expanded", "false")
        assert errors == []
        browser.close()


def test_lineups_dashboard_sidebar_pins_and_unpins_a_gallery(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    pages = app.config["PAGE_STORE"]
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks")
        row = page.locator('.lu-row[data-lineup="art"]')
        fold = row.locator("[data-fold]")
        if fold.get_attribute("aria-expanded") == "false":
            fold.click()
        row.locator("[data-ds-open]").first.press("Enter")
        panel = page.locator('[data-panel="photos"]')
        gallery = panel.locator(".dxe-strip")
        expect(gallery.locator("img")).to_have_count(9)
        panel.get_by_role("button", name="Only chosen").click()
        expect(gallery.locator('[data-pin-item][aria-pressed="true"]')).to_have_count(1)
        assert pages.get("photos").cells[0].options["file"] == "IMG_000.jpg"
        gallery.get_by_role("button", name="#2 IMG_001.jpg", exact=True).click()
        lightbox = page.locator("[data-lb]")
        expect(lightbox.get_by_role("heading", name="IMG_001.jpg")).to_be_visible()
        assert pages.get("photos").cells[0].options["file"] == "IMG_000.jpg"
        page.keyboard.press("Escape")
        expect(gallery.get_by_role("button", name="#2 IMG_001.jpg", exact=True)).to_be_focused()
        gallery.get_by_role("button", name="Pin #2 IMG_001.jpg").click()
        expect(gallery.locator('[data-pin-item][data-key="IMG_001.jpg"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        assert pages.get("photos").cells[0].options["file"] == "IMG_001.jpg"
        panel.get_by_role("button", name="Rotate all").click()
        expect(panel.get_by_role("button", name="Rotate all")).to_have_attribute(
            "aria-pressed", "true"
        )
        assert pages.get("photos").cells[0].options["file"] == ""
        assert errors == []
        browser.close()


def test_lineups_dashboard_sidebar_home_duplicate_and_remove(real: tuple[str, Flask]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks")
        row = page.locator('.lu-row[data-lineup="morning"]')
        fold = row.locator("[data-fold]")
        if fold.get_attribute("aria-expanded") == "false":
            fold.click()
        row.locator("[data-ds-open]").last.press("Enter")
        panel = page.locator("#dashboard-sidebar")
        panel.get_by_role("button", name="Make home").click()
        expect(panel.locator(".ds-status")).to_contain_text("Home")
        assert decks.get("morning").home_page_id == "agenda"
        panel.get_by_role("button", name="Duplicate Agenda from preview").click()
        expect(panel.get_by_role("heading", name="Agenda copy")).to_be_visible()
        copied = decks.get("morning").page_ids[-1]
        assert decks.get("morning").page_ids == ["weather", "agenda", copied]
        panel.get_by_role("button", name="Remove", exact=True).click()
        expect(panel).to_be_hidden()
        assert decks.get("morning").page_ids == ["weather", "agenda"]
        assert app.config["PAGE_STORE"].get(copied).name == "Agenda copy"
        assert errors == []
        browser.close()


@pytest.mark.parametrize(("path", "width"), [("/decks/art/edit", 1440), ("/decks", 390)])
def test_sidebar_photo_thumbnails_open_lightbox(
    real: tuple[str, Flask], path: str, width: int
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, _ = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, path, width, touch=width == 390)
        if path == "/decks":
            page.locator('.lu-ds[data-display="tv"] [data-collapse="tv"]').click()
            row = page.locator('.lu-row[data-lineup="art"]')
            fold = row.locator("[data-fold]")
            if fold.get_attribute("aria-expanded") == "false":
                fold.click()
            row.locator("[data-ds-open]").first.press("Enter")
        else:
            page.locator('[data-expand="photos"]').click()

        panel = page.locator('[data-panel="photos"]')
        lightbox = page.locator("[data-lb]")
        for scope, name in (
            (".dxe-strip", "#2 IMG_001.jpg"),
            (".dxe-grid-items", "#3 IMG_002.jpg"),
        ):
            if scope == ".dxe-grid-items":
                panel.locator("[data-grid]").click()
            thumb = panel.locator(scope).get_by_role("button", name=name, exact=True)
            thumb.click()
            expect(lightbox.get_by_role("heading", name=name.split(" ", 1)[1])).to_be_visible(
                timeout=2000
            )
            expect(lightbox.locator("img")).to_have_attribute(
                "src", re.compile(r"/IMG_00[12]\.jpg\?[^#]*w=1600")
            )
            page.keyboard.press("Escape")
            expect(lightbox).to_have_count(0)
            expect(panel).to_be_visible()
            expect(thumb).to_be_focused()
        assert errors == []
        browser.close()


def test_a_priority_lineup_flags_what_never_shows_and_stages_the_fix(
    real: tuple[str, Flask], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A priority lineup where Photos (no conditions) sits above a night
    window: the night one is flagged, the save bar counts it, and the fix
    stages the reorder for Save lineup like a drag."""
    import datetime as dt

    from playwright.sync_api import sync_playwright

    import app.scheduler_conditions as sc

    class _Noon(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return cls(2026, 10, 28, 12, 0, tzinfo=tz)

    monkeypatch.setattr(sc, "datetime", _Noon)
    base, app = real
    app.config["PAGE_STORE"].save(Page(id="night", name="Night", device_ids=["tv"]))

    def ha(entity: str, unknown: str) -> dict[str, Any]:
        return {
            "source_kind": "ha_entity",
            "source_id": entity,
            "operator": "==",
            "value": "printing",
            "if_unknown": unknown,
        }

    night = {
        "source_kind": "time_window",
        "operator": "in",
        "value": {"start_local": "23:00", "end_local": "03:00", "days_of_week": []},
    }
    app.config["DECK_STORE"].upsert(
        Deck(
            id="door", name="Door Frame", device_ids=["tv"],
            pages=[
                DeckPage.model_validate({"page_id": "clock", "conditions": [ha("sensor.printer_a", "fail")]}),
                DeckPage.model_validate({"page_id": "climate", "conditions": [ha("sensor.printer_b", "pass")]}),
                DeckPage(page_id="photos"),
                DeckPage.model_validate({"page_id": "night", "conditions": [night]}),
            ],
            advance="timer", advance_interval_minutes=30, advance_mode="priority",
            advance_anchor="00:00", advance_days_of_week=ALL_DAYS,
        )
    )  # fmt: skip
    why = "Photos (3rd) has no conditions, so it always wins first."
    state = "#dxe-save-state"
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/door/edit")
        night_tile = page.locator('[data-step="night"]')
        assert "is-never" in night_tile.get_attribute("class")
        assert night_tile.get_attribute("title") == why
        assert night_tile.locator(".lu-never").inner_text() == "Never shows"
        assert page.locator('[data-step="photos"] .lu-cond.fb').inner_text() == "Fallback"
        assert page.locator(state).inner_text() == "All changes saved · 1 dashboard can never show"
        # While it runs as saved, each one says why it is not on screen.
        conds = [
            page.locator(f'[data-step="{i}"] .lu-cond').inner_text()
            for i in ("clock", "climate", "photos", "night")
        ]
        assert conds[0] == "Skipped: Printer a is not printing"
        assert conds[1] == "Only while Printer b is printing"
        assert conds[2] == "Fallback"
        assert conds[3] == "Skipped: outside 11 PM–3 AM"
        assert (
            page.locator('[data-step="photos"] .lu-cond')
            .get_attribute("title")
            .startswith("Waiting: Climate is ahead of it. ")
        )
        # The sidebar says why, with the fix beside it; the fix is staged.
        page.locator('[data-expand="night"]').click()
        notice = page.locator("#dashboard-sidebar .ds-reach")
        assert notice.inner_text().startswith("Never shows. " + why)
        notice.get_by_role("button", name="Move above Photos").click()
        assert _steps(page) == ["clock", "climate", "night", "photos"]
        assert page.locator(".lu-never, .is-never").count() == 0
        assert page.locator("#dashboard-sidebar .ds-reach").count() == 0
        assert page.locator(state).inner_text() == "Unsaved changes"
        assert page.locator('[data-step="photos"] .lu-cond.fb').inner_text() == "Fallback"
        _save(page)
        assert errors == []
        browser.close()
    assert [pg.page_id for pg in app.config["DECK_STORE"].get("door").pages] == [
        "clock",
        "climate",
        "night",
        "photos",
    ]


def test_the_editors_reachability_rule_matches_the_servers(real: tuple[str, Flask]) -> None:
    """R.alwaysPasses (the editor's unsaved order) and app.lineup_reach (the
    Lineups page) answer every case the same."""
    from playwright.sync_api import sync_playwright

    from app.lineup_reach import always_passes
    from tests.test_lineup_reach import CASES

    base, _app = real
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        got = page.evaluate(
            "cases => cases.map(([c, s, e, d]) => TesseraeLineupsRender.alwaysPasses(c, s, e, d))",
            [[c, s, e, d] for c, s, e, d, _want in CASES],
        )
        assert got == [always_passes(c, s, e, d) for c, s, e, d, _want in CASES]
        assert got == [want for *_, want in CASES]
        _settle(page)
        assert errors == []
        browser.close()


def _one_picker(page: Any) -> None:
    """Exactly one built condition picker in the sidebar: one row list, one
    action bar, one raw JSON disclosure."""
    counts = page.evaluate(
        """() => {
            const panel = document.getElementById('dashboard-sidebar');
            return ['[data-condition-picker]', '.cp-rows', '.cp-actions', '.cp-advanced']
                .map((s) => panel.querySelectorAll(s).length);
        }"""
    )
    assert counts == [1, 1, 1, 1], counts


def test_editing_a_condition_keeps_one_picker(real: tuple[str, Flask]) -> None:
    """Every edit path in the sidebar's picker (a time, a day, Add condition,
    remove, raw JSON) redraws the sidebar; the picker must not be built again
    on top of itself."""
    from playwright.sync_api import sync_playwright

    base, app = real
    decks = app.config["DECK_STORE"]
    art = decks.get("art")
    window = {
        "source_kind": "time_window",
        "operator": "in",
        "value": {"start_local": "00:00", "end_local": "06:00", "days_of_week": []},
    }
    decks.upsert(
        art.model_copy(
            update={
                "pages": [
                    DeckPage.model_validate({"page_id": "photos", "conditions": [window]}),
                    *art.pages[1:],
                ]
            }
        )
    )
    with sync_playwright() as p:
        browser, page, errors = _open(p, base, "/decks/art/edit")
        page.locator('[data-expand="photos"]').click()
        page.locator("[data-ds-section=conditions]").click()
        picker = page.locator('[data-panel="photos"] [data-condition-picker]')
        start = picker.locator(".cp-row input[type=time]").first
        for value in ("23:00", "22:00", "21:00"):
            start.fill(value)
            page.wait_for_timeout(50)
            _one_picker(page)
            assert start.input_value() == value
        focused = (
            "() => document.activeElement === document.querySelector("
            "'#dashboard-sidebar .cp-row input[type=time]')"
        )
        assert page.evaluate(focused)
        # Typed, as a person would: every segment fires a change and a redraw.
        start.press("Home")
        page.keyboard.type("1130P")
        _one_picker(page)
        assert start.input_value() == "23:30"
        assert page.evaluate(focused)
        start.fill("21:00")
        picker.locator(".dow-chip").first.click()
        _one_picker(page)
        picker.get_by_role("button", name="Add condition").click()
        _one_picker(page)
        assert picker.locator(".cp-row").count() == 2
        picker.get_by_role("button", name="Remove condition").last.click()
        _one_picker(page)
        assert picker.locator(".cp-row").count() == 1
        picker.locator("summary").click()
        raw = picker.locator("textarea")
        rows = json.loads(raw.input_value())
        rows[0]["value"]["end_local"] = "07:00"
        raw.fill(json.dumps(rows))
        raw.dispatch_event("change")
        _one_picker(page)
        assert picker.locator(".cp-row input[type=time]").last.input_value() == "07:00"
        assert page.locator("#dxe-save-state").inner_text() == "Unsaved changes"
        _save(page)
        assert errors == []
        browser.close()
    photos = next(pg for pg in decks.get("art").pages if pg.page_id == "photos")
    assert [c.value for c in photos.conditions] == [
        {"start_local": "21:00", "end_local": "07:00", "days_of_week": [0]}
    ]
