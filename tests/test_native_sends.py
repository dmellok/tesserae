"""Manual sends while a Sticky runs its own control panel and a keep-fresh lineup."""

import io
from unittest.mock import patch

import pytest
from flask import Flask
from PIL import Image

from app import native_routes
from app.lineup_authoring import build_lineup
from app.state.page_store import Page
from tests.test_native_routes import SCENE
from tests.test_native_routes import app as app
from tests.test_rest_touch import _register_kind


def _picture(colour: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 480), colour).save(buf, "PNG")
    return buf.getvalue()


def _setup(app: Flask):
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    token = _register_kind(app, client, "desk", "seeed_reterminal_sticky")
    device = app.config["DEVICE_REGISTRY"].get("desk")
    for name in ("usual", "guest"):
        app.config["PAGE_STORE"].save(Page(id=name, name=name, device_ids=["desk"]))
    app.config["DECK_STORE"].upsert(
        build_lineup(
            intent="interval",
            lineup_id="fresh",
            name="Fresh",
            page_ids=["usual"],
            device_ids=["desk"],
            interval_minutes=30,
        )
    )
    assert client.put("/devices/native/desk/scene.json", json=SCENE).status_code == 200
    native_routes.set_device_enabled(device, True)
    return client, device, {"Authorization": f"Bearer {token}"}


NATIVE = "/api/v1/device/desk/native/"


@pytest.mark.parametrize("route", ["dashboard", "page", "pages"])
def test_dashboard_replaces_a_photo_only_until_dismissed(app: Flask, route: str):
    client, device, auth = _setup(app)
    saved = native_routes.load_scene(device)
    client.post(
        "/send/file",
        data={"image": (io.BytesIO(_picture("white")), "photo.png"), "device_id": "desk"},
    )
    old = client.get(NATIVE + "scene", headers=auth).get_json()["alerts"][-1]
    form = {
        "device_id": "desk",
        "hold_minutes": "30",
        "page_ids" if route == "pages" else "page_id": "guest",
    }
    with patch("app.push.capture_composed", return_value=(_picture("black"), [])):
        assert client.post("/send/" + route, data=form).status_code == 302
    held = app.config["DEVICE_ROTATION_STATE_STORE"].get("desk").live_sent_hold()
    assert held.page_id == "guest" and held.minutes == 30
    assert "shown" not in native_routes._state(device)["sent"]
    # A delayed tap on the photo must not close the dashboard that replaced it.
    client.post(NATIVE + "action", headers=auth, json={"id": old["action"]})
    scene = client.get(NATIVE + "scene", headers=auth).get_json()
    alert = scene["alerts"][-1]
    assert alert["for"] == 1800 and alert["is"] != old["is"]
    pixels = client.get(NATIVE + "image/_sent?w=800&h=480&inks=4", headers=auth)
    assert pixels.data == bytes(800 * 480)
    client.post(NATIVE + "action", headers=auth, json={"id": alert["action"]})
    assert "alerts" not in client.get(NATIVE + "scene", headers=auth).get_json()
    assert native_routes.load_scene(device) == saved and native_routes.device_enabled(device)


def test_repeat_photo_has_a_new_alert_but_reloading_it_does_not(app: Flask):
    client, device, auth = _setup(app)
    ids = []
    for _ in range(2):
        client.post(
            "/send/file",
            data={"image": (io.BytesIO(_picture("white")), "photo.png"), "device_id": "desk"},
        )
        scene = client.get(NATIVE + "scene", headers=auth).get_json()
        alert = scene["alerts"][-1]
        with app.app_context():
            values = native_routes.resolve_values(app, device, scene)
        key = alert["while"]
        assert values[key] == scene["data"][key] == alert["is"]
        assert alert == client.get(NATIVE + "scene", headers=auth).get_json()["alerts"][-1]
        ids.append(alert["is"])
        client.post(NATIVE + "action", headers=auth, json={"id": alert["action"]})
    assert ids[0] != ids[1]


def test_review_validates_hold_before_pushing(app: Flask):
    client, _, _ = _setup(app)
    with patch.object(app.config["PUSH_MANAGER"], "push") as push:
        response = client.post(
            "/send/dashboard", data={"page_id": "guest", "device_id": "desk", "hold_minutes": "-1"}
        )
    assert response.location == "/send?dashboard=guest"
    push.assert_not_called()


def test_review_only_overlays_selected_screens_and_uses_each_composition(app: Flask):
    client, desk, _ = _setup(app)
    _register_kind(app, client, "wall", "seeed_reterminal_e1003")
    wall = app.config["DEVICE_REGISTRY"].get("wall")
    native_routes.set_device_enabled(wall, True)
    app.config["PAGE_STORE"].save(Page(id="both", name="Both", device_ids=["desk", "wall"]))

    def render(request, **kwargs):
        return _picture("black" if request.render.viewport_w < 1000 else "white"), []

    with patch("app.push.capture_composed", side_effect=render):
        client.post(
            "/send/dashboard", data={"page_id": "both", "device_id": "desk", "hold_minutes": "15"}
        )
        assert "sent" not in native_routes._state(wall)
        assert app.config["DEVICE_ROTATION_STATE_STORE"].get("wall") is None
        client.post("/send/page", data={"page_id": "both"})
    for device, expected in ((desk, 0), (wall, 255)):
        state = native_routes._state(device)
        with Image.open(native_routes.assets_dir(device) / state["sent"]["file"]) as img:
            assert img.convert("L").getpixel((img.width // 2, img.height // 2)) == expected


def test_selecting_another_control_panel_ends_the_picture(app: Flask):
    client, device, auth = _setup(app)
    other = native_routes.add_panel(device, "Evening")
    client.post(
        "/send/file",
        data={"image": (io.BytesIO(_picture("black")), "photo.png"), "device_id": "desk"},
    )
    assert "sent" in native_routes._state(device)
    assert client.post(f"/devices/native/desk/panels/{other}/show").status_code == 200
    scene = client.get(NATIVE + "scene", headers=auth).get_json()
    assert scene["_panel"] == other and "_sent" not in scene.get("sources", {})


def test_picture_queued_before_upgrade_can_still_be_closed(app: Flask):
    client, device, auth = _setup(app)
    doc = native_routes._state(device)
    doc["sent"] = {"file": native_routes.save_asset(device, _picture("white")), "at": 123}
    native_routes._write_state(device, doc)
    scene = client.get(NATIVE + "scene", headers=auth).get_json()
    assert scene["alerts"][-1]["action"] == "_sent.close"
    client.post(NATIVE + "action", headers=auth, json={"id": "_sent.close"})
    assert "sent" not in native_routes._state(device)


def test_send_page_repeat_upload_on_a_sleeping_sticky(app: Flask) -> None:
    """Dismiss a picture and miss the intervening scene, as a sleeping Sticky can."""
    import threading

    from playwright.sync_api import expect, sync_playwright
    from werkzeug.serving import make_server

    from tests.test_native_share_browser import _EXE, _HAS_CHROMIUM

    if not _HAS_CHROMIUM:
        pytest.skip("Playwright Chromium not installed")
    client, device, auth = _setup(app)
    app.config["SETTINGS_STORE"].patch_section("auth", {"disabled": True})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=_EXE)
            page = browser.new_page()
            screen = browser.new_page()
            screen.goto(base + "/send")
            screen.evaluate("""async () => {
                const {default: create} = await import('/static/native/tn.js');
                window.tn = await create();
                if (!tn._tnw_create(800, 480, 1)) throw Error('Sticky preview');
            }""")
            for colour, level in (("black", 0), ("white", 255)):
                page.goto(base + "/send?device=desk")
                page.locator("[data-send-file]").set_input_files(
                    {"name": "photo.png", "mimeType": "image/png", "buffer": _picture(colour)}
                )
                expect(page.locator("[data-send-hold]")).to_be_enabled()
                page.locator("[data-send-hold]").select_option("30")
                page.locator("[data-send-push]").click()
                page.wait_for_url("**/history")
                assert "shown" not in native_routes._state(device)["sent"]
                scene = client.get(NATIVE + "scene", headers=auth).get_json()
                assert scene["alerts"][-1]["for"] == 1800
                with app.app_context():
                    values = native_routes.resolve_values(app, device, scene)
                # The same renderer keeps its dismissed alerts and live values.
                seen = screen.evaluate(
                    """async ([scene, values, headers]) => {
                    const str = v => tn.stringToNewUTF8(v);
                    if (!tn._tnw_load(str(JSON.stringify(scene)))) throw Error('scene');
                    for (const [k,v] of Object.entries(values)) tn._tnw_set(str(k),str(JSON.stringify(v)));
                    for (let i=0;i<12;i++) tn._tnw_step(100);
                    const req = tn._tnw_take_image_request();
                    if (!req) throw Error('The next picture was not requested');
                    const [key,w,h]=tn.UTF8ToString(req).split('\\n');
                    const url='/api/v1/device/desk/native/image/'+key+'?w='+w+'&h='+h+'&inks=4';
                    const res=await fetch(url,{headers});
                    const bytes=new Uint8Array(await res.arrayBuffer());
                    if (bytes.length!==w*h) throw Error('picture size');
                    const ptr=tn._malloc(bytes.length);
                    tn.HEAPU8.set(bytes,ptr);
                    tn._tnw_set_image(str(key),+w,+h,ptr);
                    tn._free(ptr);
                    // Ink screens ignore further taps for 2.5 s after dismissal.
                    for(let i=0;i<30;i++) tn._tnw_step(100);
                    const middle=tn.HEAPU8[tn._tnw_pixels()+4*(400+240*800)];
                    for(const down of [1,0]) {tn._tnw_pointer(400,240,down);tn._tnw_step(96);}
                    const action=tn._tnw_take_action();
                    return [middle, action ? tn.UTF8ToString(action).split('\\n')[0] : null];
                }""",
                    [scene, values, auth],
                )
                assert seen == [level, scene["alerts"][-1]["action"]]
                assert (
                    client.post(NATIVE + "action", headers=auth, json={"id": seen[1]}).status_code
                    == 200
                )
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()
