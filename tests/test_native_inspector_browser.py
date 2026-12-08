"""The control panel editor's inspector in a live Chromium: a part is shown or
hidden by something in the house, built as a sentence and taken away again;
the preview is shown as if the rule were met or not, without telling the
house; the server's warnings are listed, pick the part they name and fix the
plain ones in a click; and the preview's clock is paused and played."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import native_routes
from tests.test_native_routes import _register
from tests.test_native_routes import app as app
from tests.test_native_share_browser import _EXE, _HAS_CHROMIUM

pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")

# Where to put pictures of the editor, when asked for (a folder).
_SHOTS = os.environ.get("TESSERAE_INSPECTOR_SHOTS") or ""

_STATES = {
    "media_player.lounge": ("playing", "Lounge speaker"),
    "light.kitchen": ("on", "Kitchen"),
    "person.sam": ("home", "Sam"),
}


class _Ha:
    """A Home Assistant with a speaker that is playing."""

    @staticmethod
    def get_states() -> list[dict[str, Any]]:
        return [
            {"entity_id": eid, "state": state, "attributes": {"friendly_name": name}}
            for eid, (state, name) in _STATES.items()
        ]

    @staticmethod
    def get_state(entity_id: str) -> dict[str, Any] | None:
        got = _STATES.get(entity_id)
        if got is None:
            return None
        return {"entity_id": entity_id, "state": got[0], "attributes": {"friendly_name": got[1]}}


# A dark page with a red panel on its left half, and the second page a
# misspelt colour could point at.
SCENE: dict[str, Any] = {
    "scene": 0,
    "pad": 0,
    "pages": [
        {
            "id": "main",
            "title": "Main",
            "root": {
                "type": "box",
                "fill": "#000000",
                "children": [
                    {
                        "type": "box",
                        "x": 0,
                        "y": 0,
                        "w": "50%",
                        "h": "100%",
                        "fill": "#FF0000",
                    },
                ],
            },
        },
    ],
    "data": {},
    "sources": {},
    "actions": {},
}


@pytest.fixture
def live(app: Flask, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Any]]:
    from werkzeug.serving import make_server

    monkeypatch.setattr(native_routes, "_ha_module", lambda _app: _Ha)
    client = app.test_client()
    _register(app, client)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", client
    finally:
        server.shutdown()
        thread.join(timeout=10)


def _put(client: Any, scene: dict[str, Any]) -> None:
    assert client.put("/devices/native/sticky/scene.json", json=scene).status_code == 200


def _open(p: Any, base: str) -> Any:
    browser = p.chromium.launch(executable_path=_EXE)
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    page.goto(base + "/login")
    page.fill('input[type="password"]', "abcdefgh")
    page.keyboard.press("Enter")
    page.wait_for_load_state("networkidle")
    page.goto(f"{base}/devices/native/sticky")
    page.wait_for_function("document.querySelector('[data-ne-device]')?.textContent")
    page.wait_for_function("document.querySelector('[data-ne-overlay]')?.clientWidth > 0")
    # Drawn on a lit glass, in colour, where things move.
    page.locator("[data-ne-glass]").select_option("0")
    page.wait_for_timeout(800)
    return page


def _saved(page: Any, client: Any) -> dict[str, Any]:
    page.locator("[data-ne-save]").click()
    page.wait_for_timeout(600)
    got: dict[str, Any] = json.loads(client.get("/devices/native/sticky/scene.json").data)
    return got


def _shot(page: Any, name: str, what: Any = None) -> None:
    if _SHOTS:
        Path(_SHOTS).mkdir(parents=True, exist_ok=True)
        (what or page).screenshot(path=str(Path(_SHOTS) / name))


def _pixel(page: Any, fx: float, fy: float) -> list[int]:
    """The preview's colour at a fraction of its width and height."""
    got: list[int] = page.evaluate(
        """([fx, fy]) => {
            const c = document.querySelector('[data-ne-canvas]');
            const d = c.getContext('2d').getImageData(
                Math.floor(c.width * fx), Math.floor(c.height * fy), 1, 1).data;
            return [d[0], d[1], d[2]];
        }""",
        [fx, fy],
    )
    return got


def _red(rgb: list[int]) -> bool:
    return rgb[0] > 180 and rgb[1] < 80 and rgb[2] < 80


def _rule(page: Any) -> Any:
    """The red panel picked, and its Show when built: when the speaker is playing."""
    page.locator(".ne-layer-main").first.click()
    inspector = page.locator("[data-ne-inspector]")
    how = inspector.locator(".ne-when-how")
    how.select_option("show")
    page.locator(".ne-ha-row[title='media_player.lounge']").click()
    return inspector


def test_show_when_media_is_playing_and_always_takes_it_away(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    _put(client, SCENE)
    with sync_playwright() as p:
        page = _open(p, base)
        inspector = _rule(page)

        # It reads as a sentence, and its heading says it in a word.
        expect(inspector.locator(".ne-when-what")).to_contain_text("Lounge speaker")
        expect(inspector.locator(".ne-when-is")).to_have_value("s:playing")
        expect(
            inspector.locator(".isec", has=page.locator(".ne-when")).locator(".isec-note")
        ).to_have_text("when Lounge speaker is playing")
        # The speaker's own states are on offer.
        options = inspector.locator(".ne-when-is option").all_text_contents()
        assert "is paused" in options and "is on" in options
        # The layers mark the part that has a rule.
        expect(page.locator(".ne-layer [data-mark=when]")).to_have_count(1)
        _shot(page, "show-when.png", page.locator("#panels-right"))

        saved = _saved(page, client)
        part = saved["pages"][0]["root"]["children"][0]
        assert part["when"] == "when_1"
        assert part["is"] == "playing"
        assert "unless" not in part
        assert saved["sources"]["when_1"] == {"ha": "media_player.lounge"}

        # Hide when keeps the thing and the value, the other way round.
        inspector.locator(".ne-when-how").select_option("hide")
        saved = _saved(page, client)
        part = saved["pages"][0]["root"]["children"][0]
        assert part["unless"] == "when_1" and part["is"] == "playing" and "when" not in part

        # Always takes the rule and its source away.
        inspector.locator(".ne-when-how").select_option("always")
        saved = _saved(page, client)
        part = saved["pages"][0]["root"]["children"][0]
        for key in ("when", "unless", "is"):
            assert key not in part
        assert "when_1" not in saved["sources"]
        expect(page.locator(".ne-layer [data-mark=when]")).to_have_count(0)
        page.context.browser.close()


def test_the_preview_is_shown_as_if_met_or_not_without_telling_the_house(
    live: tuple[str, Any],
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    _put(client, SCENE)
    with sync_playwright() as p:
        page = _open(p, base)
        told: list[str] = []
        page.on(
            "request",
            lambda r: told.append(r.url) if r.method != "GET" and "/values" in r.url else None,
        )
        inspector = _rule(page)
        asif = inspector.locator(".ne-when-asif")
        # The speaker is playing: the panel is there.
        page.wait_for_timeout(1200)
        assert _red(_pixel(page, 0.25, 0.5))

        asif.get_by_role("button", name="Not met", exact=True).click()
        page.wait_for_timeout(600)
        assert not _red(_pixel(page, 0.25, 0.5))
        expect(asif.locator("[aria-pressed=true]")).to_have_text("Not met")
        _shot(page, "preview-as-if.png")

        # A round of the house's values later it is still as asked.
        page.wait_for_timeout(3500)
        assert not _red(_pixel(page, 0.25, 0.5))

        asif.get_by_role("button", name="Met", exact=True).click()
        page.wait_for_timeout(600)
        assert _red(_pixel(page, 0.25, 0.5))

        # Hidden when: met hides it.
        inspector.locator(".ne-when-how").select_option("hide")
        page.wait_for_timeout(300)
        inspector.locator(".ne-when-asif").get_by_role("button", name="Met", exact=True).click()
        page.wait_for_timeout(600)
        assert not _red(_pixel(page, 0.25, 0.5))

        # Back to the house's own value: playing, so hidden still.
        inspector.locator(".ne-when-asif").get_by_role("button", name="As it is").click()
        page.wait_for_timeout(1500)
        assert not _red(_pixel(page, 0.25, 0.5))
        assert told == []
        page.context.browser.close()


def test_a_warning_is_listed_picks_its_part_and_is_fixed_in_a_click(
    live: tuple[str, Any],
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    scene = json.loads(json.dumps(SCENE))
    scene["pages"][0]["root"]["children"].append(
        {"type": "text", "x": 420, "y": 40, "w": 300, "h": 40, "text": "Hello", "colour": "#FFFFFF"}
    )
    _put(client, scene)
    with sync_playwright() as p:
        page = _open(p, base)
        count = page.locator("[data-ne-warnings]")
        expect(count).to_be_visible()
        expect(count).to_have_text("1")

        # The list says what and where; a click picks the part.
        count.click()
        rows = page.locator("[data-ne-warnings-list] .ne-warn")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text('unknown key "colour"')
        expect(rows.first).to_contain_text("Main › Text · Hello")
        _shot(page, "warnings.png", page.locator("[data-ne-warnings-dialog]"))
        rows.first.locator(".ne-warn-main").click()
        expect(page.locator("[data-ne-warnings-dialog]")).not_to_be_visible()
        expect(page.locator(".ne-layer[aria-current=true] .ne-layer-main")).to_have_text(
            "Text · Hello"
        )
        # Marked on the part, in the layers and in the inspector.
        expect(page.locator(".ne-layer[aria-current=true] [data-mark=warning]")).to_have_count(1)
        mine = page.locator("[data-ne-inspector] .ne-warns .ne-warn")
        expect(mine).to_have_count(1)

        # The fix, in a click.
        mine.locator(".ne-warn-fix", has_text="color").click()
        expect(count).to_be_hidden(timeout=5000)
        saved = _saved(page, client)
        text = saved["pages"][0]["root"]["children"][1]
        assert text["color"] == "#FFFFFF" and "colour" not in text
        page.context.browser.close()


def test_play_runs_the_clock_and_pause_holds_it(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    scene = json.loads(json.dumps(SCENE))
    scene["pages"][0]["root"]["children"][0]["blink"] = {"period": 600, "on": 300}
    _put(client, scene)
    with sync_playwright() as p:
        page = _open(p, base)
        play = page.locator("[data-ne-play]")

        def samples() -> set[bool]:
            seen = set()
            for _ in range(10):
                seen.add(_red(_pixel(page, 0.25, 0.5)))
                page.wait_for_timeout(110)
            return seen

        # Playing, as the editor always has: the panel blinks.
        expect(play).to_have_attribute("aria-pressed", "true")
        assert samples() == {True, False}

        # Paused, it holds still.
        play.click()
        expect(play).to_have_attribute("aria-pressed", "false")
        page.wait_for_timeout(1500)
        assert len(samples()) == 1

        # Played again, it moves again.
        play.click()
        assert samples() == {True, False}

        # Nothing moves on paper: there is nothing to play.
        page.locator("[data-ne-glass]").select_option("1")
        page.wait_for_timeout(500)
        expect(play).to_be_disabled()
        page.context.browser.close()


def test_an_icon_and_a_page_that_are_not_there_are_fixed_in_a_click(
    live: tuple[str, Any],
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    scene: dict[str, Any] = {
        "scene": 0,
        "pages": [
            {
                "id": "home",
                "title": "Home",
                "root": {
                    "type": "grid",
                    "cols": 2,
                    "rows": 2,
                    "children": [
                        {
                            "type": "value",
                            "id": "n1",
                            "at": [0, 0],
                            "label": "Temp",
                            "icon": "thermometr",
                            "bind": "n1",
                            "opens": "lights",
                        }
                    ],
                },
            },
            {"id": "lighting", "title": "Lighting", "root": {"type": "box", "children": []}},
        ],
        "data": {"n1": 3},
        "sources": {},
        "actions": {},
    }
    _put(client, scene)
    with sync_playwright() as p:
        page = _open(p, base)
        count = page.locator("[data-ne-warnings]")
        expect(count).to_have_text("2")
        count.click()
        page.locator("[data-ne-warnings-list] .ne-warn-fix", has_text="thermometer").click()
        expect(count).to_have_text("1")
        count.click()
        page.locator("[data-ne-warnings-list] .ne-warn-fix", has_text="Choose a page").click()
        page.locator("[data-ne-dialog-list] button", has_text="Lighting").click()
        expect(count).to_be_hidden(timeout=5000)
        tile = _saved(page, client)["pages"][0]["root"]["children"][0]
        assert tile["icon"] == "thermometer" and tile["opens"] == "lighting"
        page.context.browser.close()
