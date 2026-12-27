"""A room built directly from the editor's Home Assistant library."""

from typing import Any

import pytest

from app import native_lint, native_routes
from tests.test_native_inspector_browser import _open, _saved
from tests.test_native_inspector_browser import live as live
from tests.test_native_routes import app as app
from tests.test_native_share_browser import _HAS_CHROMIUM

pytestmark = pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")


class House:
    @staticmethod
    def get_states() -> list[dict[str, Any]]:
        return [
            {"entity_id": eid, "state": state, "attributes": {"friendly_name": name, **attrs}}
            for eid, name, state, attrs in (
                (
                    "light.kitchen",
                    "Kitchen",
                    "on",
                    {"supported_color_modes": ["brightness"], "brightness": 91},
                ),
                ("light.porch", "Porch", "off", {"supported_color_modes": ["onoff"]}),
                ("sensor.power", "Power", "42", {"unit_of_measurement": "W"}),
                ("switch.fan", "Desk fan", "off", {}),
                (
                    "input_number.target",
                    "Target",
                    "18",
                    {"min": 16, "max": 27, "step": 0.5, "unit_of_measurement": "°C"},
                ),
                ("lock.front", "Front door", "unavailable", {}),
                ("media_player.lounge", "Speaker", "idle", {}),
            )
        ]

    @classmethod
    def get_state(cls, key: str) -> dict[str, Any]:
        return next(i for i in cls.get_states() if i["entity_id"] == key)


def test_direct_draft_and_home_assistant_bindings(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    with sync_playwright() as p:
        page = _open(p, base)
        page.set_default_timeout(5000)
        loc = page.locator
        expect(loc("[data-ne-look]")).to_have_value("studio")
        # Drag across the call to action on an empty page, then undo and use it.
        loc('.ne-catalog-row[title="light.porch"]').drag_to(loc("[data-ne-blank-add]"), force=True)
        expect(loc(".ne-node")).to_have_count(1)
        loc("[data-ne-undo]").click()
        loc("[data-ne-blank-add]").click()
        loc('.ne-ha-row[title="light.kitchen"]').click()
        expect(loc(".ne-node")).to_have_count(1)
        expect(loc(".ne-catalog-row")).to_have_count(7)
        page.wait_for_timeout(500)
        scene = _saved(page, client)
        assert not native_lint.scene_warnings(scene)
        tile = scene["pages"][0]["root"]["children"][0]
        assert tile["action_level"] and tile["hold_auto"]
        box = loc(".ne-node").bounding_box()
        assert box
        loc("label:has([data-ne-try])").click()
        page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.4)
        page.mouse.down()
        page.wait_for_timeout(750)
        page.mouse.up()
        expect(loc("[data-ne-canvas]")).to_have_attribute("data-details", "Kitchen")
        page.keyboard.press("Escape")
        expect(loc("[data-ne-canvas]")).to_have_attribute("data-details", "")
        loc("label:has([data-ne-try])").click()
        page.on("dialog", lambda d: d.accept())
        loc('.ne-catalog-row[title="light.porch"]').drag_to(loc(".ne-node"))
        expect(loc(".ne-entity").first).to_contain_text("light.porch")
        scene = _saved(page, client)
        tile = scene["pages"][0]["root"]["children"][0]
        assert tile["label"] == "Porch" and "action_level" not in tile
        assert len(scene["pages"]) == 2 and tile["hold_auto"]
        assert scene["pages"][1]["modal"]
        assert not any("level" in k for k in scene["actions"])
        assert all(v.get("entity_id") == "light.porch" for v in scene["actions"].values())
        assert scene["actions"][tile["action"]]["entity_id"] == "light.porch"
        loc("[data-ne-undo]").click()
        loc(".ne-node").click()
        page.get_by_text("Stop using Home Assistant", exact=True).click()
        scene = _saved(page, client)
        tile = scene["pages"][0]["root"]["children"][0]
        assert "hold" not in tile and len(scene["pages"]) == 1
        assert not native_lint.scene_warnings(scene)
        loc('.ne-catalog-row[title="sensor.power"]').drag_to(loc(".ne-node"))
        loc('.ne-catalog-row[title="input_number.target"]').drag_to(loc(".ne-cell").last)
        loc('.ne-catalog-row[title="lock.front"]').click()
        scene = _saved(page, client)
        power, number, door = scene["pages"][0]["root"]["children"]
        assert power["type"] == "value" and "action" not in power
        assert number["at"] == [3, 1]
        assert [number[k] for k in ("min", "max", "step")] == [16, 27, 0.5]
        assert door["type"] == "state" and "action" not in door
        loc("[data-ne-title]").click()
        page.keyboard.press("Backspace")
        page.keyboard.press("Escape")
        expect(loc(".ne-node")).to_have_count(3)
        # An idle player still needs a binding for the next track's artwork.
        loc('.ne-catalog-row[title="media_player.lounge"]').click()
        scene = _saved(page, client)
        player = scene["pages"][0]["root"]["children"][-1]
        assert scene["sources"][player["art"]] == {"picture": {"ha": "media_player.lounge"}}
        page.context.browser.close()


def test_editor_is_reachable_at_phone_tablet_and_laptop_sizes(live: tuple[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, _ = live
    with sync_playwright() as p:
        page = _open(p, base)
        for width in (1440, 1280, 1024, 820, 390):
            page.set_viewport_size({"width": width, "height": 844})
            save = page.locator("[data-ne-save]")
            expect(save).to_be_in_viewport(ratio=1)
            if width <= 900:
                page.locator('[data-ne-tab="element"]').click()
                expect(page.locator("[data-ne-inspector]")).to_be_visible()
                page.locator('[data-ne-tab="layers"]').click()
                expect(page.locator("[data-ne-add-open]")).to_be_visible()
        page.context.browser.close()


def test_multi_select_room_and_failed_save_keep_the_draft(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    with sync_playwright() as p:
        page = _open(p, base)
        page.set_default_timeout(5000)
        loc = page.locator
        loc(".ne-page-add").click()
        loc('[data-ne-dialog-list] button[title="Room controls"]').click()
        loc('.ne-ha-row[title="light.porch"]').click()
        loc("[data-ne-ha-search]").fill("fan")
        loc('.ne-ha-row[title="switch.fan"]').click()
        loc("[data-ne-ha-apply]").click()
        expect(loc(".ne-node")).to_have_count(2)
        page.route(
            "**/scene.json?*",
            lambda route: route.fulfill(status=413, json={"error": "Draft too big"}),
        )
        loc("[data-ne-save]").click()
        expect(loc("[data-ne-status]")).to_have_text("Draft too big")
        expect(loc("[data-ne-dirty]")).to_be_visible()
        page.unroute("**/scene.json?*")
        scene = _saved(page, client)
        assert [n["entity"] for n in scene["pages"][1]["root"]["children"]] == [
            "light.porch",
            "switch.fan",
        ]
        expect(loc("[data-ne-dirty]")).to_be_hidden()
        page.context.browser.close()
