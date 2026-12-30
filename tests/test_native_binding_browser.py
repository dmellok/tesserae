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
        expect(loc("[data-ne-theme]")).to_have_value("=dark")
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


def test_display_profiles_keep_bindings_and_select_a_suitable_new_grid(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        loc('.ne-catalog-row[title="light.kitchen"]').click()
        original = _saved(page, client)
        screen = loc("[data-ne-glass]")
        profiles = {
            "esp32_32e_cyd": (320, 240, 0),
            "elecrow_crowpanel_70": (800, 480, 0),
            "elecrow_crowpanel_advance_70": (800, 480, 0),
            "guition_esp32s3_4848s040": (480, 480, 0),
            "guition_jc8012p4a1": (1280, 800, 0),
            "guition_jc8012p4a1_v1": (1280, 800, 0),
            "seeed_reterminal_d1001": (1280, 800, 0),
            "seeed_reterminal_e1003": (1872, 1404, 4),
            "seeed_reterminal_sticky": (800, 480, 1),
            "sticky_bw": (800, 480, 2),
            "waveshare_esp32s3_touch_lcd_4": (480, 480, 0),
        }
        for board, (w, h, kind) in profiles.items():
            screen.select_option(board)
            assert screen.locator("option:checked").get_attribute("data-kind") == str(kind)
            expect(screen).to_have_attribute("title", screen.locator("option:checked").inner_text())
            expect(loc("[data-ne-dims]")).to_have_text(f"{w}×{h}")
            expect(loc("[data-ne-canvas]")).to_have_attribute("data-paper", str(int(kind != 0)))
            expect(loc("[data-ne-dirty]")).to_be_hidden()
        loc(".ne-page-add").click()
        loc('[data-ne-dialog-list] button[title="Blank page"]').click()
        expect(loc(".ne-cell")).to_have_count(4)
        loc("[data-ne-undo]").click()
        screen.select_option("0")
        expect(loc("[data-ne-dims]")).to_have_text("800×480")
        assert _saved(page, client) == original
        page.context.browser.close()


class Areas(House):
    @staticmethod
    def render_template(template: str, timeout: int) -> str:
        if "device_entities" in template:
            return '{"devices":[["dev1","Desk outlet",["switch.fan","sensor.power"]]]}'
        assert "area_entities" in template
        return '[["Kitchen", ["light.kitchen", "sensor.power", "switch.fan"]]]'

    @staticmethod
    def get_states() -> list[dict[str, Any]]:
        states = House.get_states()
        states[0].update(state="off")
        states[0]["attributes"].update(
            brightness=None,
            supported_color_modes=["color_temp", "hs"],
            min_color_temp_kelvin=2200,
            max_color_temp_kelvin=6500,
        )
        return states


def test_area_build_and_independent_copies(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: Areas)
    with sync_playwright() as p:
        page = _open(p, base)
        page.set_default_timeout(5000)
        loc = page.locator
        loc("[data-ne-area]").select_option("Kitchen")
        expect(loc(".ne-catalog-row")).to_have_count(3)
        loc("[data-ne-find]").fill("power")
        expect(loc("[data-ne-build-room]")).to_have_text("Create page · 1 tile")
        loc("[data-ne-find]").fill("")
        loc("[data-ne-build-room]").click()
        expect(loc(".ne-node")).to_have_count(3)
        expect(loc("[data-ne-insp-title]")).to_have_text("Kitchen")
        loc("[data-ne-duplicate]").click()
        expect(loc("[data-ne-insp-title]")).to_have_text("Kitchen copy")
        loc("[data-ne-undo]").click()
        expect(loc("[data-ne-insp-title]")).to_have_text("Kitchen")
        loc("[data-ne-redo]").click()
        expect(loc("[data-ne-insp-title]")).to_have_text("Kitchen copy")
        loc(".ne-node").first.click()
        page.keyboard.press("Control+d")
        expect(loc(".ne-node")).to_have_count(4)
        loc("[data-ne-area]").select_option("")
        page.on("dialog", lambda dialog: dialog.accept())
        loc('.ne-catalog-row[title="light.porch"]').drag_to(loc(".ne-node").last)
        expect(loc(".ne-entity").first).to_contain_text("light.porch")
        scene = _saved(page, client)
        pages = [p for p in scene["pages"] if not p.get("modal")]
        # The generated room replaces only the untouched, unsaved starting page.
        assert len(pages) == 2
        original, copy = [p["root"]["children"] for p in pages]
        lights = [original[0], copy[0], copy[-1]]
        assert len({n["id"] for n in lights}) == 3
        assert len({n["hold"]["opens"] for n in lights}) == 3
        for n, eid in zip(lights, ["light.kitchen", "light.kitchen", "light.porch"], strict=True):
            assert scene["sources"][n["bind"]]["ha"] == eid
            assert scene["actions"][n["action"]]["entity_id"] == eid
            assert ("action_level" in n) == (eid == "light.kitchen")
            if eid == "light.kitchen":
                for suffix in (".warmth", ".hue"):
                    assert scene["actions"][n["hold"]["opens"] + suffix]["entity_id"] == eid
        assert not native_lint.scene_warnings(scene)
        page.context.browser.close()


def test_preview_state_recovery_and_cancelled_swap(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    class Changing(House):
        power = "unavailable"
        offline = False

        @staticmethod
        def render_template(template: str, timeout: int) -> str:
            raise PermissionError("No area access")

        @classmethod
        def get_states(cls) -> list[dict[str, Any]]:
            if cls.offline:
                raise ConnectionError
            states = super().get_states()
            states[2]["state"] = cls.power
            return states

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: Changing)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        expect(loc("[data-ne-area]")).to_be_hidden()
        loc('.ne-catalog-row[title="sensor.power"]').click()
        loc('.ne-catalog-row[title="light.kitchen"]').click()
        first = loc(".ne-node").first
        expect(first).to_have_attribute("data-availability", "Unavailable")
        scene = _saved(page, client)
        Changing.power = "126"
        expect(loc('.ne-catalog-row[title="sensor.power"]')).to_contain_text("126 W", timeout=7000)
        expect(loc(".ne-node[data-availability]")).to_have_count(0)
        Changing.offline = True
        loc("[data-ne-refresh-entities]").click()
        expect(first).to_have_attribute("data-availability", "Offline")
        Changing.offline = False
        loc("[data-ne-refresh-entities]").click()
        expect(loc(".ne-node[data-availability]")).to_have_count(0)
        first.press("Enter")
        expect(first).to_have_attribute("data-sel", "1")
        expect(loc("[data-ne-find]")).to_be_visible()
        first.hover()
        page.mouse.down()
        target = loc(".ne-node").last.bounding_box()
        assert target
        page.mouse.move(target["x"] + 30, target["y"] + 30)
        expect(loc(".ne-ghost canvas")).to_have_count(2)
        page.keyboard.press("Escape")
        page.mouse.up()
        expect(loc(".ne-ghost")).to_have_count(0)
        expect(loc("[data-ne-dirty]")).to_be_hidden()
        assert _saved(page, client)["pages"][0] == scene["pages"][0]
        page.context.browser.close()


def test_device_browse_diagnostics_and_full_preview(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    class Devices(Areas):
        @staticmethod
        def render_template(template: str, timeout: int) -> str:
            if "device_entities" in template:
                return '{"devices":[["dev1","Desk outlet",["switch.fan","sensor.power"]]], "hidden":["sensor.power"]}'
            return Areas.render_template(template, timeout)

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: Devices)
    with sync_playwright() as p:
        page = _open(p, base)
        page.set_default_timeout(5000)
        loc = page.locator
        loc("[data-ne-area]").select_option("device:dev1")
        expect(loc(".ne-catalog-row")).to_have_count(1)
        expect(loc("[data-ne-build-room]")).to_have_text("Create page · 1 tile")
        loc("[data-ne-find]").fill("sensor.power")
        expect(loc(".ne-catalog-row")).to_contain_text("Power")
        loc("[data-ne-find]").fill("")
        loc("[data-ne-show-extra]").check()
        expect(loc(".ne-catalog-row")).to_have_count(2)
        loc("[data-ne-show-extra]").uncheck()
        loc("[data-ne-build-room]").click()
        expect(loc(".ne-node")).to_have_count(1)
        loc(".ne-node").click()
        page.wait_for_timeout(400)
        loc("[data-ne-expand]").click()
        expect(loc("[data-ne-focus]")).to_be_visible()
        page.wait_for_function(
            'document.elementFromPoint(innerWidth/2, innerHeight/2).matches("[data-ne-canvas]")'
        )
        box = loc("[data-ne-canvas]").bounding_box()
        assert box
        page.mouse.move(box["x"] + box["width"] * 0.12, box["y"] + box["height"] * 0.25)
        page.mouse.down()
        page.wait_for_timeout(850)
        page.mouse.up()
        expect(loc("[data-ne-canvas]")).to_have_attribute("data-details", "Desk fan")
        loc("[data-ne-exit]").click()
        expect(loc("[data-ne-focus]")).to_be_hidden()
        expect(loc('.ne-node[data-sel="1"]')).to_have_count(1)
        scene = _saved(page, client)
        assert scene["pages"][0]["title"] == "Desk outlet"
        assert scene["pages"][0]["root"]["children"][0]["entity"] == "switch.fan"
        page.context.browser.close()


def test_resize_moves_neighbour_and_delete_fills_gap(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    with sync_playwright() as p:
        page = _open(p, base)
        page.set_default_timeout(5000)
        loc = page.locator
        for key in ("light.kitchen", "light.porch", "switch.fan"):
            loc(f'.ne-catalog-row[title="{key}"]').click()
        loc("[data-ne-setup-open]").click()
        expect(loc("[data-ne-flow]")).to_be_checked()
        loc("[data-ne-spacing]").select_option("8")
        first = loc(".ne-node").first
        first.click()
        next_box = loc(".ne-node").nth(1).bounding_box()
        assert next_box
        first.locator('[data-edge="r"]').hover()
        page.mouse.down()
        page.mouse.move(next_box["x"] + 30, next_box["y"] + 30)
        expect(loc(".ne-reflow")).to_have_count(1)
        page.mouse.up()
        scene = _saved(page, client)
        grid = scene["pages"][0]["root"]
        assert grid["gap"] == 8
        lamp, porch, fan = grid["children"]
        assert lamp["span"] == [2, 1] and fan["at"] == [2, 0] and porch["at"] == [3, 0]
        assert porch["type"] == "toggle"
        assert scene["actions"][porch["action"]]["entity_id"] == "light.porch"
        first.press("Enter")
        page.keyboard.press("Delete")
        expect(loc(".ne-node")).to_have_count(2)
        packed = _saved(page, client)["pages"][0]["root"]["children"]
        assert {n["entity"]: n["at"] for n in packed} == {
            "switch.fan": [0, 0],
            "light.porch": [1, 0],
        }
        loc("[data-ne-undo]").click()
        expect(loc(".ne-node")).to_have_count(3)
        page.context.browser.close()


def test_build_home_groups_meters_and_undoes_once(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    class Home(Areas):
        @staticmethod
        def render_template(template: str, timeout: int) -> str:
            if "device_entities" in template:
                return Areas.render_template(template, timeout)
            return '[["Kitchen",["light.kitchen","switch.fan","sensor.power"]],["Porch",["light.porch","light.kitchen","lock.front"]]]'

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: Home)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        home = loc("[data-ne-build-home]")
        expect(home).to_have_text("Build home · 2 rooms")
        home.click()
        expect(loc(".ne-node")).to_have_count(2)
        loc("[data-ne-undo]").click()
        expect(loc(".ne-node")).to_have_count(0)
        expect(loc(".ne-page:not(.ne-page-add)")).to_have_count(1)
        loc("[data-ne-redo]").click()
        expect(loc(".ne-node")).to_have_count(2)
        loc(".ne-node").last.click()
        expect(loc("[data-ne-inspector]")).to_contain_text("sensor.power")
        scene = _saved(page, client)
        pages = [item for item in scene["pages"] if not item.get("modal")]
        assert [item["title"] for item in pages] == ["Kitchen", "Porch"]
        assert [tile["entity"] for item in pages for tile in item["root"]["children"]] == [
            "light.kitchen",
            "switch.fan",
            "light.porch",
        ]
        plug = pages[0]["root"]["children"][1]
        detail = next(item for item in scene["pages"] if item["id"] == plug["hold"]["opens"])
        meter = detail["root"]["children"][1]
        assert scene["sources"][meter["bind"]]["ha"] == "sensor.power"
        assert "action" not in meter
        assert not native_lint.scene_warnings(scene)
        page.context.browser.close()


def test_grid_clipboard_and_context_actions(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: Areas)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        nodes = loc(".ne-node")
        for eid in ("switch.fan", "light.kitchen"):
            loc(f'.ne-catalog-row[title="{eid}"]').click()
        nodes.first.click()
        nodes.nth(1).click(modifiers=["Shift"])
        expect(loc('.ne-node[data-sel="1"]')).to_have_count(2)
        nodes.first.click(button="right")
        loc('[aria-label="Copy selection"]').click()
        loc(".ne-page-add").click()
        loc('[data-ne-dialog-list] button[title="Blank page"]').click()
        page.keyboard.press("Control+v")
        expect(nodes).to_have_count(2)
        page.keyboard.press("Control+a")
        page.keyboard.press("Delete")
        expect(nodes).to_have_count(0)
        page.keyboard.press("Control+z")
        expect(nodes).to_have_count(2)
        scene = _saved(page, client)
        original, copy = [
            item["root"]["children"] for item in scene["pages"] if not item.get("modal")
        ]
        for a, b in zip(original, copy, strict=True):
            assert a["entity"] == b["entity"]
            for key in ("id", "bind", "action", "hold"):
                assert a[key] != b[key]
            assert scene["actions"][b["action"]]["entity_id"] == a["entity"]
        assert not native_lint.scene_warnings(scene)
        page.context.browser.close()


def test_repair_unavailable_tile_requires_confirmation(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    class Broken(House):
        @classmethod
        def get_states(cls) -> list[dict[str, Any]]:
            return [
                *super().get_states(),
                {
                    "entity_id": "lock.front_new",
                    "state": "locked",
                    "attributes": {"friendly_name": "New front door"},
                },
            ]

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: Broken)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        loc('.ne-catalog-row[title="lock.front"]').click()
        repair = loc('[data-ne-inspector] button[title="lock.front_new"]')
        page.once("dialog", lambda dialog: dialog.dismiss())
        repair.click()
        expect(loc(".ne-node")).to_have_attribute("data-availability", "Unavailable")
        page.once("dialog", lambda dialog: dialog.accept())
        repair.click()
        expect(loc(".ne-node[data-availability]")).to_have_count(0)
        scene = _saved(page, client)
        assert scene["pages"][0]["root"]["children"][0]["entity"] == "lock.front_new"
        page.context.browser.close()


def _drag_over_screen(page: Any, source: Any, x: float, y: float) -> None:
    source.hover()
    page.mouse.down()
    box = page.locator("[data-ne-overlay]").bounding_box()
    assert box
    left, top = box["x"] + x * box["width"], box["y"] + y * box["height"]
    page.mouse.move(left - 8, top, steps=8)
    page.mouse.move(left, top, steps=2)
    page.locator(".ne-layout-preview").wait_for(timeout=4000)


def test_drag_room_preview_cancel_and_fit(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    class Lounge(Areas):
        @staticmethod
        def render_template(template: str, timeout: int) -> str:
            if "device_entities" in template:
                return "{}"
            return '[["Lounge", ["light.kitchen","switch.fan","light.porch","sensor.power","media_player.lounge"]]]'

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: Lounge)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        loc("[data-ne-area]").select_option("Lounge")
        button = loc("[data-ne-build-room]")
        _drag_over_screen(page, button, 0.55, 0.4)
        expect(loc("[data-ne-drop-hint]")).to_contain_text("5 tiles")
        expect(loc("[data-ne-dirty]")).to_be_hidden()
        page.mouse.move(2, 2, steps=4)
        page.mouse.up()
        expect(loc(".ne-layout-preview")).to_have_count(0)
        expect(loc(".ne-node")).to_have_count(0)
        _drag_over_screen(page, button, 0.4, 0.35)
        page.mouse.up()
        expect(loc(".ne-node")).to_have_count(5)
        scene = _saved(page, client)
        original = scene["pages"][0]["root"]["children"]
        assert scene["pages"][0]["title"] == "Lounge"
        assert next(n for n in original if n["entity"] == "light.kitchen")["span"] == [2, 1]
        loc("[data-ne-glass]").select_option("esp32_32e_cyd")
        expect(loc("[data-ne-dims]")).to_have_text("320×240")
        expect(loc("[data-ne-dirty]")).to_be_hidden()
        loc("[data-ne-setup-open]").click()
        loc("[data-ne-fit-page]").click()
        expect(loc("[data-ne-page]")).to_have_count(2)
        fitted = _saved(page, client)
        pages = [item for item in fitted["pages"] if not item.get("modal")]
        assert len(pages) == 2
        assert all(item["root"]["cols"] <= 2 and item["root"]["rows"] <= 2 for item in pages)

        def bindings(tiles):
            return {n["id"]: (n["entity"], n.get("action"), n["hold"]["opens"]) for n in tiles}

        assert bindings(original) == bindings(
            [n for item in pages for n in item["root"]["children"]]
        )
        assert not native_lint.scene_warnings(fitted)
        loc("[data-ne-undo]").click()
        expect(loc("[data-ne-page]")).to_have_count(1)
        assert _saved(page, client)["pages"][0] == scene["pages"][0]
        page.context.browser.close()


def test_wide_drop_snaps_and_moves_neighbours(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        for key in ["light.porch", "switch.fan", "sensor.power"]:
            loc(f'.ne-catalog-row[title="{key}"]').click()
        original = _saved(page, client)
        player = loc('.ne-catalog-row[title="media_player.lounge"]')
        _drag_over_screen(page, player, 0.89, 0.25)
        expect(loc("[data-ne-drop-hint]")).to_contain_text("Move neighbours")
        expect(loc("[data-ne-dirty]")).to_be_hidden()
        page.mouse.up()
        expect(loc(".ne-node")).to_have_count(4)
        scene = _saved(page, client)
        porch, fan, meter, media = scene["pages"][0]["root"]["children"]
        assert media["at"] == [2, 0] and media["span"] == [2, 1]
        assert meter["at"] == [0, 1]
        assert porch["at"] == [0, 0] and fan["at"] == [1, 0]
        assert not native_lint.scene_warnings(scene)
        loc("[data-ne-undo]").click()
        expect(loc(".ne-node")).to_have_count(3)
        page.once("dialog", lambda d: d.dismiss())
        _drag_over_screen(page, player, 0.15, 0.25)
        expect(loc("[data-ne-drop-hint]")).to_contain_text("Replace")
        page.mouse.up()
        assert _saved(page, client)["pages"][0] == original["pages"][0]
        page.once("dialog", lambda d: d.accept())
        _drag_over_screen(page, player, 0.15, 0.25)
        page.mouse.up()
        rebound = _saved(page, client)
        first, second, third = rebound["pages"][0]["root"]["children"]
        assert first["type"] == "media" and first["span"] == [2, 1]
        assert rebound["actions"][first["action"]]["entity_id"] == "media_player.lounge"
        assert second["at"] == [3, 0] and third["at"] == [2, 0]
        assert not native_lint.scene_warnings(rebound)
        page.context.browser.close()


def test_moving_into_a_wider_control_respects_auto_arrange(
    live: tuple[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    monkeypatch.setattr(native_routes, "_ha_module", lambda _: House)
    with sync_playwright() as p:
        page = _open(p, base)
        loc = page.locator
        for key in ["media_player.lounge", "switch.fan"]:
            loc(f'.ne-catalog-row[title="{key}"]').click()
        original = _saved(page, client)
        loc("[data-ne-setup-open]").click()
        flow = loc("[data-ne-flow]")
        flow.uncheck()

        def move():
            first = loc(".ne-node").first.bounding_box()
            assert first
            loc(".ne-node").last.hover()
            page.mouse.down()
            page.mouse.move(
                first["x"] + first["width"] * 0.2, first["y"] + first["height"] * 0.4, steps=6
            )

        move()
        expect(loc(".ne-ghost").first).to_have_attribute("data-bad", "1")
        page.mouse.up()
        expect(loc("[data-ne-dirty]")).to_be_hidden()
        flow.check()
        move()
        expect(loc(".ne-layout-preview")).to_be_visible()
        page.mouse.up()
        moved = _saved(page, client)
        player, fan = moved["pages"][0]["root"]["children"]
        assert player["at"] == [1, 0] and fan["at"] == [0, 0]
        assert moved["actions"] == original["actions"]
        page.context.browser.close()
