"""OpenDisplay-via-HA publisher (issue: OpenDisplay support).

Renders reach OpenDisplay tags by writing the frame into HA's media folder
and calling ``opendisplay.upload_image``. These tests mock the ha_core
service call and use a temp media root, so no HA or Bluetooth is needed.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import device_service
from app.main import REPO_ROOT, create_app
from app.opendisplay_ha import OpenDisplayHaPublisher


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
    )
    a.config["TESTING"] = True
    return a


def _make_tag(app: Flask, device_id: str = "kitchen_tag", ha_device_id: str = "ha-abc") -> None:
    with app.app_context():
        device_service.create_instance(
            devices=app.config["DEVICE_REGISTRY"],
            renderers=app.config["RENDERER_REGISTRY"],
            data_root=app.config["DATA_ROOT"],
            instance_id=device_id,
            kind_id="opendisplay_ha",
            name="Kitchen tag",
        )
    section = app.config["SETTINGS_STORE"].get_section("devices") or {}
    entry = dict(section.get(device_id) or {})
    entry["ha_device_id"] = ha_device_id
    app.config["SETTINGS_STORE"].patch_section("devices", {device_id: entry})


def _plant_render(app: Flask, device_id: str, digest: str = "deadbeef") -> None:
    renders = app.config["RENDERS_DIR"]
    (renders / f"{digest}.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    app.config["PUSH_MANAGER"]._latest_renders[device_id] = {"composition_digest": digest}


def _publisher(app: Flask, media_root: Path, calls: list) -> OpenDisplayHaPublisher:
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module

    def fake_call_service(domain, service, *, data=None, timeout=10):
        calls.append((domain, service, data))
        return []

    core.call_service = fake_call_service  # type: ignore[attr-defined]
    return OpenDisplayHaPublisher(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        renders_dir=app.config["RENDERS_DIR"],
        latest_render_fn=app.config["PUSH_MANAGER"].latest_render_for,
        media_root=media_root,
        run_async=False,
    )


def test_writes_media_and_calls_upload(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _plant_render(app, "kitchen_tag", "abc123")
    media = tmp_path / "media"
    calls: list[Any] = []
    pub = _publisher(app, media, calls)
    pub.on_push()

    # File written to <media>/tesserae/<device>.png.
    out = media / "tesserae" / "kitchen_tag.png"
    assert out.exists() and out.read_bytes().startswith(b"\x89PNG")
    # Service called with the media-source id + png type + target device.
    assert len(calls) == 1
    domain, service, data = calls[0]
    assert (domain, service) == ("opendisplay", "upload_image")
    assert data["device_id"] == "ha-abc"
    assert data["image"] == {
        "media_content_id": "media-source://media_source/local/tesserae/kitchen_tag.png",
        "media_content_type": "image/png",
    }


def test_skips_when_frame_unchanged(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _plant_render(app, "kitchen_tag", "abc123")
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.on_push()
    pub.on_push()  # same digest -> no second call
    assert len(calls) == 1


def test_pushes_again_when_frame_changes(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _plant_render(app, "kitchen_tag", "v1")
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.on_push()
    _plant_render(app, "kitchen_tag", "v2")
    pub.on_push()
    assert len(calls) == 2


def test_skips_device_without_ha_device_id(app: Flask, tmp_path: Path) -> None:
    _make_tag(app, ha_device_id="")
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.on_push()
    assert calls == []


def test_rotation_passed_through(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    section = app.config["SETTINGS_STORE"].get_section("devices")
    entry = dict(section["kitchen_tag"])
    entry["rotate"] = "90"
    app.config["SETTINGS_STORE"].patch_section("devices", {"kitchen_tag": entry})
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.on_push()
    assert calls[0][2]["rotation"] == 90


def test_cleanup_and_prune(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    media = tmp_path / "media"
    pub = _publisher(app, media, [])
    pub.on_push()
    out = media / "tesserae" / "kitchen_tag.png"
    assert out.exists()

    # An orphan file for a device that isn't registered.
    (media / "tesserae" / "ghost.png").write_bytes(b"x")
    removed = pub.prune_orphans()
    assert removed == 1 and not (media / "tesserae" / "ghost.png").exists()
    assert out.exists()  # live device kept

    pub.cleanup_device("kitchen_tag")
    assert not out.exists()


def test_no_ha_core_call_service_is_soft(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    # Simulate ha_core missing its call_service (older plugin): must not raise.
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    if hasattr(core, "call_service"):
        delattr(core, "call_service")
    pub = OpenDisplayHaPublisher(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        renders_dir=app.config["RENDERS_DIR"],
        latest_render_fn=app.config["PUSH_MANAGER"].latest_render_for,
        media_root=tmp_path / "media",
        run_async=False,
    )
    pub.on_push()  # no crash; nothing marked sent


def test_async_worker_sends_off_the_push_thread(app: Flask, tmp_path: Path) -> None:
    """With run_async (the default), on_push returns immediately and a
    background worker performs the slow upload, so a push never blocks."""
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module

    def fake_call_service(domain, service, *, data=None, timeout=10):
        calls.append((domain, service, data))
        return []

    core.call_service = fake_call_service  # type: ignore[attr-defined]
    pub = OpenDisplayHaPublisher(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        renders_dir=app.config["RENDERS_DIR"],
        latest_render_fn=app.config["PUSH_MANAGER"].latest_render_for,
        media_root=tmp_path / "media",
        run_async=True,
    )
    pub.on_push()  # returns immediately; worker runs in the background
    for _ in range(100):
        if calls:
            break
        time.sleep(0.02)
    assert len(calls) == 1


def test_ha_instance_is_push_transport_no_topics(app: Flask) -> None:
    _make_tag(app)
    device = app.config["DEVICE_REGISTRY"].devices["kitchen_tag"]
    # Delivered by the HA publisher, not a broker: push transport, no
    # MQTT topics derived (so the push pipeline never publishes for it).
    assert device.transport == "push"
    assert device.status_topic is None
    assert device.config_topic is None


def test_ha_instance_badge_reads_HA(app: Flask) -> None:
    from app.settings.index_routes import _transport_badge

    _make_tag(app)
    device = app.config["DEVICE_REGISTRY"].devices["kitchen_tag"]
    assert _transport_badge(device) == "HA"


def test_bridge_instance_is_rest_with_token(app: Flask) -> None:
    with app.app_context():
        device_service.create_instance(
            devices=app.config["DEVICE_REGISTRY"],
            renderers=app.config["RENDERER_REGISTRY"],
            data_root=app.config["DATA_ROOT"],
            instance_id="hall_bridge",
            kind_id="opendisplay",
            name="Hall bridge tag",
        )
    device = app.config["DEVICE_REGISTRY"].devices["hall_bridge"]
    # The bridge polls over REST; a manual add inherits the kind's REST
    # transport and mints a token for the bridge to authenticate with.
    assert device.transport == "rest"
    assert device.status_topic is None
    assert isinstance(device.manifest.get("access_token"), str)
    assert device.manifest["access_token"]


def test_loader_normalizes_stale_push_instance(app: Flask, tmp_path: Path) -> None:
    """An instance file written before the kind dropped status_topic (so it
    carries a stale MQTT topic and no transport) still loads as push with
    the topic stripped."""
    from app.device_loader import load_instance_file

    registry = app.config["DEVICE_REGISTRY"]
    inst_file = tmp_path / "stale_tag.json"
    inst_file.write_text(
        json.dumps(
            {
                "id": "stale_tag",
                "kind": "opendisplay_ha",
                "name": "Stale tag",
                "status_topic": "tesserae/opendisplay_ha_stale_tag/status",
            }
        ),
        encoding="utf-8",
    )
    device = load_instance_file(registry, inst_file=inst_file, data_root=app.config["DATA_ROOT"])
    assert device is not None
    assert device.transport == "push"
    assert device.status_topic is None


def test_unwritable_media_dir_is_soft(app: Flask, tmp_path: Path) -> None:
    """A read-only / root-owned HA media folder (PermissionError on mkdir)
    must not crash the push loop or fire the upload; it warns and skips."""
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)

    def boom(_device_id: str, _src: Path) -> str:
        raise PermissionError("[Errno 13] Permission denied: '/media/tesserae'")

    pub._write_media = boom  # type: ignore[method-assign]
    pub.on_push()  # no crash
    assert calls == []  # upload never attempted
    assert pub._media_warned is True


def _set_panel(app: Flask, device_id: str, w: int, h: int, orientation: str, **extra: Any) -> None:
    with app.app_context():
        result = device_service.update_instance_panel(
            devices=app.config["DEVICE_REGISTRY"],
            renderers=app.config["RENDERER_REGISTRY"],
            data_root=app.config["DATA_ROOT"],
            instance_id=device_id,
            w=w,
            h=h,
            orientation=orientation,
            **extra,
        )
    assert result.ok, result.error


def _plant_real_render(app: Flask, device_id: str, w: int, h: int, digest: str = "cafe01") -> None:
    """A decodable composition with one red pixel in its top-left corner,
    so a test can see where that corner ends up."""
    import io

    from PIL import Image

    img = Image.new("RGB", (w, h), "white")
    img.putpixel((0, 0), (255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    (app.config["RENDERS_DIR"] / f"{digest}.png").write_bytes(buf.getvalue())
    app.config["PUSH_MANAGER"]._latest_renders[device_id] = {"composition_digest": digest}


def _sent_frame(media: Path, device_id: str = "kitchen_tag") -> Any:
    from PIL import Image

    return Image.open(media / "tesserae" / f"{device_id}.png").convert("RGB")


def test_portrait_panel_is_turned_onto_the_tags_landscape_buffer(
    app: Flask, tmp_path: Path
) -> None:
    """Panel rotation is the one rotation control: a portrait composition is
    turned onto the tag's landscape buffer before it leaves, the mapping
    pi_png gives a polled client, and HA is asked for no turn of its own."""
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 480, 800, "portrait")
    _plant_real_render(app, "kitchen_tag", 480, 800)
    calls: list[Any] = []
    media = tmp_path / "media"
    _publisher(app, media, calls).on_push()

    frame = _sent_frame(media)
    assert frame.size == (800, 480)
    # Three clockwise quarter-turns put the composition's top-left corner at
    # the buffer's bottom-left.
    assert frame.getpixel((0, 479)) == (255, 0, 0)
    assert "rotation" not in calls[0][2]


def test_flipped_mount_turns_the_frame_half_way(app: Flask, tmp_path: Path) -> None:
    """180° used to do nothing for these tags: the upright composition was
    sent whatever the mount. Now the half turn is applied."""
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 800, 480, "landscape_flipped")
    _plant_real_render(app, "kitchen_tag", 800, 480)
    calls: list[Any] = []
    media = tmp_path / "media"
    _publisher(app, media, calls).on_push()

    frame = _sent_frame(media)
    assert frame.size == (800, 480)
    assert frame.getpixel((799, 479)) == (255, 0, 0)


def test_underscan_insets_the_frame(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 800, 480, "landscape", underscan=20)
    _plant_real_render(app, "kitchen_tag", 800, 480)
    media = tmp_path / "media"
    _publisher(app, media, []).on_push()

    frame = _sent_frame(media)
    assert frame.size == (800, 480)
    # The corner pixel is now mat, not content.
    assert frame.getpixel((0, 0)) == (255, 255, 255)


def test_changed_mount_resends_an_unchanged_composition(app: Flask, tmp_path: Path) -> None:
    """Turning the panel does not change the composition, but it does change
    the frame the tag needs, so it must go out again."""
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 800, 480, "landscape")
    _plant_real_render(app, "kitchen_tag", 800, 480)
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.on_push()
    pub.on_push()
    assert len(calls) == 1
    _set_panel(app, "kitchen_tag", 800, 480, "landscape_flipped")
    pub.on_push()
    assert len(calls) == 2


def test_older_ha_rotation_keeps_the_upright_composition(app: Flask, tmp_path: Path) -> None:
    """A tag set up when HA did the turning keeps working unchanged: its
    composition goes out upright and HA is told the stored rotation."""
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 480, 800, "portrait")
    section = app.config["SETTINGS_STORE"].get_section("devices")
    entry = dict(section["kitchen_tag"])
    entry["rotate"] = "270"
    app.config["SETTINGS_STORE"].patch_section("devices", {"kitchen_tag": entry})
    _plant_real_render(app, "kitchen_tag", 480, 800)
    calls: list[Any] = []
    media = tmp_path / "media"
    _publisher(app, media, calls).on_push()

    frame = _sent_frame(media)
    assert frame.size == (480, 800)
    assert frame.getpixel((0, 0)) == (255, 0, 0)
    assert calls[0][2]["rotation"] == 270


def _stateful_publisher(app: Flask, tmp_path: Path, calls: list) -> OpenDisplayHaPublisher:
    """A publisher that keeps its sent state on disk, as register() builds."""
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module

    def fake_call_service(domain, service, *, data=None, timeout=10):
        calls.append((domain, service, data))
        return []

    core.call_service = fake_call_service  # type: ignore[attr-defined]
    return OpenDisplayHaPublisher(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        renders_dir=app.config["RENDERS_DIR"],
        latest_render_fn=app.config["PUSH_MANAGER"].latest_render_for,
        media_root=tmp_path / "media",
        state_path=tmp_path / "sent.json",
        run_async=False,
    )


def test_rebuilt_publisher_does_not_repaint_tags_it_already_served(
    app: Flask, tmp_path: Path
) -> None:
    """The publisher is rebuilt on every transport rebuild and restart. It
    must remember what each tag shows, or a push to one tag makes every
    other tag repaint its old frame first."""
    _make_tag(app, "kitchen_tag", "ha-kitchen")
    _make_tag(app, "hall_tag", "ha-hall")
    _plant_render(app, "kitchen_tag", "aaa111")
    _plant_render(app, "hall_tag", "bbb222")
    calls: list[Any] = []
    _stateful_publisher(app, tmp_path, calls).on_push()
    assert len(calls) == 2

    # Rebuild (a settings save, a restart), then send the hall tag a new frame.
    calls.clear()
    rebuilt = _stateful_publisher(app, tmp_path, calls)
    _plant_render(app, "hall_tag", "ccc333")
    rebuilt.on_push()
    assert [c[2]["device_id"] for c in calls] == ["ha-hall"]


def test_most_recently_rendered_tag_is_sent_first(app: Flask, tmp_path: Path) -> None:
    """Uploads are serial and slow, so when several tags are due the one
    that was just rendered goes first."""
    _make_tag(app, "a_tag", "ha-a")
    _make_tag(app, "b_tag", "ha-b")
    _make_tag(app, "c_tag", "ha-c")
    renders = app.config["PUSH_MANAGER"]._latest_renders
    for device_id, digest, stamp in (
        ("a_tag", "d1", 100.0),
        ("b_tag", "d2", 300.0),
        ("c_tag", "d3", 200.0),
    ):
        _plant_render(app, device_id, digest)
        renders[device_id]["timestamp"] = stamp
    calls: list[Any] = []
    _stateful_publisher(app, tmp_path, calls).on_push()
    assert [c[2]["device_id"] for c in calls] == ["ha-b", "ha-c", "ha-a"]


def test_removed_tag_is_forgotten_in_the_saved_state(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    pub = _stateful_publisher(app, tmp_path, calls)
    pub.on_push()
    saved = json.loads((tmp_path / "sent.json").read_text())
    assert "kitchen_tag" in saved["sent"]
    assert saved["status"]["kitchen_tag"]["state"] == "sent"
    pub.cleanup_device("kitchen_tag")
    assert json.loads((tmp_path / "sent.json").read_text()) == {"sent": {}, "status": {}}


def test_unreadable_sent_state_starts_empty(app: Flask, tmp_path: Path) -> None:
    (tmp_path / "sent.json").write_text("{not json")
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    _stateful_publisher(app, tmp_path, calls).on_push()
    assert len(calls) == 1


def _patch_cfg(app: Flask, device_id: str, **values: Any) -> None:
    section = app.config["SETTINGS_STORE"].get_section("devices") or {}
    entry = dict(section.get(device_id) or {})
    entry.update(values)
    app.config["SETTINGS_STORE"].patch_section("devices", {device_id: entry})


def test_tall_tag_gets_an_upright_portrait_frame(app: Flask, tmp_path: Path) -> None:
    """A Solum 3.5" is 184x384: taller than wide. Hung upright with a
    portrait dashboard, the frame must go out as it is. Assuming every tag
    is landscape turned it sideways and Home Assistant letterboxed it."""
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 184, 384, "portrait")
    _patch_cfg(app, "kitchen_tag", tag_w=184, tag_h=384)
    _plant_real_render(app, "kitchen_tag", 184, 384)
    calls: list[Any] = []
    media = tmp_path / "media"
    _publisher(app, media, calls).on_push()

    frame = _sent_frame(media)
    assert frame.size == (184, 384)
    assert frame.getpixel((0, 0)) == (255, 0, 0)
    assert "rotation" not in calls[0][2]


def test_landscape_dashboard_is_turned_onto_a_tall_tag(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 384, 184, "landscape")
    _patch_cfg(app, "kitchen_tag", tag_w=184, tag_h=384)
    _plant_real_render(app, "kitchen_tag", 384, 184)
    media = tmp_path / "media"
    _publisher(app, media, []).on_push()
    assert _sent_frame(media).size == (184, 384)


def test_home_assistant_converts_colour_by_default(app: Flask, tmp_path: Path) -> None:
    """Out of the box the frame leaves in full colour and HA dithers it, as
    before: no dither or refresh option is sent."""
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    _publisher(app, tmp_path / "media", calls).on_push()
    assert "dither_mode" not in calls[0][2]
    assert "tone_compression" not in calls[0][2]
    assert "refresh_mode" not in calls[0][2]


def test_tesserae_conversion_sends_the_tags_own_inks(app: Flask, tmp_path: Path) -> None:
    """With colour conversion set to Tesserae the frame is reduced to the
    device's palette here, by the call that draws the previews, and HA is
    told not to dither it again."""
    import io

    from PIL import Image

    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="bwr_3")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    img = Image.new("RGB", (80, 40))
    for x in range(80):
        for y in range(40):
            img.putpixel((x, y), (x * 3, 120, 200 - y * 4))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    (app.config["RENDERS_DIR"] / "grad01.png").write_bytes(buf.getvalue())
    app.config["PUSH_MANAGER"]._latest_renders["kitchen_tag"] = {"composition_digest": "grad01"}
    calls: list[Any] = []
    media = tmp_path / "media"
    _publisher(app, media, calls).on_push()

    colours = {c for _n, c in _sent_frame(media).getcolors(maxcolors=100000)}
    assert colours <= {(0, 0, 0), (255, 255, 255), (255, 0, 0)}
    assert len(colours) > 1
    assert calls[0][2]["dither_mode"] == "none"
    # Tone compression off too: HA's default ("auto") rewrites the pixels
    # before matching, and a Spectra 6 then shows pure green as yellow.
    assert calls[0][2]["tone_compression"] == 0


def test_changing_colour_conversion_resends_the_frame(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="mono")
    _plant_real_render(app, "kitchen_tag", 80, 40)
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.on_push()
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    pub.on_push()
    assert len(calls) == 2


def test_the_tags_dither_setting_reduces_the_frame_and_resends_it(
    app: Flask, tmp_path: Path
) -> None:
    """The sender reduced every frame with Floyd-Steinberg, which softens
    text on a two-ink tag (#682). With Dither set to None each pixel takes
    its nearest ink, and changing the setting sends the frame again."""
    import io

    from PIL import Image

    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="mono")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    # A flat mid grey: dithered it is a mix of both inks, undithered one ink.
    buf = io.BytesIO()
    Image.new("RGB", (80, 40), (100, 100, 100)).save(buf, format="PNG")
    (app.config["RENDERS_DIR"] / "grey01.png").write_bytes(buf.getvalue())
    app.config["PUSH_MANAGER"]._latest_renders["kitchen_tag"] = {"composition_digest": "grey01"}
    calls: list[Any] = []
    media = tmp_path / "media"
    pub = _publisher(app, media, calls)
    pub.on_push()
    assert len({c for _n, c in _sent_frame(media).getcolors(maxcolors=100000)}) == 2

    _patch_cfg(app, "kitchen_tag", dither="none")
    pub.on_push()
    assert len(calls) == 2
    assert {c for _n, c in _sent_frame(media).getcolors(maxcolors=100000)} == {(0, 0, 0)}

    # A value the quantiser does not know falls back to the default.
    _patch_cfg(app, "kitchen_tag", dither="sparkles")
    pub.on_push()
    assert len(calls) == 3
    assert len({c for _n, c in _sent_frame(media).getcolors(maxcolors=100000)}) == 2


def test_fast_refresh_is_passed_to_home_assistant(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _patch_cfg(app, "kitchen_tag", refresh_mode="fast")
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    _publisher(app, tmp_path / "media", calls).on_push()
    assert calls[0][2]["refresh_mode"] == "fast"


def test_failed_bluetooth_upload_is_recorded_with_home_assistants_reason(
    app: Flask, tmp_path: Path
) -> None:
    """The tag never reports back, so a failed upload has to be visible
    somewhere other than the log, with the reason HA gave."""
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    pub = _publisher(app, tmp_path / "media", [])

    def out_of_range(domain, service, *, data=None, timeout=10):
        err = RuntimeError("HTTP Error 500: Internal Server Error")
        err.tesserae_detail = '{"message": "Device AA:BB is not reachable over Bluetooth"}'  # type: ignore[attr-defined]
        raise err

    core.call_service = out_of_range  # type: ignore[attr-defined]
    pub.on_push()
    status = pub.delivery_status("kitchen_tag")
    assert status is not None
    assert status["state"] == "failed"
    assert status["error"] == "Device AA:BB is not reachable over Bluetooth"
    assert status["attempts"] == 1

    # The second failure of the same frame waits longer than the first.
    first_wait = status["retry_at"] - status["at"]
    pub._status["kitchen_tag"]["retry_at"] = 0
    pub.on_push()
    again = pub.delivery_status("kitchen_tag")
    assert again is not None and again["attempts"] == 2
    assert again["retry_at"] - again["at"] > first_wait


def test_send_again_bypasses_the_sent_record_and_the_backoff(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.on_push()
    pub.on_push()
    assert len(calls) == 1
    pub.resend("kitchen_tag")
    assert len(calls) == 2


def test_stopped_publisher_sends_nothing(app: Flask, tmp_path: Path) -> None:
    """A publisher replaced by a transport rebuild must not deliver from its
    stale view when a leftover retry fires."""
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    pub = _publisher(app, tmp_path / "media", calls)
    pub.stop()
    pub.on_push()
    assert calls == []


def test_removing_a_tag_takes_its_uploaded_frame_out_of_home_assistant(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TESSERAE_HA_INGRESS", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    removed: list[str] = []
    pub = _upload_publisher(app, [], [])
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    core.remove_media = lambda media_id, **_kw: removed.append(media_id) or True  # type: ignore[attr-defined]
    pub.on_push()
    pub.cleanup_device("kitchen_tag")
    assert removed == ["media-source://media_source/local/tesserae/kitchen_tag.png"]

    # A failure to remove it is not a failure to remove the device.
    def boom(media_id: str, **_kw: Any) -> bool:
        raise RuntimeError("Home Assistant refused the access token")

    core.remove_media = boom  # type: ignore[attr-defined]
    _plant_render(app, "kitchen_tag", "feed02")
    pub.on_push()
    pub.cleanup_device("kitchen_tag")  # no raise


def test_tag_facts_set_the_surface_and_follow_the_palette_once(app: Flask) -> None:
    """What HA reports is stored on the device. The palette follows the tag
    when the detection changes, and a palette the operator picks afterwards
    is theirs to keep."""
    from app.opendisplay_ha import apply_tag_facts

    _make_tag(app)
    registry = app.config["DEVICE_REGISTRY"]
    facts = {"w": 184, "h": 384, "gamut": "bwry_4"}
    assert apply_tag_facts(app, registry.get("kitchen_tag"), facts) is True
    stored = app.config["SETTINGS_STORE"].get_section("devices")["kitchen_tag"]
    assert (stored["tag_w"], stored["tag_h"], stored["tag_gamut"]) == (184, 384, "bwry_4")
    assert stored["ha_device_id"] == "ha-abc"  # other settings untouched
    assert registry.get("kitchen_tag").panel["gamut"] == "bwry_4"
    # Render size is the operator's: detection never resizes a device.
    assert (registry.get("kitchen_tag").panel["w"], registry.get("kitchen_tag").panel["h"]) == (
        800,
        480,
    )

    # Same facts again: nothing to do.
    assert apply_tag_facts(app, registry.get("kitchen_tag"), facts) is False

    # The operator picks another palette; an unchanged detection leaves it.
    _set_panel(app, "kitchen_tag", 800, 480, "landscape", gamut="mono")
    assert apply_tag_facts(app, registry.get("kitchen_tag"), facts) is False
    assert registry.get("kitchen_tag").panel["gamut"] == "mono"

    # The tag is reconfigured: the detection changed, so the palette follows.
    assert apply_tag_facts(app, registry.get("kitchen_tag"), {**facts, "gamut": "bwr_3"}) is True
    assert registry.get("kitchen_tag").panel["gamut"] == "bwr_3"


def _upload_publisher(
    app: Flask, calls: list, uploads: list, *, upload_error: Exception | None = None
) -> OpenDisplayHaPublisher:
    """A publisher with no shared media folder, as on Docker / Proxmox /
    bare metal: frames go through ha_core's upload API."""
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module

    def fake_call_service(domain, service, *, data=None, timeout=10):
        calls.append((domain, service, data))
        return []

    def fake_upload_media(folder_id, filename, content, *, content_type="image/png", timeout=30):
        if upload_error is not None:
            raise upload_error
        uploads.append((folder_id, filename, content, content_type))
        return f"{folder_id}/{filename}"

    core.call_service = fake_call_service  # type: ignore[attr-defined]
    core.upload_media = fake_upload_media  # type: ignore[attr-defined]
    return OpenDisplayHaPublisher(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        renders_dir=app.config["RENDERS_DIR"],
        latest_render_fn=app.config["PUSH_MANAGER"].latest_render_for,
        run_async=False,
    )


def test_uploads_frame_when_there_is_no_shared_media_folder(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside the HA add-on Tesserae shares no filesystem with HA, so the
    frame goes through HA's media upload API and the action is pointed at
    the id HA stored it under. Nothing is written to a local /media."""
    monkeypatch.delenv("TESSERAE_HA_INGRESS", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    _make_tag(app, "kitchen_tag", "ha-abc")
    _plant_render(app, "kitchen_tag", "deadbeef")
    calls: list[Any] = []
    uploads: list[Any] = []
    pub = _upload_publisher(app, calls, uploads)
    assert pub._shared_folder is False

    def no_local_write(_device_id: str, _src: Path) -> str:
        raise AssertionError("must not write a local media file")

    pub._write_media = no_local_write  # type: ignore[method-assign]
    pub.on_push()

    assert uploads == [
        (
            "media-source://media_source/local/tesserae",
            "kitchen_tag.png",
            b"\x89PNG\r\n\x1a\nfake",
            "image/png",
        )
    ]
    assert len(calls) == 1
    assert calls[0][2]["image"] == {
        "media_content_id": "media-source://media_source/local/tesserae/kitchen_tag.png",
        "media_content_type": "image/png",
    }
    # Unchanged frame: neither uploaded nor sent again.
    pub.on_push()
    assert len(uploads) == 1
    assert len(calls) == 1


def test_failed_upload_is_soft_and_retried(app: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    """HA refusing the upload (a non-admin token answers 401) must not crash
    the push loop or call the action; it warns once and tries again on the
    next push."""
    import urllib.error

    monkeypatch.delenv("TESSERAE_HA_INGRESS", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    uploads: list[Any] = []
    denied = urllib.error.HTTPError("http://ha/upload", 401, "Unauthorized", None, None)  # type: ignore[arg-type]
    pub = _upload_publisher(app, calls, uploads, upload_error=denied)
    pub.on_push()  # no crash
    assert calls == []
    assert pub._media_warned is True
    assert "kitchen_tag" not in pub._last_sent

    status = pub.delivery_status("kitchen_tag")
    assert status is not None and status["state"] == "failed"
    assert "administrator" in status["error"]
    assert status["attempts"] == 1 and status["retry_at"] > status["at"]

    # Token fixed. A push for something else does not hammer the tag while
    # the failed frame waits out its backoff...
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    core.upload_media = lambda folder_id, filename, content, **_kw: f"{folder_id}/{filename}"  # type: ignore[attr-defined]
    pub.on_push()
    assert calls == []
    # ...and once the backoff has passed, the same frame goes out.
    pub._status["kitchen_tag"]["retry_at"] = 0
    pub.on_push()
    assert len(calls) == 1
    assert pub._media_warned is False
    assert pub.delivery_status("kitchen_tag")["state"] == "sent"  # type: ignore[index]


def test_unwritable_shared_folder_falls_back_to_upload(app: Flask, tmp_path: Path) -> None:
    """The add-on's media folder being read-only no longer strands the tag:
    the frame is uploaded through HA's API instead."""
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    uploads: list[Any] = []
    pub = _upload_publisher(app, calls, uploads)
    pub._shared_folder = True

    def boom(_device_id: str, _src: Path) -> str:
        raise PermissionError("[Errno 13] Permission denied: '/media/tesserae'")

    pub._write_media = boom  # type: ignore[method-assign]
    pub.on_push()
    assert len(uploads) == 1
    assert len(calls) == 1
    assert pub._media_warned is False


def test_no_shared_folder_leaves_local_media_alone(
    app: Flask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a shared folder the default /media is not Tesserae's, so the
    orphan sweep and device cleanup must not delete files under it."""
    monkeypatch.delenv("TESSERAE_HA_INGRESS", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    pub = _upload_publisher(app, [], [])
    pub._media_dir = tmp_path / "media" / "tesserae"
    pub._media_dir.mkdir(parents=True)
    stray = pub._media_dir / "someone_elses.png"
    stray.write_bytes(b"x")
    assert pub.prune_orphans() == 0
    pub.cleanup_device("someone_elses")
    assert stray.exists()


def test_configured_media_root_keeps_the_shared_folder_path(
    app: Flask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``app.opendisplay_media_root`` set to a mount of HA's media folder
    means write there, add-on or not."""
    monkeypatch.delenv("TESSERAE_HA_INGRESS", raising=False)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    root = tmp_path / "ha-media"
    app.config["SETTINGS_STORE"].patch_section("app", {"opendisplay_media_root": str(root)})
    _make_tag(app)
    _plant_render(app, "kitchen_tag")
    calls: list[Any] = []
    uploads: list[Any] = []
    pub = _upload_publisher(app, calls, uploads)
    assert pub._shared_folder is True
    pub.on_push()
    assert (root / "tesserae" / "kitchen_tag.png").exists()
    assert uploads == []
    assert len(calls) == 1


def test_telemetry_poll_records_heartbeat(app: Flask) -> None:
    """The telemetry poller pulls the tag's battery/signal/firmware from HA
    and feeds it through record_status_heartbeat, so the device's status
    cache shows it like any other device's heartbeat."""
    from app.opendisplay_ha import OpenDisplayHaTelemetryPoller

    _make_tag(app)
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    core.render_template = (  # type: ignore[attr-defined]
        lambda _t, timeout=10: (
            '{"fw_version": "1.4.2", "battery_pct": "88", "rssi": "-58", "temperature": "20"}'
        )
    )
    poller = OpenDisplayHaTelemetryPoller(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        run_async=False,
    )
    with app.app_context():
        assert poller.poll_once() == 1
    parsed = app.config["DEVICE_STATUS"]["kitchen_tag"]["parsed"]
    assert parsed["fw_version"] == "1.4.2"
    assert parsed["battery_pct"] == 88
    assert parsed["rssi"] == -58


def test_telemetry_poll_skips_without_ha_device_id(app: Flask) -> None:
    from app.opendisplay_ha import OpenDisplayHaTelemetryPoller

    _make_tag(app, ha_device_id="")
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    core.render_template = lambda _t, timeout=10: '{"battery_pct": "50"}'  # type: ignore[attr-defined]
    poller = OpenDisplayHaTelemetryPoller(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        run_async=False,
    )
    with app.app_context():
        assert poller.poll_once() == 0
    assert "kitchen_tag" not in app.config["DEVICE_STATUS"]


def test_telemetry_poll_asks_ha_nothing_without_a_linked_tag(app: Flask) -> None:
    """#553: with no tag linked, the poll still asked HA for the tag registry
    every 15 minutes. That is an admin-only request, so a non-admin token
    drew a 401 and an invalid-login line in HA's log each time."""
    from app.opendisplay_ha import OpenDisplayHaTelemetryPoller

    _make_tag(app, ha_device_id="")
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    asked: list[str] = []
    core.render_template = lambda t, timeout=10: asked.append(t) or "[]"  # type: ignore[attr-defined]
    core.request_json = lambda path, timeout=10: asked.append(path) or {}  # type: ignore[attr-defined]
    poller = OpenDisplayHaTelemetryPoller(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        run_async=False,
    )
    with app.app_context():
        assert poller.poll_once() == 0
    assert asked == []


def test_telemetry_poll_works_without_an_outer_app_context(app: Flask) -> None:
    """The poller runs on its own thread, where there is no app context.
    ha_core's ``render_template`` reads config through ``current_app``, so
    every query raised "Working outside of application context", was
    swallowed at DEBUG, and the integration silently never worked
    (production, 2026-08-22)."""
    from app.opendisplay_ha import OpenDisplayHaTelemetryPoller

    _make_tag(app)
    core = app.config["PLUGIN_REGISTRY"].get("ha_core").server_module
    core.render_template = (  # type: ignore[attr-defined]
        lambda _t, timeout=10: '{"fw_version": "1.4.2", "battery_pct": "88", "rssi": "-58"}'
    )
    poller = OpenDisplayHaTelemetryPoller(
        app=app,
        devices=app.config["DEVICE_REGISTRY"],
        settings=app.config["SETTINGS_STORE"],
        run_async=False,
    )

    # Deliberately NO ``with app.app_context()`` here: that is the thread's
    # real situation, and it is what used to fail.
    assert poller.poll_once() == 1
    assert app.config["DEVICE_STATUS"]["kitchen_tag"]["parsed"]["battery_pct"] == 88


# -- tone, profile and Flat cells when Tesserae converts the colour (#782) --


def _png(img: Any) -> bytes:
    import io

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _gradient(w: int = 80, h: int = 40) -> Any:
    """Colour and tone in both directions, so every ink and every step of
    the pipeline has something to act on."""
    from PIL import Image

    img = Image.new("RGB", (w, h))
    for x in range(w):
        for y in range(h):
            img.putpixel((x, y), (x * 255 // (w - 1), 200 - y * 4, 60 + y * 3))
    return img


def _plant_png(app: Flask, device_id: str, digest: str, data: bytes, **info: Any) -> None:
    (app.config["RENDERS_DIR"] / f"{digest}.png").write_bytes(data)
    app.config["PUSH_MANAGER"]._latest_renders[device_id] = {"composition_digest": digest, **info}


def _sent_bytes(media: Path, device_id: str = "kitchen_tag") -> bytes:
    return (media / "tesserae" / f"{device_id}.png").read_bytes()


def _save_profile(app: Flask, slug: str, **parts: Any) -> None:
    """A profile of the user's own: the bundled Spectra 6 one with the
    given tone or edges."""
    import dataclasses

    from app.palette_profiles import PaletteProfileStore, bundled_profile

    base = bundled_profile("paperlesspaper-spectra6")
    assert base is not None
    profile = dataclasses.replace(base, slug=slug, name=slug, bundled=False, **parts)
    PaletteProfileStore(app.config["DATA_ROOT"]).save(profile)


@pytest.mark.parametrize(
    "gamut", ["mono", "bwr_3", "bwy_3", "bwry_4", "spectra_6", "acep_7colour", "gray_4", "gray_16"]
)
@pytest.mark.parametrize("dither", ["floyd-steinberg", "atkinson", "bayer-8x8", "none"])
def test_untouched_tone_reduces_exactly_as_the_bare_call_did(gamut: str, dither: str) -> None:
    """The new reduction with nothing set is the old one, byte for byte,
    for every palette a tag can have and every Dither choice."""
    from app.quantizer import quantize_for_gamut_to_png, toned_for_gamut_to_png

    src = _png(_gradient())
    old = quantize_for_gamut_to_png(src, gamut=gamut, dither=dither)  # type: ignore[arg-type]
    assert toned_for_gamut_to_png(src, gamut=gamut, dither=dither) == old  # type: ignore[arg-type]
    # Neutral values spelled out, and a mask that holds nothing, change nothing.
    from PIL import Image

    neutral = {
        "contrast": 1.0,
        "saturation": 1.0,
        "_profile_tone": {"exposure": 0, "s_curve": 0},
        "_profile_edges": {
            "smoothing_radius": 0,
            "preserve_line_art": False,
            "protect_native_colours": 0,
        },
    }
    assert (
        toned_for_gamut_to_png(
            src,
            gamut=gamut,
            dither=dither,  # type: ignore[arg-type]
            settings=neutral,
            flat_mask=Image.new("L", (80, 40), 0),
        )
        == old
    )


@pytest.mark.parametrize("gamut", ["mono", "bwry_4", "spectra_6", "gray_4"])
@pytest.mark.parametrize("dither", ["floyd-steinberg", "none"])
@pytest.mark.parametrize("mount", ["landscape", "portrait", "underscan"])
def test_an_untouched_tag_is_sent_the_bytes_it_was_sent_before(
    app: Flask, tmp_path: Path, gamut: str, dither: str, mount: str
) -> None:
    """After the upgrade a tag with untouched settings gets the same file
    and keeps the same "already sent" key, so nothing is sent again. A
    bundled profile, which the device page fills in by itself, and a cell
    map with no Flat cell do not count as touched."""
    from app.quantizer import apply_underscan, quantize_for_gamut_to_png, rotate_png

    _make_tag(app)
    if mount == "portrait":
        _set_panel(app, "kitchen_tag", 40, 80, "portrait", gamut=gamut)
        src = _png(_gradient(40, 80))
    else:
        extra = {"underscan": 6} if mount == "underscan" else {}
        _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut=gamut, **extra)
        src = _png(_gradient())
    _patch_cfg(
        app,
        "kitchen_tag",
        colour_conversion="tesserae",
        dither=dither,
        palette_profile_slug="paperlesspaper-spectra6",
    )
    cells = [{"x": 0, "y": 0, "w": 40, "h": 40, "nearest": False}]
    _plant_png(app, "kitchen_tag", "grad02", src, dither_regions=cells)
    media = tmp_path / "media"
    pub = _publisher(app, media, [])
    pub.on_push()

    # What the sender did before this change, step for step.
    quarters = 3 if mount == "portrait" else 0
    underscan = 6 if mount == "underscan" else 0
    old = rotate_png(src, quarters=quarters)
    if underscan:
        old = apply_underscan(old, underscan=underscan)
    old = quantize_for_gamut_to_png(old, gamut=gamut, dither=dither)  # type: ignore[arg-type]
    assert _sent_bytes(media) == old
    # The panel stores its palette under the canonical name.
    stored = app.config["DEVICE_REGISTRY"].get("kitchen_tag").panel["gamut"]
    old_key = f"grad02:{quarters}:{underscan}:0:{stored}"
    if dither != "floyd-steinberg":
        old_key += f":{dither}"
    assert pub._last_sent["kitchen_tag"] == old_key


@pytest.mark.parametrize(
    ("setting", "value"), [("contrast", 1.8), ("contrast", 0.6), ("saturation", 2.0)]
)
def test_contrast_and_saturation_change_the_frame_and_send_it_again(
    app: Flask, tmp_path: Path, setting: str, value: float
) -> None:
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="spectra_6")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    _plant_png(app, "kitchen_tag", "grad03", _png(_gradient()))
    calls: list[Any] = []
    media = tmp_path / "media"
    pub = _publisher(app, media, calls)
    pub.on_push()
    before = _sent_bytes(media)

    _patch_cfg(app, "kitchen_tag", **{setting: value})
    pub.on_push()
    assert len(calls) == 2
    after = _sent_frame(media)
    assert _sent_bytes(media) != before
    # Still only the tag's own inks.
    from app.quantizer import palette_for_gamut

    assert {c for _n, c in after.getcolors(maxcolors=100000)} <= set(palette_for_gamut("spectra_6"))

    # Back at 1.0 the frame is the first one again.
    _patch_cfg(app, "kitchen_tag", **{setting: 1.0})
    pub.on_push()
    assert len(calls) == 3
    assert _sent_bytes(media) == before


def test_contrast_firms_up_greys_on_a_two_ink_tag(app: Flask, tmp_path: Path) -> None:
    """A light grey beside a dark one: dithered, each is a scatter of dots.
    With enough contrast each is pushed to white or black before the
    dither and stays clean."""
    from PIL import Image

    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="mono")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    img = Image.new("RGB", (80, 40), (215, 215, 215))
    img.paste((40, 40, 40), (40, 0, 80, 40))
    _plant_png(app, "kitchen_tag", "grey02", _png(img))
    media = tmp_path / "media"
    pub = _publisher(app, media, [])
    pub.on_push()
    sent = _sent_frame(media)
    assert len(sent.crop((0, 0, 40, 40)).getcolors()) == 2
    assert len(sent.crop((40, 0, 80, 40)).getcolors()) == 2

    _patch_cfg(app, "kitchen_tag", contrast=2.5)
    pub.on_push()
    sent = _sent_frame(media)
    assert sent.crop((0, 0, 40, 40)).getcolors() == [(1600, (255, 255, 255))]
    assert sent.crop((40, 0, 80, 40)).getcolors() == [(1600, (0, 0, 0))]


@pytest.mark.parametrize(
    "part",
    [
        {"tone": {"exposure": 40}},
        {"tone": {"exposure": -40}},
        {"tone": {"s_curve": 60}},
        {"edges": {"smoothing_radius": 2}},
        {"edges": {"preserve_line_art": True}},
        {"edges": {"protect_native_colours": 48}},
    ],
)
def test_the_profiles_tone_and_edges_reach_the_tag(
    app: Flask, tmp_path: Path, part: dict[str, dict[str, Any]]
) -> None:
    """Exposure, the S-curve and the edge handling of a profile of the
    user's own change the frame; the bundled profile it was forked from,
    whose tone is neutral, does not."""
    from app.palette_profiles.schema import EdgeSettings, ToneSettings

    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="spectra_6")
    _patch_cfg(
        app,
        "kitchen_tag",
        colour_conversion="tesserae",
        palette_profile_slug="paperlesspaper-spectra6",
    )
    # Hard edges and near-white for the edge steps, on top of the gradient.
    img = _gradient()
    for x in range(10, 70):
        for y in range(4, 12):
            img.putpixel((x, y), (232, 232, 232))
        img.putpixel((x, 20), (0, 0, 0))
    _plant_png(app, "kitchen_tag", "grad04", _png(img))
    calls: list[Any] = []
    media = tmp_path / "media"
    pub = _publisher(app, media, calls)
    pub.on_push()
    before = _sent_bytes(media)

    kwargs: dict[str, Any] = {}
    if "tone" in part:
        kwargs["tone"] = ToneSettings(**part["tone"])
    if "edges" in part:
        kwargs["edges"] = EdgeSettings(**part["edges"])
    _save_profile(app, "my-tag", **kwargs)
    _patch_cfg(app, "kitchen_tag", palette_profile_slug="my-tag")
    pub.on_push()
    assert len(calls) == 2
    assert _sent_bytes(media) != before


def test_a_profiles_measured_colours_are_not_sent_to_the_tag(app: Flask, tmp_path: Path) -> None:
    """Home Assistant matches each pixel to an ink by its nominal colour,
    so the frame keeps the nominal palette whatever profile is picked."""
    from app.quantizer import palette_for_gamut

    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="spectra_6")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    _plant_png(app, "kitchen_tag", "grad05", _png(_gradient()))
    media = tmp_path / "media"
    calls: list[Any] = []
    pub = _publisher(app, media, calls)
    pub.on_push()
    before = _sent_bytes(media)
    _patch_cfg(app, "kitchen_tag", palette_profile_slug="paperlesspaper-legacy-spectra6")
    pub.on_push()
    assert len(calls) == 1
    assert _sent_bytes(media) == before
    colours = {c for _n, c in _sent_frame(media).getcolors(maxcolors=100000)}
    assert colours <= set(palette_for_gamut("spectra_6"))


def _flat_left_half(w: int, h: int) -> list[dict[str, Any]]:
    return [
        {"x": 0, "y": 0, "w": w // 2, "h": h, "nearest": True},
        {"x": w // 2, "y": 0, "w": w - w // 2, "h": h, "nearest": False},
    ]


def test_a_flat_cell_is_sent_without_dither(app: Flask, tmp_path: Path) -> None:
    """A cell set to Flat takes the nearest ink; the cell beside it keeps
    the tag's dither. Setting the cell sends the frame again."""
    from PIL import Image

    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="mono")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    grey = _png(Image.new("RGB", (80, 40), (100, 100, 100)))
    _plant_png(app, "kitchen_tag", "grey03", grey)
    calls: list[Any] = []
    media = tmp_path / "media"
    pub = _publisher(app, media, calls)
    pub.on_push()
    assert len(_sent_frame(media).crop((0, 0, 40, 40)).getcolors()) == 2

    _plant_png(app, "kitchen_tag", "grey03", grey, dither_regions=_flat_left_half(80, 40))
    pub.on_push()
    assert len(calls) == 2
    sent = _sent_frame(media)
    assert sent.crop((0, 0, 40, 40)).getcolors() == [(1600, (0, 0, 0))]
    assert len(sent.crop((40, 0, 80, 40)).getcolors()) == 2

    # With Dither set to None the whole frame is nearest ink already.
    _patch_cfg(app, "kitchen_tag", dither="none")
    pub.on_push()
    assert _sent_frame(media).getcolors() == [(3200, (0, 0, 0))]


def test_a_flat_cell_follows_the_turn_and_the_inset(app: Flask, tmp_path: Path) -> None:
    """A portrait dashboard is turned onto the tag's landscape surface:
    its left half becomes the bottom half there, and the Flat cell goes
    with it. An underscan insets the cell with the picture."""
    from PIL import Image

    _make_tag(app)
    _set_panel(app, "kitchen_tag", 40, 80, "portrait", gamut="mono")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae")
    grey = _png(Image.new("RGB", (40, 80), (100, 100, 100)))
    _plant_png(app, "kitchen_tag", "grey04", grey, dither_regions=_flat_left_half(40, 80))
    media = tmp_path / "media"
    pub = _publisher(app, media, [])
    pub.on_push()
    sent = _sent_frame(media)
    assert sent.size == (80, 40)
    assert sent.crop((0, 20, 80, 40)).getcolors() == [(1600, (0, 0, 0))]
    assert len(sent.crop((0, 0, 80, 20)).getcolors()) == 2

    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="mono", underscan=8)
    grey = _png(Image.new("RGB", (80, 40), (100, 100, 100)))
    _plant_png(app, "kitchen_tag", "grey05", grey, dither_regions=_flat_left_half(80, 40))
    pub.on_push()
    sent = _sent_frame(media)
    # Inside the inset: the left half flat, the right half dithered.
    assert sent.crop((8, 8, 40, 32)).getcolors() == [(32 * 24, (0, 0, 0))]
    assert len(sent.crop((40, 8, 72, 32)).getcolors()) == 2


@pytest.mark.parametrize("conversion", ["ha", None])
def test_tone_and_flat_cells_do_nothing_while_home_assistant_converts(
    app: Flask, tmp_path: Path, conversion: str | None
) -> None:
    """A tag whose colour Home Assistant converts gets the composition as
    it was, whatever tone is set, and is not sent it again."""
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="spectra_6")
    if conversion:
        _patch_cfg(app, "kitchen_tag", colour_conversion=conversion)
    src = _png(_gradient())
    _plant_png(app, "kitchen_tag", "grad06", src)
    calls: list[Any] = []
    media = tmp_path / "media"
    pub = _publisher(app, media, calls)
    pub.on_push()
    assert _sent_bytes(media) == src
    assert pub._last_sent["kitchen_tag"] == "grad06:0:0:0:ha"

    _save_profile(app, "my-tag")
    _patch_cfg(
        app,
        "kitchen_tag",
        contrast=2.0,
        saturation=2.0,
        dither="none",
        palette_profile_slug="my-tag",
    )
    _plant_png(app, "kitchen_tag", "grad06", src, dither_regions=_flat_left_half(80, 40))
    pub.on_push()
    assert len(calls) == 1
    assert _sent_bytes(media) == src
    assert "dither_mode" not in calls[0][2]


def test_a_full_colour_tag_is_not_toned(app: Flask, tmp_path: Path) -> None:
    """A panel with no ink palette is sent the composition, as before."""
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="rgb24")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae", contrast=2.0)
    src = _png(_gradient())
    _plant_png(app, "kitchen_tag", "grad07", src)
    media = tmp_path / "media"
    _publisher(app, media, []).on_push()
    assert _sent_bytes(media) == src


def test_a_tone_value_out_of_range_or_unreadable_is_held_in(app: Flask, tmp_path: Path) -> None:
    _make_tag(app)
    _set_panel(app, "kitchen_tag", 80, 40, "landscape", gamut="spectra_6")
    _patch_cfg(app, "kitchen_tag", colour_conversion="tesserae", contrast="loud", saturation=None)
    _plant_png(app, "kitchen_tag", "grad08", _png(_gradient()))
    media = tmp_path / "media"
    pub = _publisher(app, media, [])
    pub.on_push()
    assert pub._last_sent["kitchen_tag"] == "grad08:0:0:0:waveshare_e6"
    _patch_cfg(app, "kitchen_tag", contrast=99)
    pub.on_push()
    top = _sent_bytes(media)
    _patch_cfg(app, "kitchen_tag", contrast=2.5)
    pub.on_push()
    assert _sent_bytes(media) == top


def test_the_tag_kind_offers_contrast_and_saturation_at_neutral_defaults(app: Flask) -> None:
    schema = app.config["DEVICE_REGISTRY"].get("opendisplay_ha").config_schema
    for name in ("contrast", "saturation"):
        assert schema[name]["default"] == 1.0
        assert schema[name]["group"] == "Tone"
    # The Dither setting stays: it is what the reduction reads.
    assert schema["dither"]["default"] == "floyd-steinberg"
    assert not schema["dither"].get("retired")
