"""Photo mode negotiation, frame packing and screen orientation."""

import hashlib
import io
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from app import chroma as engine
from app.chroma import dbs
from app.chroma import picpak as chroma
from app.panel import device_panel
from app.panel_preview import render_panel_preview
from app.state.page_store import Panel
from app.transport_wiring import merge_status_parsed

PICPAK_KINDS = ("picpak_client", "picpak_4_2")


def _png(image):
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


@pytest.mark.parametrize(
    ("panel", "digest"),
    [
        ("A", "c10ea682c1528f70600e552b964b506a8a3da0ddac1fa99de59351d444b9f1aa"),
        ("B", "98394347955298541f9477f6cd20a53aa3e7cd5f8e6470719e28ed36f4750ec4"),
        ("C", "bf1c226dba49342f8e040cfdbf6f91f778e22544585e71ac8e0364eb06320be4"),
    ],
)
def test_encoder_uses_only_indexed_shades_for_gradient(panel, digest):
    if not engine.encoder_available():
        pytest.skip("PicPak encoder requires cc or search.so")
    y, x = np.indices((300, 400))
    image = Image.fromarray(
        np.stack([x * 255 // 399, y * 255 // 299, x * 0 + 128], 2).astype(np.uint8)
    )
    indices = dbs.render(image, chroma.profile(panel)).indices
    assert np.array_equal(np.unique(indices), np.arange(16))
    assert hashlib.sha256(indices.tobytes()).hexdigest() == digest


@pytest.mark.parametrize("panel", ["A", "B", "C"])
def test_photo_keeps_dashboard_backgrounds_and_neutral_edges_clean(panel):
    if not engine.encoder_available():
        pytest.skip("PicPak encoder requires cc or search.so")
    profile = chroma.profile(panel)
    image = Image.new("RGB", (400, 300), "white")
    image.paste("#f7f6fc", (0, 150, 400, 300))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=58)
    for y in (0, 150):
        draw.text((26, y + 15), "Tesserae", font=font, fill="black")
        draw.rectangle((16, y + 90, 380, y + 125), outline="black", width=2)
    draw.rectangle((345, 12, 380, 78), fill="black")

    pixels = np.asarray(image)
    background = (pixels == pixels[:, :1]).all(axis=-1)
    black = (pixels == 0).all(axis=-1)
    edges = ~background & ~black
    assert edges.any()
    indices = dbs.render(image, profile).indices
    assert np.all(indices[background] == 1)
    assert np.all(indices[black] == 0)
    assert np.all(np.asarray(profile.data["shade_ids"])[indices[edges]] < 16)


def test_solid_detection_leaves_photo_details_and_unprintable_colours_alone():
    lab, ids, _, _ = dbs._calibration(chroma.profile("A"))
    grey, yellow, _ = dbs._ladders(ids)
    # A large printable fill, a colour far from any ink and an isolated
    # highlight of the same colour as the fill in a textured area.
    light = np.full((100, 100, 3), 0.5)
    light[:30] = (1, 1, 0)
    light[60:] = np.random.default_rng(853).random((40, 100, 3))
    light[80:83, 80:83] = (1, 1, 0)
    target = np.full_like(light, [50, -60, -60])
    target[:30] = target[80:83, 80:83] = lab[yellow[0]]
    bits = np.full(light.shape[:2], 0xFFFF, dtype=np.uint64)
    dbs._keep_solids(bits, light, target, lab, grey)
    assert np.all(bits[:30] == 1 << int(yellow[0]))
    assert np.all(bits[30:] == 0xFFFF)


def test_photo_preview_and_missing_compiler(app, client, monkeypatch):
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post("/settings/devices/add", data={"id": "desk", "kind": "picpak_client"})
    app.config["DEVICE_STATUS"]["desk"] = {"parsed": {"picpak_chroma": 1}}
    route = "/settings/devices/desk/picpak-chroma"
    photo = {"mode": "photo", "panel": "B", "preview": "1", "source": "latest"}
    source = _png(Image.new("RGB", (400, 300), "orange"))
    manager = app.config["PUSH_MANAGER"]
    assert manager.push_image(source, source_label="file", device_id="desk").status == "sent"
    store = app.config["SETTINGS_STORE"]
    monkeypatch.setattr(dbs, "_library", lambda: None)
    monkeypatch.setattr(
        dbs, "render", lambda img, panel: dbs.Frame(np.zeros((300, 400), dtype=np.uint8))
    )
    response = client.post(route, data=photo)
    assert response.status_code == 200 and response.mimetype == "image/png"
    assert Image.open(io.BytesIO(response.data)).getpixel((0, 0)) == tuple(
        bytes.fromhex(chroma.swatches("B")[0][1:])
    )
    assert chroma.options(store, "desk") == chroma.DEFAULTS

    def missing():
        raise FileNotFoundError("cc")

    monkeypatch.setattr(dbs, "_library", missing)
    assert client.post(route, data=photo).status_code == 503
    response = client.post(route, data={"mode": "photo", "panel": "B"}, follow_redirects=True)
    assert "C compiler" in response.text
    assert chroma.options(store, "desk") == chroma.DEFAULTS
    store.update_item(
        "devices",
        "desk",
        {"picpak_chroma": dict(chroma.DEFAULTS, panel="B", contrast=123, mode="photo")},
    )
    assert client.post(route, data={"mode": "standard", "panel": "A"}).status_code == 302
    assert chroma.options(store, "desk") == dict(chroma.DEFAULTS, panel="B", contrast=123)


@pytest.mark.parametrize("desk_kind", PICPAK_KINDS)
def test_calibration_and_frame_selection(app, client, monkeypatch, desk_kind):
    monkeypatch.setattr(engine, "check_encoder", lambda: None)
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    for key, kind in (
        ("desk", desk_kind),
        ("bed", "picpak_client"),
        ("other", "esp32_client"),
        ("note", "note4c_client"),
    ):
        result = client.post("/settings/devices/add", data={"id": key, "kind": kind})
        assert result.status_code == 302
    route = "/settings/devices/desk/"
    manager = app.config["PUSH_MANAGER"]
    registry = app.config["RENDERER_REGISTRY"]
    renderer = registry.get("esp32_bin__desk")
    device = app.config["DEVICE_REGISTRY"].get("desk")
    status = app.config["DEVICE_STATUS"]
    mode = {"mode": "photo", "panel": "B", "contrast": "110"}
    assert "picpak-chroma" not in client.get(route + "calibration").text
    assert client.post(route + "picpak-chroma", data=mode).status_code == 404
    beat = device.parse_status(b'{"fw_version":"0.9.20","picpak_chroma":1}')
    status["desk"] = {"parsed": beat}
    for key in ("other", "note"):
        # A simulated flag alone must not enable Chroma on another model.
        status[key] = {"parsed": beat}
        assert "picpak-display" not in client.get(f"/settings/devices/{key}/calibration").text
        assert client.post(f"/settings/devices/{key}/picpak-chroma", data=mode).status_code == 404
    page = client.get(route + "calibration").text
    assert "16 Colors · Photo" in page
    for name in ("A", "B", "C"):
        assert f">Profile {name}</option>" in page
    before = manager._resolve_render_settings(renderer)
    assert "_picpak_chroma" not in before
    for invalid in (
        {"mode": "bad"},
        {"panel": "D"},
        {"panel": "E"},
        {"panel": "Z"},
        {"exposure": "101"},
        {"contrast": "NaN"},
    ):
        assert client.post(route + "picpak-chroma", data=mode | invalid).status_code == 400
    assert client.post(route + "picpak-chroma", data=mode).status_code == 302
    page = client.get(route + "calibration").text
    assert "Profile B · 16 shades" in page and "Perceptual DBS" in page
    assert "Diffusion strength" not in page and "Serpentine scan" not in page
    settings = manager._resolve_render_settings(renderer)
    assert settings["_picpak_chroma"] == chroma.DEFAULTS | {
        "panel": "B",
        "mode": "photo",
        "contrast": 110,
    }
    assert "_picpak_chroma" not in manager._resolve_render_settings(registry.get("esp32_bin__bed"))
    panel = device_panel(device)
    assert panel.vflip
    data = _png(Image.new("RGB", (400, 300), "white"))
    assert len(renderer.transform(data, panel=panel, settings=before)) == 30000
    legacy = device.parse_status(b'{"fw_version":"0.9.17"}')
    status["desk"] = {"parsed": merge_status_parsed(beat, legacy)}
    assert manager._resolve_render_settings(renderer) == before
    status["desk"] = {"parsed": beat}
    assert (
        client.post(route + "picpak-chroma", data={"mode": "standard", "panel": "A"}).status_code
        == 302
    )
    assert manager._resolve_render_settings(renderer) == before


@pytest.mark.parametrize(("profile", "wire"), [("A", "A"), ("B", "B"), ("C", "A")])
def test_chroma_packing_and_preview(app, monkeypatch, profile, wire):
    renderer = app.config["RENDERER_REGISTRY"].get("esp32_bin")
    panel = Panel(w=300, h=400, native_w=400, native_h=300, gamut="bwry_4", flip=True, vflip=True)
    pixels = np.arange(400 * 300, dtype=np.uint8).reshape((300, 400)) % 16

    def render(image, calibration):
        assert image.size == (400, 300) and calibration.data["panel"] == profile
        return dbs.Frame(pixels)

    monkeypatch.setattr(dbs, "render", render)
    options = chroma.DEFAULTS | {"panel": profile, "mode": "photo"}
    settings = {"_picpak_chroma": options}
    data = _png(Image.new("RGB", (300, 400), "red"))
    artifact = renderer.transform(data, panel=panel, settings=settings)
    assert len(artifact) == 60012
    assert artifact[:5] == b"PPC1" + wire.encode()
    selected, payload = chroma.unpack(artifact)
    assert selected == wire and payload[:8] == bytes.fromhex("0123456789abcdef")
    for pos in (0, 4, 6, 9, 12, 60011):
        changed = bytearray(artifact)
        changed[pos] ^= 1
        with pytest.raises(ValueError):
            chroma.unpack(bytes(changed))
    with pytest.raises(ValueError):
        chroma.unpack(artifact[:-1])
    preview = render_panel_preview(data, renderer=renderer, panel=panel, settings=settings)
    colors = np.array(
        [list(bytes.fromhex(c[1:])) for c in chroma.swatches(profile)], dtype=np.uint8
    )
    expected = Image.fromarray(colors[pixels]).rotate(180).rotate(90, expand=True)
    with Image.open(io.BytesIO(preview)) as img:
        assert img.size == expected.size and img.tobytes() == expected.tobytes()


def test_profile_is_scoped_to_its_device(tmp_path):
    original = chroma.profile("A")
    model = json.loads((dbs.HERE / "picpak/model.json").read_text())
    model.update(waveform="other.bin", profiles={"A": 3}, surface=0.85)
    (tmp_path / "model.json").write_text(json.dumps(model))
    panel = tmp_path / "profile_a.json"
    panel.write_text(json.dumps(original.data))
    with pytest.raises(ValueError, match="waveform mismatch"):
        engine.load_profile(tmp_path, "A")
    panel.write_text(json.dumps(original.data | {"waveform": "other.bin"}))
    other = engine.load_profile(tmp_path, "A")
    assert other.model.surface == 0.85
    assert chroma.profile("A").model.surface == 0.96
    with pytest.raises(ValueError, match="Invalid Chroma calibration"):
        engine.load_profile(tmp_path, "B")


def test_profile_c_tone_uses_its_own_endpoints():
    panel = chroma.profile("C")
    original = chroma.profile("A")
    assert panel.data["pair_1e5"] != original.data["pair_1e5"]
    assert original.model.black_lab == [8.60, 3.15, -1.44]
    assert original.model.white_lab == [63.94, -1.84, 2.60]
    points = panel.data["indexed_lab"][:2]
    assert points == [[15.52, 2.27, -3.97], [65.11, -0.96, 0.22]]
    targets = dbs.tone(np.array([[0.0] * 3, [1.0] * 3]), panel.model)
    np.testing.assert_allclose(targets, dbs.light_from_n(dbs.n_from_lab(points)), atol=1e-7)


def test_calibration_files():
    assert chroma.WIRE_PANEL == {"A": "A", "B": "B", "C": "A"}
    assert chroma.profile("A").data["dot_codes"] == chroma.profile("C").data["dot_codes"]
    assert chroma.swatches("A") != chroma.swatches("C")
    for panel in "ABC":
        data = chroma.profile(panel).data
        lab, ids, pairs, order = dbs._calibration(chroma.profile(panel))
        assert "reference_lab" not in data
        assert lab.shape == (16, 3)
        assert np.array_equal(lab, np.asarray(data["indexed_lab"])[order])
        assert np.array_equal(np.sort(np.concatenate(dbs._ladders(ids))), np.arange(16))
        assert pairs.shape == (16, 16, 3)
        expected = np.asarray(data["pair_1e5"])[np.ix_(order, order)] / 100000
        assert np.array_equal(pairs, expected)
        assert data["dot_codes"] == [
            ([16, 48, 32, 96][i >> 4] | (i & 15)) for i in data["shade_ids"]
        ]
        assert len(chroma.swatches(panel)) == 16


@pytest.mark.parametrize("kind", PICPAK_KINDS)
@pytest.mark.parametrize(("panel", "wire"), [("A", "A"), ("B", "B"), ("C", "A")])
def test_rest_photo_delivery_and_firmware_change(app, client, monkeypatch, panel, wire, kind):
    monkeypatch.setattr(engine, "check_encoder", lambda: None)
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    registration = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={
            "device_id": "camera",
            "kind": kind,
            "panel_w": 400,
            "panel_h": 300,
            "fw_version": "0.9.20",
        },
    )
    assert registration.status_code == 201
    assert app.config["DEVICE_REGISTRY"].get("camera").kind_of == kind
    headers = {"X-Tesserae-Token": registration.get_json()["device_token"]}
    api = "/api/v1/device/camera/"
    beat = {"fw_version": "0.9.20", "picpak_chroma": 1}
    assert client.post(api + "status", headers=headers, json=beat).status_code == 200
    settings = "/settings/devices/camera/"
    assert (
        client.post(settings + "picpak-chroma", data={"mode": "photo", "panel": panel}).status_code
        == 302
    )
    manager = app.config["PUSH_MANAGER"]
    assert chroma.options(app.config["SETTINGS_STORE"], "camera")["panel"] == panel
    pixels = np.full((300, 400), 10, dtype=np.uint8)
    monkeypatch.setattr(dbs, "render", lambda img, panel: dbs.Frame(pixels))
    result = manager.push_image(
        _png(Image.new("RGB", (400, 300), "orange")), source_label="file", device_id="camera"
    )
    assert result.status == "sent", result
    meta = client.get(api + "frame", headers=headers)
    assert meta.status_code == 200
    with client.get(meta.get_json()["url"], headers=headers) as response:
        assert chroma.unpack(response.data) == (wire, bytes([0xAA]) * 60000)
    repaints = []
    monkeypatch.setattr(manager, "repaint_picpak", repaints.append)
    for payload in ({"battery_pct": 96}, beat, {"fw_version": "0.9.17"}):
        assert client.post(api + "status", headers=headers, json=payload).status_code == 200
    assert repaints == ["camera"]
    assert "picpak-chroma" not in client.get(settings + "calibration").text


@pytest.mark.parametrize("kind", PICPAK_KINDS)
def test_retained_mqtt_display_choice(app, client, monkeypatch, kind):
    from app.device_service import mqtt_config_payload

    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post("/settings/devices/add", data={"id": "desk", "kind": kind})
    device = app.config["DEVICE_REGISTRY"].get("desk")
    device.manifest.update(transport="mqtt")
    messages = []

    class Broker:
        def publish(self, topic, payload, qos, retain):
            assert topic == device.config_topic and qos == 1 and retain
            messages.append(json.loads(payload))

    monkeypatch.setitem(app.config, "MQTT_TRANSPORT", Broker())
    store = app.config["SETTINGS_STORE"]
    reported = {"picpak_chroma": 1, "picpak_mode": 3, "picpak_rev": 7}
    assert chroma.receive_display(app, device, reported)
    assert not chroma.receive_display(app, device, reported)
    assert len(messages) == 1
    assert messages[0]["picpak_mode"] == 3 and messages[0]["picpak_rev"] == 7
    payload = mqtt_config_payload(store, device, {"sleep_interval_s": 1800})
    assert json.loads(payload) == {"sleep_interval_s": 1800, "picpak_mode": 3, "picpak_rev": 7}


@pytest.mark.parametrize("kind", PICPAK_KINDS)
def test_display_sync_and_portal_edits(app, client, monkeypatch, kind):
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    registration = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={"device_id": "sync", "kind": kind, "panel_w": 400, "panel_h": 300},
    )
    headers = {"X-Tesserae-Token": registration.get_json()["device_token"]}
    route = "/settings/devices/sync/"
    repaints = []
    monkeypatch.setattr(app.config["PUSH_MANAGER"], "repaint_picpak", repaints.append)
    monkeypatch.setattr(engine, "check_encoder", lambda: None)

    def beat(mode, rev):
        response = client.post(
            "/api/v1/device/sync/status",
            headers=headers,
            json={
                "fw_version": "0.9.21",
                "picpak_chroma": 1,
                "picpak_mode": mode,
                "picpak_rev": rev,
            },
        )
        doc = response.get_json()["config"]
        return doc["picpak_mode"], doc["picpak_rev"]

    assert beat(2, 0) == (2, 0)
    assert "4 Colors · Native" in client.get(route + "calibration").text
    assert (
        client.post(route + "picpak-chroma", data={"mode": "photo", "panel": "B"}).status_code
        == 302
    )
    assert beat(2, 0) == (3, 1)
    assert beat(3, 1) == (3, 1)
    assert repaints == []
    assert beat(0, 2) == (0, 2)
    assert beat(3, 1) == (0, 2)
    assert beat(3, 3) == (3, 3)
    assert chroma.options(app.config["SETTINGS_STORE"], "sync")["panel"] == "B"
    assert (
        client.post(route + "picpak-chroma", data={"mode": "10s", "panel": "A"}).status_code == 302
    )
    assert beat(2, 4) == (1, 4)
    assert beat(True, 5) == (1, 4)
    assert repaints == ["sync"] * 2  # Only the two portal changes.


@pytest.mark.parametrize(
    ("initial", "selection", "expected", "revision"),
    [(3, "standard", 2, 8), (2, "photo", 3, 8), (0, "standard", 0, 7), (1, "standard", 1, 7)],
)
def test_display_choice_survives_firmware_round_trip(
    app, client, monkeypatch, initial, selection, expected, revision
):
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    registration = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={"device_id": "desk", "kind": "picpak_client", "panel_w": 400, "panel_h": 300},
    )
    headers = {"X-Tesserae-Token": registration.get_json()["device_token"]}
    manager = app.config["PUSH_MANAGER"]
    monkeypatch.setattr(manager, "repaint_picpak", lambda *_: None)
    monkeypatch.setattr(engine, "check_encoder", lambda: None)

    def beat(version, **fields):
        response = client.post(
            "/api/v1/device/desk/status",
            headers=headers,
            json={"fw_version": version, "picpak_chroma": 1, **fields},
        )
        return response.get_json()["config"]

    beat("0.9.21", picpak_mode=initial, picpak_rev=7)
    beat("0.9.20")
    form = {"mode": selection, "panel": "C"}
    for _ in range(2):
        assert client.post("/settings/devices/desk/picpak-chroma", data=form).status_code == 302
    doc = beat("0.9.21", picpak_mode=initial, picpak_rev=7)
    assert chroma.display(doc) == (expected, revision)
    assert doc["picpak_chroma"]["mode"] == selection
    renderer = app.config["RENDERER_REGISTRY"].get("esp32_bin__desk")
    settings = manager._resolve_render_settings(renderer)
    assert ("_picpak_chroma" in settings) == (expected == 3)


def test_display_repairs_old_mismatch_but_respects_newer_portal_choice(app, client):
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post("/settings/devices/add", data={"id": "desk", "kind": "picpak_client"})
    device = app.config["DEVICE_REGISTRY"].get("desk")
    store = app.config["SETTINGS_STORE"]
    store.update_item(
        "devices",
        "desk",
        {"picpak_mode": 3, "picpak_rev": 7, "picpak_chroma": dict(chroma.DEFAULTS, panel="C")},
    )
    report = {"picpak_chroma": 1, "picpak_mode": 3, "picpak_rev": 7}
    assert not chroma.receive_display(app, device, report)
    assert chroma.saved_display(store, "desk") == (2, 8)
    assert chroma.receive_display(app, device, dict(report, picpak_rev=9))
    assert chroma.options(store, "desk") == dict(chroma.DEFAULTS, mode="photo", panel="C")


def test_save_keeps_photo_for_explicit_send_without_redrawing(app, client, monkeypatch):
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post("/settings/devices/add", data={"id": "desk", "kind": "picpak_client"})
    app.config["DEVICE_STATUS"]["desk"] = {"parsed": {"picpak_chroma": 1}}
    route = "/settings/devices/desk/picpak-chroma"
    manager = app.config["PUSH_MANAGER"]
    monkeypatch.setattr(engine, "check_encoder", lambda: None)
    monkeypatch.setattr(
        manager, "invalidate_and_repaint", lambda *_: pytest.fail("Save must not redraw")
    )
    source = _png(Image.new("RGB", (400, 300), "orange"))
    assert manager.push_image(source, source_label="file", device_id="desk").status == "sent"
    original = manager.latest_render_for("desk")["composition_digest"]
    photo = {"mode": "photo", "panel": "A", "source": "latest"}
    assert client.post(route, data=photo).status_code == 302
    assert manager.latest_render_for("desk") is None
    assert manager.picpak_source("desk") == (original, "fit")

    rendered = []

    def render(image, profile):
        rendered.append(profile.data["panel"])
        return dbs.Frame(np.zeros((300, 400), dtype=np.uint8))

    monkeypatch.setattr(dbs, "render", render)
    assert client.post(route, data=photo | {"send": "1"}).status_code == 200
    live = manager.latest_render_for("desk")
    assert live and rendered == ["A"]
    adjusted = photo | {"panel": "B", "contrast": "125"}
    assert client.post(route, data=adjusted).status_code == 302
    assert manager.latest_render_for("desk") == live and rendered == ["A"]
    assert chroma.options(app.config["SETTINGS_STORE"], "desk")["contrast"] == 125
    assert client.post(route, data=adjusted | {"send": "1"}).status_code == 200
    assert rendered == ["A", "B"]
    assert client.post(route, data={"mode": "standard", "panel": "B"}).status_code == 302
    assert manager.latest_render_for("desk") is None


@pytest.mark.parametrize("kind", PICPAK_KINDS)
@pytest.mark.parametrize("fit", ["fill", "fit", "stretch", "center", "blur"])
def test_last_image_keeps_fit_across_mode_switch_preview_and_resend(
    app, client, monkeypatch, fit, kind
):
    from app.quantizer import fit_to_panel

    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post("/settings/devices/add", data={"id": "desk", "kind": kind})
    app.config["DEVICE_STATUS"]["desk"] = {"parsed": {"picpak_chroma": 1}}
    route = "/settings/devices/desk/picpak-chroma"
    manager = app.config["PUSH_MANAGER"]
    monkeypatch.setattr(engine, "check_encoder", lambda: None)
    original = Image.new("RGB", (800, 200), "orange")
    original.paste("red", (0, 0, 320, 200))
    expected = fit_to_panel(original, target_w=400, target_h=300, scale=fit)
    result = manager.push_image(_png(original), source_label="file", device_id="desk", fit=fit)
    assert result.status == "sent"
    photo = {"mode": "photo", "panel": "A", "source": "latest"}
    assert client.post(route, data=photo).status_code == 302
    rendered = []

    def render(image, profile):
        rendered.append(image.copy())
        return dbs.Frame(np.zeros((300, 400), dtype=np.uint8))

    monkeypatch.setattr(dbs, "render", render)
    for action, panel in (("preview", "A"), ("send", "A"), ("preview", "C"), ("send", "C")):
        response = client.post(route, data=photo | {action: "1", "panel": panel})
        assert response.status_code == 200
        assert rendered.pop() == expected


@pytest.mark.parametrize("kind", PICPAK_KINDS)
def test_relay_keeps_photo_mode_over_successive_uploads(app, client, monkeypatch, kind):
    monkeypatch.setattr(engine, "check_encoder", lambda: None)
    from app.ota._codec import b64u_encode
    from app.relay_crypto import unseal

    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post("/settings/devices/add", data={"id": "desk", "kind": kind})
    device = app.config["DEVICE_REGISTRY"].get("desk")
    key = bytes(range(32))
    device.manifest.update(transport="relay", relay_frame_key=b64u_encode(key))
    manager = app.config["PUSH_MANAGER"]
    publisher = app.config["RELAY_PUBLISHER"]
    poller = app.config["RELAY_PAIRING_POLLER"]
    uploads = []
    configs = []

    class Mailbox:
        def put_config(self, **kwargs):
            configs.append(json.loads(unseal(kwargs["sealed"], key)))

        def get_device_status(self, device_id):
            assert device_id == "desk"
            return {
                "received_at": str(len(uploads) + 1),
                "body": json.dumps(
                    {"fw_version": "0.9.21", "picpak_chroma": 1, "picpak_mode": 2, "picpak_rev": 0}
                ),
            }

        def put_frame(self, **kwargs):
            uploads.append(kwargs["sealed"])

    mailbox = Mailbox()
    for shade, colour in enumerate(("orange", "red"), start=2):
        poller._pull_statuses(mailbox)
        if not uploads:
            response = client.post(
                "/settings/devices/desk/picpak-chroma", data={"mode": "photo", "panel": "B"}
            )
            assert response.status_code == 302
        pixels = np.full((300, 400), shade, dtype=np.uint8)
        monkeypatch.setattr(dbs, "render", lambda img, panel, p=pixels: dbs.Frame(p))
        result = manager.push_image(
            _png(Image.new("RGB", (400, 300), colour)), source_label="file", device_id="desk"
        )
        assert result.status == "sent", result
        publisher._maybe_send_config(mailbox, device)
        assert configs[-1]["picpak_mode"] == 3 and configs[-1]["picpak_rev"] == 1
        publisher._maybe_send(mailbox, device)
        assert len(uploads[-1]) == 60040
        assert chroma.unpack(unseal(uploads[-1], key)) == ("B", bytes([shade * 17]) * 60000)
    assert len(uploads) == 2


def test_chroma_swatch_preview_and_delivery(app, client, monkeypatch):
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    registration = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={"device_id": "chart", "kind": "picpak_client", "panel_w": 400, "panel_h": 300},
    )
    headers = {"X-Tesserae-Token": registration.get_json()["device_token"]}
    api = "/api/v1/device/chart/"
    beat = {"fw_version": "0.9.21", "picpak_chroma": 1, "picpak_mode": 2, "picpak_rev": 0}
    assert client.post(api + "status", headers=headers, json=beat).status_code == 200
    route = "/settings/devices/chart/picpak-chroma"
    form = {"mode": "photo", "source": "swatches", "exposure": "100", "saturation": "0"}
    assert client.post(route, data=form | {"panel": "A", "send": "1"}).status_code == 409
    monkeypatch.setattr(engine, "check_encoder", lambda: None)
    assert client.post(route, data={"mode": "photo", "panel": "A"}).status_code == 302
    page = client.get("/settings/devices/chart/calibration").text
    assert "Palette swatches" in page and 'id="picpak-send"' in page
    sources = page.split('id="picpak-source"', 1)[1].split("</select>", 1)[0]
    assert "Grey ramp" not in sources
    assert sources.index("Palette swatches") < sources.index("Last sent image")
    monkeypatch.setattr(dbs, "render", lambda *_: pytest.fail("Swatches must bypass DBS"))
    y, x = np.indices((300, 400))
    indices = ((y // 75) * 4 + x // 100).astype(np.uint8)
    for panel in "ABC":
        preview = client.post(route, data=form | {"panel": panel, "preview": "1"})
        assert preview.status_code == 200
        palette = np.array([list(bytes.fromhex(c[1:])) for c in chroma.swatches(panel)])
        with Image.open(io.BytesIO(preview.data)) as img:
            assert np.array_equal(np.asarray(img), palette[indices])
    sent = client.post(route, data=form | {"panel": "B", "send": "1"})
    assert sent.status_code == 200
    assert chroma.options(app.config["SETTINGS_STORE"], "chart")["panel"] == "A"
    meta = client.get(api + "frame", headers=headers).get_json()
    with client.get(meta["url"], headers=headers) as response:
        assert chroma.unpack(response.data) == ("B", dbs.Frame(indices).pack(vflip=True))


def test_swatch_preview_portrait_with_underscan(app):
    panel = Panel(
        w=300, h=400, native_w=400, native_h=300, gamut="bwry_4", flip=True, vflip=True, underscan=3
    )
    source = chroma.swatch_chart("C", panel.w, panel.h, panel.underscan)
    preview = render_panel_preview(
        source,
        renderer=app.config["RENDERER_REGISTRY"].get("esp32_bin"),
        panel=panel,
        settings={"_picpak_chroma": {"mode": "photo", "panel": "C", "swatches": True}},
    )
    palette = np.array([list(bytes.fromhex(c[1:])) for c in chroma.swatches("C")])
    expected = np.ones((400, 300), dtype=np.uint8)
    y, x = np.indices((394, 294))
    expected[3:-3, 3:-3] = 4 * (y * 4 // 394) + (x * 4 // 294)
    with Image.open(io.BytesIO(preview)) as img:
        assert np.array_equal(np.asarray(img), palette[expected])


@pytest.mark.parametrize(("prior", "fallback"), [(None, 2), (0, 0), (1, 1), (3, 2)])
def test_portal_photo_without_encoder_keeps_four_colour_delivery(
    app, client, monkeypatch, prior, fallback
):
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    reg = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code},
        json={"device_id": "sync", "kind": "picpak_client", "panel_w": 400, "panel_h": 300},
    )
    headers = {"X-Tesserae-Token": reg.get_json()["device_token"]}
    manager = app.config["PUSH_MANAGER"]
    repaints = []
    monkeypatch.setattr(manager, "repaint_picpak", repaints.append)
    store = app.config["SETTINGS_STORE"]
    if prior is not None:
        mode = "photo" if prior == 3 else "standard"
        store.update_item(
            "devices",
            "sync",
            {
                "picpak_mode": prior,
                "picpak_rev": int(prior == 3),
                "picpak_chroma": dict(chroma.DEFAULTS, panel="C", mode=mode),
            },
        )

    def unavailable():
        raise RuntimeError("cc not installed")

    monkeypatch.setattr(dbs, "_library", unavailable)
    for _ in range(2):
        resp = client.post(
            "/api/v1/device/sync/status",
            headers=headers,
            json={"fw_version": "0.9.21", "picpak_chroma": 1, "picpak_mode": 3, "picpak_rev": 1},
        )
        assert resp.status_code == 200
        assert chroma.display(resp.get_json()["config"]) == (fallback, 2)
    assert repaints == (["sync"] if prior == 3 else [])
    assert chroma.options(store, "sync")["mode"] == "standard"
    source = _png(Image.new("RGB", (400, 300), "orange"))
    result = manager.push_image(source, source_label="file", device_id="sync")
    assert result.status == "sent"
    assert result.renderers[0].bytes_written == 30000


def test_calibration_source_survives_swatches_and_restart(app, client, monkeypatch):
    monkeypatch.setattr(engine, "check_encoder", lambda: None)
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    client.post("/settings/devices/add", data={"id": "desk", "kind": "picpak_client"})
    app.config["DEVICE_STATUS"]["desk"] = {"parsed": {"picpak_chroma": 1}}
    manager = app.config["PUSH_MANAGER"]
    source = _png(Image.new("RGB", (400, 300), "orange"))
    assert (
        manager.push_image(source, source_label="file", device_id="desk", fit="fill").status
        == "sent"
    )
    original = manager.picpak_source("desk")
    assert original and original[1] == "fill"

    def reload_renders():
        manager._picpak_sources.clear()
        manager._latest_renders = manager._load_latest_renders()
        assert original == manager.picpak_source("desk")
        assert original[0] in manager._live_digests()

    url = "/settings/devices/desk/picpak-chroma"
    form = {"mode": "photo", "panel": "A"}
    assert client.post(url, data=form).status_code == 302
    reload_renders()
    assert manager.latest_render_for("desk") is None
    for panel in ("A", "B"):
        assert (
            client.post(
                url, data=form | {"panel": panel, "source": "swatches", "send": "1"}
            ).status_code
            == 200
        )
        reload_renders()
        assert manager.latest_render_for("desk")["composition_digest"] != original[0]
    assert client.post(url, data=dict(form, mode="standard")).status_code == 302
    reload_renders()
    assert manager.forget_device("desk")
    manager._latest_renders = manager._load_latest_renders()
    assert manager.picpak_source("desk") is None
