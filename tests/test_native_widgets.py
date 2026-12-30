"""A widget ships only scene nodes. Its readings stay behind the source boundary."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from PIL import Image

from app import native_lint, native_pictures, native_routes, native_widgets, plugin_loader
from app.main import REPO_ROOT
from tests.test_native_inspector_browser import _open, _put, _saved
from tests.test_native_inspector_browser import live as live
from tests.test_native_routes import _register
from tests.test_native_routes import app as app
from tests.test_native_share_browser import _HAS_CHROMIUM


def _plugin(folder: Path) -> dict[str, Any]:
    folder.mkdir()
    face = {
        "type": "box",
        "fill": "card",
        "radius": 22,
        "children": [
            {"type": "text", "text": "Wind", "x": 20, "y": 18, "font_size": 22},
            {"type": "text", "bind": "speed", "x": 20, "y": 54, "font_size": 42, "unit": " km/h"},
        ],
    }
    (folder / "card.json").write_text(json.dumps(face))
    (folder / "page.json").write_text(
        json.dumps({"type": "box", "children": [{**face, "anchor": "center", "w": 320, "h": 160}]})
    )
    (folder / "client.js").write_text("")
    return {
        "tesserae_compat": "1.x",
        "name": "Wind",
        "version": "1.0.0",
        "kind": "widget",
        "supports": {"sizes": ["md"]},
        "native": {
            "fields": {"speed": {"field": "now.kph", "convert": {"round": 0}, "bytes": 12}},
            "faces": [
                {"kind": k, "file": k + ".json", "min": size, "glass": ["lcd", "ink4", "ink6"]}
                for k, size in [("card", [190, 120]), ("page", [320, 200])]
            ],
        },
    }


def _scan(tmp_path: Path, manifest: dict[str, Any]) -> plugin_loader.PluginRegistry:
    (tmp_path / "fixtures/wind/plugin.json").write_text(json.dumps(manifest))
    return plugin_loader.discover(
        tmp_path / "fixtures",
        schema_path=REPO_ROOT / "schema/plugin.schema.json",
        data_root=tmp_path / "data",
    )


@pytest.fixture
def wind(app: Flask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    (tmp_path / "fixtures").mkdir(exist_ok=True)
    registry = _scan(tmp_path, _plugin(tmp_path / "fixtures/wind"))
    assert not registry.errors
    app.config["PLUGIN_REGISTRY"].plugins["wind"] = registry.get("wind")
    monkeypatch.setattr(
        native_pictures, "widget_probe", lambda *_: ({"now": {"kph": 23.7}}, "live", None)
    )
    return registry.get("wind")


def test_discovery_and_mcp(app: Flask, wind: Any) -> None:
    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True, "native_screens": True})
    faces = client.get("/devices/native/sticky/tesserae.json").json["native"]
    assert [x["kind"] for x in faces] == ["card", "page"]
    assert faces[0]["sources"]["face_nw_speed"]["widget"] == "wind"
    assert client.get("/api/mcp/native/guide").json["native"][0]["widget"] == "wind"
    assert client.get("/api/mcp/widgets/wind/options").json["native"] == wind.native_faces
    app.config["PLUGIN_REGISTRY"].set_disabled("wind", True)
    assert not client.get("/devices/native/sticky/tesserae.json").json["native"]


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        ({"type": "text", "bind": "outside"}, "outside"),
        ({"type": "text", "bind": "_sys"}, "undeclared"),
        ({"type": "text", "colour": "red"}, "colour"),
        ({"type": "box", "do": {"set": "outside"}}, "display"),
        (
            {
                "type": "each",
                "bind": "reports",
                "item": {"type": "box", "turn": {"bind": "$.unknown"}},
            },
            "undeclared",
        ),
        (
            {
                "type": "each",
                "bind": "reports",
                "place": {"x": "$.no", "y": 10},
                "item": {"type": "box"},
            },
            "undeclared",
        ),
    ],
)
def test_bad_face_is_not_offered(tmp_path: Path, bad: dict[str, Any], reason: str) -> None:
    (tmp_path / "fixtures").mkdir()
    folder = tmp_path / "fixtures/wind"
    manifest = _plugin(folder)
    manifest["native"]["fields"]["reports"] = {
        "field": "items",
        "rows": {"angle": {"field": "bearing"}},
    }
    (folder / "card.json").write_text(json.dumps({"type": "box", "children": [bad]}))
    registry = _scan(tmp_path, manifest)
    assert reason in str(registry.errors)
    assert not native_widgets.library(registry.widgets())


def test_bounds_and_files(tmp_path: Path) -> None:
    (tmp_path / "fixtures").mkdir()
    folder = tmp_path / "fixtures/wind"
    block = _plugin(folder)["native"]
    block["ask"] = ["feed"]
    option = {"name": "feed", "label": "Feed", "type": "string"}
    with pytest.raises(ValueError, match="public"):
        native_widgets.load(folder, "wind", block, [{**option, "secret": True}])
    assert native_widgets.load(folder, "wind", block, [option])[0]["ask"] == {"feed": "Feed"}
    del block["ask"]
    block["fields"]["other"] = {"field": "big", "bytes": 3584}
    with pytest.raises(ValueError, match="limit"):
        native_widgets.load(folder, "wind", block)
    del block["fields"]["other"]
    (folder / "outside.json").symlink_to(tmp_path / "outside.json")
    block["faces"][0]["file"] = "outside.json"
    with pytest.raises(ValueError, match="local"):
        native_widgets.load(folder, "wind", block)


def test_native_readings_obey_utf8_limit_and_ignore_fallback_samples(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = {"widget": "wind", "field": "name", "native_bytes": 6}
    assert native_pictures.widget_value({"name": "éé"}, source) == "éé"
    assert native_pictures.widget_value({"name": "ééé"}, source) is None
    monkeypatch.setattr(
        native_pictures, "widget_probe", lambda *_: ({"name": "wind"}, "sample", None)
    )
    assert native_routes._source_value(app, None, source) == (True, None)


def test_small_readings_and_picture(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(buf, format="PNG")
    photo = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    data = {"reports": [{"degrees": 42, "photo": "x" * 180000}], "pic": photo}
    calls = []

    def probe(*_: Any) -> Any:
        calls.append(1)
        return data, "live", None

    monkeypatch.setattr(native_pictures, "widget_probe", probe)
    sources = native_widgets._sources(
        "wind",
        {
            "fields": {
                "marks": {"field": "reports", "rows": {"angle": {"field": "degrees"}}},
                "large": {"field": "reports[0].photo"},
                "raw": {"field": "reports"},
                "pic": {"field": "pic", "picture": True},
                "wrong": {"field": "pic", "bytes": 512},
            }
        },
    )
    values = native_routes.resolve_values(
        app, type("Screen", (), {"id": "test"})(), {"sources": sources}
    )
    assert values["marks"] == [{"angle": 42}]
    assert values["large"] is values["raw"] is values["wrong"] is None
    assert values["pic"].startswith("u") and len(json.dumps(values)) < 150
    assert native_pictures.picture_bytes(app, sources["pic"], 32, 32, 0)
    assert calls == [1]


@pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")
@pytest.mark.parametrize("glass", ["0", "4"])
def test_library_card_and_page(live: tuple[str, Any], wind: Any, glass: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    # A fresh empty panel opens Home Assistant when the fixture's entities
    # arrive. Start on a saved grid so Layers stays open, as in the graph test.
    grid = {"type": "grid", "cols": 2, "rows": 2, "children": []}
    _put(client, {"scene": 0, "pages": [{"id": "home", "root": grid}]})
    with sync_playwright() as pw:
        page = _open(pw, base)
        page.set_default_timeout(5000)
        if glass == "4":
            # Existing ink4 manifests remain available on a 16-grey panel.
            page.locator("[data-ne-glass]").select_option(glass)
            expect(page.locator("canvas[data-paper='1']").first).to_be_visible()
        tabs = page.locator("[data-ne-tabs]")
        for mode in ("Card", "New page"):
            expect(tabs).to_have_attribute("data-tab", "layers")
            page.locator("[data-ne-add-open]").click()
            page.locator("[data-ne-native-add]").click()
            choices = page.locator("[data-ne-dialog-list] button").filter(has_text="Wind")
            choices.filter(has_text=mode).click()
            expect(tabs).to_have_attribute("data-tab", "layers")
        scene = _saved(page, client)
        assert not native_lint.scene_warnings(scene)
        card = scene["pages"][0]["root"]["children"][0]
        whole = scene["pages"][1]["root"]
        assert card["id"] != whole["id"]
        assert card["children"][1]["bind"] == card["id"] + "_nw_speed"
        assert len(scene["sources"]) == 2
        assert all(s["field"] == "now.kph" for s in scene["sources"].values())
        assert whole["children"][0]["children"][1]["bind"] == whole["id"] + "_nw_speed"
        page.context.browser.close()


def test_cutout_ground_and_paper(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.native_matte import cutout

    striped = Image.new("RGB", (96, 96), "red")
    striped.paste("blue", (0, 0, 48, 96))
    assert cutout(striped).getchannel("A").getbbox() is None
    raw = Image.new("RGB", (96, 96), "#F1E7D9")
    raw.paste("#223355", (15, 30, 81, 66))
    raw.paste("white", (26, 38, 70, 58))
    cut = cutout(raw)
    assert cut.getpixel((0, 0))[3] == 0
    assert cut.getpixel((cut.width // 2, cut.height // 2)) == (255, 255, 255, 255)
    buf = io.BytesIO()
    cut.save(buf, "PNG")
    monkeypatch.setattr(native_pictures, "_source_png", lambda *_: buf.getvalue())
    source = {"picture": {"widget": "demo", "field": "pic", "over": "parchment"}}
    for inks, expected in [(0, b"\x7b\xf7"), (4, b"\xff"), (6, b"\xff\xff")]:
        pixels = native_pictures.picture_bytes(app, source, 96, 96, inks)
        assert pixels and pixels.startswith(expected * 96)
    source["picture"]["over"] = "black"
    for inks in (0, 4, 6):
        pixels = native_pictures.picture_bytes(app, source, 96, 96, inks)
        assert pixels and not any(pixels[:96])


def test_ranked_pictures_and_identity(tmp_path: Path) -> None:
    folder = tmp_path / "wind"
    block = _plugin(folder)["native"]
    block["fields"].update(
        reports={"field": "reports", "rows": {"name": "title"}},
        portrait={"field": "reports[1].src", "picture": True, "over": "black"},
    )
    each = {
        "type": "each",
        "bind": "reports",
        "place": {"by": "$.name", "fade": 800, "x": [24, 48], "y": 80},
        "item": {"type": "text", "bind": "$.name", "tabular": True},
        "following": [{"type": "image", "bind": "portrait", "frame": False}],
    }

    def load() -> Any:
        (folder / "card.json").write_text(json.dumps({"type": "box", "children": [each]}))
        return native_widgets.load(folder, "wind", block)[0]["root"]["children"][0]

    picture = load()["following"][0]
    assert picture["bind"] == "face_nw_portrait" and picture["cutout"] == "black"
    layout: dict[str, Any] = {"max": 1, "x": [50], "y": [40], "items": [each["following"][0]]}
    each["layouts"] = [layout]
    block["faces"][0]["variant"] = "Black"
    assert load()["layouts"][0]["items"][0] == picture
    layout["x"] = []
    with pytest.raises(ValueError, match="one number"):
        load()
    layout["x"] = [50]
    layout["items"] = [{"type": "text", "bind": "$.unknown"}]
    with pytest.raises(ValueError, match="undeclared"):
        load()
    layout["items"] = [each["item"]]
    each["place"]["by"] = "$.undeclared"
    with pytest.raises(ValueError, match="undeclared"):
        load()


def test_small_cutout_and_six_ink_colour() -> None:
    from app.quantizer import WAVESHARE_E6_PALETTE

    raw = Image.new("RGBA", (44, 24))
    raw.paste("#f8790e", (2, 2, 42, 22))
    buf = io.BytesIO()
    raw.save(buf, "PNG")
    for dark, ground in [(True, "#000000"), (False, "#FFFFFF")]:
        png = native_pictures.placed(buf.getvalue(), 120, 100, over=ground, tint=None, enlarge=True)
        image = Image.open(io.BytesIO(png))
        # The 40 by 20 subject can gain at most two pixels in width.
        assert image.getpixel((38, 50)) == image.getpixel((0, 0))
        assert image.getpixel((40, 50)) != image.getpixel((0, 0))
        result = Image.open(io.BytesIO(native_pictures._six_ink_plate(png, dark=dark)))
        assert result.getpixel((0, 0)) == image.getpixel((0, 0))
        colours = {rgb for _, rgb in result.getcolors() or []}
        assert {(255, 0, 0), (255, 255, 0)} <= colours <= set(WAVESHARE_E6_PALETTE)


def test_native_wide_profile_fills_the_hero_only() -> None:
    from PIL import ImageChops

    profile = Image.new("RGBA", (580, 176))
    profile.paste("red", (2, 2, 578, 174))
    buf = io.BytesIO()
    profile.save(buf, "PNG")
    for w, h, expected in [(752, 260, 752), (640, 200, 604), (752, 752, 604)]:
        result = Image.open(
            io.BytesIO(
                native_pictures.placed(
                    buf.getvalue(), w, h, over="#000000", tint=None, enlarge=True
                )
            )
        )
        bounds = ImageChops.difference(result, Image.new("RGB", result.size)).getbbox()
        assert bounds and bounds[2] - bounds[0] == expected


def test_library_saved_grid_starts_on_layers(app: Flask, wind: Any) -> None:
    client = app.test_client()
    _register(app, client)
    assert b'data-fresh="1"' in client.get("/devices/native/sticky").data
    _put(
        client,
        {
            "scene": 0,
            "pages": [
                {"id": "home", "root": {"type": "grid", "cols": 2, "rows": 2, "children": []}}
            ],
        },
    )
    html = client.get("/devices/native/sticky").data
    assert b'data-fresh="0"' in html
    assert b'data-ne-tabs data-tab="layers"' in html


def test_native_editor_and_mcp_keep_manifest_variant_order(app: Flask, wind: Any) -> None:
    client = app.test_client()
    _register(app, client)
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True, "native_screens": True})
    wind.native_faces = [
        dict(face, variant=look) for look in ("Cream", "Black") for face in wind.native_faces
    ]
    for url in (
        "/devices/native/sticky/tesserae.json",
        "/api/mcp/native/guide",
        "/api/mcp/widgets/wind/options",
    ):
        faces = client.get(url).json["native"]
        for kind in ("page", "card"):
            assert [f["variant"] for f in faces if f["kind"] == kind] == ["Cream", "Black"]


def test_ink6_neutral_feathers_next_to_colour() -> None:
    image = Image.new("RGB", (80, 48), "white")
    image.paste("#ff630a", (0, 4, 22, 44))
    image.paste("#8a7563", (22, 4, 65, 44))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    out = Image.open(io.BytesIO(native_pictures._six_ink_plate(buf.getvalue(), dark=False)))
    neutral = out.crop((22, 4, 65, 44)).getcolors()
    assert {rgb for _, rgb in neutral or []} == {(0, 0, 0), (255, 255, 255)}
    assert out.crop((65, 0, 80, 48)).getcolors() == [(15 * 48, (255, 255, 255))]
    assert (255, 0, 0) in {rgb for _, rgb in out.crop((0, 4, 22, 44)).getcolors() or []}


def test_face_controls_only_expose_supported_public_options(tmp_path: Path) -> None:
    folder = tmp_path / "wind"
    block = _plugin(folder)["native"]
    block["options"] = {"_face_settings": {"location": True, "distance": False}, "fixed": 5}
    place = {"name": "location", "type": "location_search", "label": "Place"}
    distance = {"name": "distance", "type": "number", "label": "Range", "min": 2, "max": 80}
    face = native_widgets.load(folder, "wind", block, [place, distance])[0]
    assert face["settings"] == [{**place, "required": True}, {**distance, "required": False}]
    assert face["sources"]["face_nw_speed"]["options"] == {"fixed": 5}
    for bad in ({"secret": True}, {"type": "map"}, {"name": "unknown"}):
        with pytest.raises(ValueError, match="public option"):
            native_widgets.load(folder, "wind", block, [place, {**distance, **bad}])
    block["options"] = {"token": "never"}
    with pytest.raises(ValueError, match="secrets"):
        native_widgets.load(folder, "wind", block, [{"name": "token", "secret": True}])


@pytest.mark.skipif(not _HAS_CHROMIUM, reason="Playwright Chromium not installed")
def test_face_setup_edit_look_and_undo(live: tuple[str, Any], wind: Any) -> None:
    from playwright.sync_api import expect, sync_playwright

    base, client = live
    grid = {"type": "grid", "cols": 2, "rows": 2, "children": []}
    _put(client, {"scene": 0, "pages": [{"id": "home", "root": grid}]})
    face = wind.native_faces[0]
    settings = [
        {"name": "location", "label": "Place", "type": "location_search", "required": True},
        {
            "name": "distance",
            "type": "number",
            "label": "Range",
            "min": 1,
            "max": 80,
            "default": 20,
        },
    ]
    face["sources"]["face_nw_art"] = {
        "picture": {"widget": "wind", "field": "image", "options": {}, "native_every": 300}
    }
    wind.native_faces = [
        dict(
            face,
            settings=settings,
            variant=look,
            file=look + ".json",
            glass=glass,
            root={**face["root"], "fill": colour},
        )
        for look, colour, glass in [
            ("Cream", "#ffffff", ["lcd", "ink4"]),
            ("Black", "#000000", ["lcd"]),
        ]
    ]
    with sync_playwright() as pw:
        page = _open(pw, base)
        page.set_default_timeout(6000)
        page.locator("[data-ne-add-open]").click()
        page.locator("[data-ne-native-add]").click()
        page.locator("[data-ne-dialog-list] button").filter(has_text="Cream").click()
        dialog = page.locator("[data-ne-face-dialog]")
        dialog.locator("[data-ne-face-submit]").click()
        expect(dialog).to_be_visible()
        place = dialog.locator("[name=location]")
        place.fill("12.25, 34.5")
        place.press("Enter")
        dialog.locator("[data-ne-face-submit]").click()
        panel = page.locator(".ne-face-panel")
        expect(panel.locator(".ne-reading")).to_have_text("Live data")
        distance = panel.locator("[name=distance]")
        distance.fill("50")
        distance.press("Tab")
        panel.locator("[name=look]").select_option(label="Black")
        expect(distance).to_have_value("50")
        scene = _saved(page, client)
        assert scene["pages"][0]["root"]["children"][0]["fill"] == "#000000"
        assert len(scene["sources"]) == 2
        for source in scene["sources"].values():
            opts = source.get("picture", source)["options"]
            assert opts["distance"] == 50 and opts["location"]["latitude"] == 12.25
            assert source["native_face"] == "Black.json"
        page.locator("[data-ne-undo]").click()
        old = _saved(page, client)
        assert old["pages"][0]["root"]["children"][0]["fill"] == "#ffffff"
        assert all(
            source.get("picture", source)["options"]["distance"] == 50
            for source in old["sources"].values()
        )
        page.context.browser.close()
