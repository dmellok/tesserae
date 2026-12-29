"""Calibration tab: colour test-pattern routes on Settings → Devices.

Covers the two endpoints wired to the new Calibration tab:

* ``GET /settings/devices/<id>/test-pattern/preview.png``, returns raw
  PNG bytes for the pattern picker's inline preview;
* ``POST /settings/devices/<id>/test-pattern`` sends the pattern through
  the device's renderer and transport, using nominal colours for ink tests.

Orientation calibration lives in :mod:`test_calibration` (unit) and is
mounted at the same routes it always was; this suite covers the new
routes only.
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from flask import Flask
from PIL import Image

from app.main import REPO_ROOT, create_app
from app.push import PushResult


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    a.config["TESTING"] = True
    return a


def _sign_in(client) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


def _register_device(client, device_id: str = "esp32_demo", kind: str = "esp32_client") -> str:
    resp = client.post(
        "/settings/devices/add",
        data={"id": device_id, "kind": kind},
        follow_redirects=False,
    )
    assert resp.status_code == 302, f"device add failed: {resp.status_code} {resp.data!r}"
    return device_id


def test_preview_returns_png_for_known_device(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    resp = client.get(f"/settings/devices/{dev}/test-pattern/preview.png?pattern=palette_swatches")
    assert resp.status_code == 200
    assert resp.mimetype == "image/png"
    assert resp.headers.get("Cache-Control") == "no-store"
    # Body decodes as a valid image at some sensible size.
    from io import BytesIO

    img = Image.open(BytesIO(resp.data))
    assert img.format == "PNG"
    assert img.size[0] > 0 and img.size[1] > 0


def test_preview_404s_for_unknown_device(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.get(
        "/settings/devices/no_such_device/test-pattern/preview.png?pattern=palette_swatches"
    )
    assert resp.status_code == 404


def test_preview_400s_for_unknown_pattern(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    resp = client.get(
        f"/settings/devices/{dev}/test-pattern/preview.png?pattern=not-a-real-pattern"
    )
    assert resp.status_code == 400


def test_preview_defaults_to_palette_swatches(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    # No ``pattern`` param falls back to palette_swatches instead of erroring.
    resp = client.get(f"/settings/devices/{dev}/test-pattern/preview.png")
    assert resp.status_code == 200
    assert resp.mimetype == "image/png"


def test_send_invokes_push_image(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    # Install the mock after device registration; devices_add rebuilds
    # the transport + push manager, so an earlier install gets clobbered.
    pm = MagicMock()
    pm.push_image.return_value = PushResult(status="sent", page_id="tp.png", composition_digest="d")
    app.config["PUSH_MANAGER"] = pm
    resp = client.post(
        f"/settings/devices/{dev}/test-pattern",
        data={"pattern": "palette_swatches"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    # Redirects back to the Calibration tab so muscle memory holds.
    assert resp.location.endswith(f"/settings/devices/{dev}/calibration")
    # push_image was called with the device id + a test-pattern label.
    pm.push_image.assert_called_once()
    call_kwargs = pm.push_image.call_args.kwargs
    assert call_kwargs["device_id"] == dev
    assert call_kwargs["source_label"].startswith("test-pattern:palette_swatches:")
    # First positional arg is the PNG bytes.
    (payload,) = pm.push_image.call_args.args
    assert isinstance(payload, bytes) and payload[:8] == b"\x89PNG\r\n\x1a\n"


def test_send_solid_fill_forwards_color_index(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    pm = MagicMock()
    pm.push_image.return_value = PushResult(status="sent", page_id="tp.png", composition_digest="d")
    app.config["PUSH_MANAGER"] = pm
    resp = client.post(
        f"/settings/devices/{dev}/test-pattern",
        data={"pattern": "solid_fill", "color_index": "3"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    (payload,) = pm.push_image.call_args.args
    # Payload is the palette-red solid fill; sampling the top-left pixel
    # (i.e. anywhere) picks up the exact E6 red.
    from io import BytesIO

    from app.quantizer import WAVESHARE_E6_PALETTE

    img = Image.open(BytesIO(payload)).convert("RGB")
    assert img.getpixel((0, 0)) == WAVESHARE_E6_PALETTE[3]


def test_e1004_calibration_sends_native_inks_only_for_swatches_and_fills(app: Flask) -> None:
    """Check the bytes delivered to the panel, including the E6 reserved nibble."""
    from io import BytesIO

    from app.test_patterns import build_pattern

    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client, "frame", "seeed_reterminal_e1004")
    route = f"/settings/devices/{dev}"
    client.post(f"{route}/palette/apply", data={"slug": "paperlesspaper-spectra6"})
    manager = app.config["PUSH_MANAGER"]

    def frame() -> bytes:
        latest = manager.latest_render_for(dev)
        return (app.config["RENDERS_DIR"] / latest["filename"]).read_bytes()

    client.post(f"{route}/test-pattern", data={"pattern": "palette_swatches"})
    packed = frame()
    # The first quarter is well clear of all six labels.
    row = b"".join(bytes([ink * 17]) * 100 for ink in (0, 1, 2, 3, 5, 6))
    assert len(packed) == 960000
    assert packed[: 400 * len(row)] == row * 400

    # Even legacy calibration and non-neutral renderer controls must leave
    # the measurement alone. They still apply to a regular image push.
    app.config["SETTINGS_STORE"].update_item(
        "renderers", "esp32_bin__frame", {"calibrated": True, "saturation": 0.0}
    )
    client.post(f"{route}/test-pattern", data={"pattern": "solid_fill", "color_index": "3"})
    assert frame() == b"\x33" * 960000

    # Preview estimates the profile's red, independent of the tone sliders.
    preview = client.get(
        f"{route}/test-pattern/preview.png?pattern=solid_fill&color_index=3&exposure=60"
    )
    assert Image.open(BytesIO(preview.data)).getpixel((0, 0)) == (0x62, 0x20, 0x1E)
    red = build_pattern("solid_fill", 1200, 1600, color_index=3)
    assert manager.push_image(red, source_label="photo", device_id=dev).status == "sent"
    assert len(set(frame())) > 1


def test_send_rejects_unknown_pattern(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    pm = MagicMock()
    app.config["PUSH_MANAGER"] = pm
    resp = client.post(
        f"/settings/devices/{dev}/test-pattern",
        data={"pattern": "bogus"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    pm.push_image.assert_not_called()


def test_send_404s_for_unknown_device(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    resp = client.post(
        "/settings/devices/no_such_device/test-pattern",
        data={"pattern": "palette_swatches"},
        follow_redirects=False,
    )
    # No 404 template on the settings side; the route flashes + redirects
    # to /settings/devices so the user gets the flash on the next render.
    assert resp.status_code == 302
    assert "/settings/devices" in resp.location


def test_preview_reflects_applied_profile_palette(app: Flask) -> None:
    # v0.67.5: when a profile is applied, the palette-swatch preview
    # should paint that profile's palette rather than the built-in
    # gamut default.
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    client.post(
        f"/settings/devices/{dev}/palette/apply",
        data={"slug": "boeber-spectra6"},
    )
    resp = client.get(f"/settings/devices/{dev}/test-pattern/preview.png?pattern=palette_swatches")
    assert resp.status_code == 200
    from io import BytesIO

    img = Image.open(BytesIO(resp.data)).convert("RGB")
    # Boeber's red = #EA4843. Sample near the top of the red swatch
    # (fourth swatch on a 6-colour E6 layout).
    swatch_w = img.width // 6
    r = img.getpixel((3 * swatch_w + swatch_w // 4, 2))
    assert r == (0xEA, 0x48, 0x43)


def test_preview_exposure_query_shifts_grayscale(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    baseline = client.get(
        f"/settings/devices/{dev}/test-pattern/preview.png?pattern=grayscale_ramp"
    ).data
    bumped = client.get(
        f"/settings/devices/{dev}/test-pattern/preview.png?pattern=grayscale_ramp&exposure=60"
    ).data
    assert baseline != bumped


def test_calibration_page_renders(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    resp = client.get(f"/settings/devices/{dev}/calibration")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # Breadcrumb + at least one pattern option landed in the DOM.
    assert "Calibration" in body
    assert "Palette swatches" in body
    assert "Send to panel" in body
    # The device page links here, and does not carry the patterns itself.
    page = client.get(f"/settings/devices/{dev}").get_data(as_text=True)
    assert f"/settings/devices/{dev}/calibration" in page
    assert "Send to panel" not in page


# ---- v0.69.14 fixes -------------------------------------------------


def _upload_png(client, device_id: str, name: str = "test.png"):
    """Post a tiny PNG to the custom-image upload endpoint."""
    from io import BytesIO

    buf = BytesIO()
    Image.new("RGB", (10, 10), (255, 0, 0)).save(buf, format="PNG")
    buf.seek(0)
    return client.post(
        f"/settings/devices/{device_id}/test-pattern/custom-image/upload",
        data={"image": (buf, name)},
        content_type="multipart/form-data",
        follow_redirects=False,
    )


def test_custom_image_upload_redirect_lands_on_the_calibration_page(app: Flask) -> None:
    """After uploading, the redirect lands back on the device's own
    calibration page (the card-era equivalent of staying expanded on
    the Calibration tab)."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    resp = _upload_png(client, dev)
    assert resp.status_code == 302
    assert resp.location.endswith(f"/settings/devices/{dev}/calibration")


def test_custom_image_delete_redirect_keeps_card_expanded(app: Flask) -> None:
    """Same fix applied to the delete endpoint: the card should stay
    open after removing a custom image."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    _upload_png(client, dev)
    resp = client.post(
        f"/settings/devices/{dev}/test-pattern/custom-image/delete",
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.location.endswith(f"/settings/devices/{dev}/calibration")


def test_send_test_pattern_redirect_keeps_card_expanded(app: Flask) -> None:
    """Same fix on the Send-to-panel POST: sending a pattern shouldn't
    collapse the calibration tab on the redirect."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    pm = MagicMock()
    pm.push_image.return_value = PushResult(
        status="sent", page_id="test-pattern:palette_swatches:esp32_demo", error=None
    )
    app.config["PUSH_MANAGER"] = pm
    resp = client.post(
        f"/settings/devices/{dev}/test-pattern",
        data={"pattern": "palette_swatches"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.location.endswith(f"/settings/devices/{dev}/calibration")


def test_device_page_is_scoped_to_one_device(app: Flask) -> None:
    """Each device page carries only its own combined form; a second
    registered device never leaks its fields into the first's page."""
    client = app.test_client()
    _sign_in(client)
    _register_device(client, "dev_alpha")
    _register_device(client, "dev_beta")
    body = client.get("/settings/devices/dev_alpha").get_data(as_text=True)
    assert 'id="device-dev_alpha-combined"' in body
    assert 'id="device-dev_beta-combined"' not in body
    assert 'action="/settings/devices/dev_alpha/save"' in body
    assert 'action="/settings/devices/dev_beta/save"' not in body


def test_preview_slug_query_previews_candidate_profile(app: Flask) -> None:
    """Bug C: the preview endpoint accepts ``?slug=<slug>`` to preview
    a profile before the user hits Apply. The saved slug on the device
    is irrelevant when the query overrides."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    # No profile applied on this device. Request a preview with an
    # explicit slug override; the palette-swatch preview should paint
    # the overridden profile's palette rather than the built-in gamut.
    resp = client.get(
        f"/settings/devices/{dev}/test-pattern/preview.png"
        "?pattern=palette_swatches&slug=boeber-spectra6"
    )
    assert resp.status_code == 200
    from io import BytesIO

    img = Image.open(BytesIO(resp.data)).convert("RGB")
    # Boeber's red = #EA4843. Same shape as the applied-profile test.
    swatch_w = img.width // 6
    r = img.getpixel((3 * swatch_w + swatch_w // 4, 2))
    assert r == (0xEA, 0x48, 0x43)


def test_preview_empty_slug_query_hides_applied_profile(app: Flask) -> None:
    """``?slug=`` (empty) explicitly asks for the built-in default so
    the user can preview 'no profile' without unapplying first."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    client.post(
        f"/settings/devices/{dev}/palette/apply",
        data={"slug": "boeber-spectra6"},
    )
    # Applied Boeber; now preview with slug="" (explicit no-profile).
    resp = client.get(
        f"/settings/devices/{dev}/test-pattern/preview.png?pattern=palette_swatches&slug="
    )
    assert resp.status_code == 200
    from io import BytesIO

    from app.quantizer import WAVESHARE_E6_PALETTE

    img = Image.open(BytesIO(resp.data)).convert("RGB")
    # Should be the built-in E6 red (WAVESHARE_E6_PALETTE[3]), not
    # Boeber's #EA4843, because ?slug= explicitly overrode.
    swatch_w = img.width // 6
    r = img.getpixel((3 * swatch_w + swatch_w // 4, 2))
    assert r == WAVESHARE_E6_PALETTE[3]


def test_devices_page_has_no_nested_form_tags(app: Flask) -> None:
    """A ``<form>`` start tag seen while another form is open is dropped
    by the HTML5 parser and its buttons silently re-own to the enclosing
    form. The device card therefore hoists its action forms (combined
    save, orientation calibrate) as empty elements above the tab panels
    and points buttons at them via ``form=""``. Guard both page states:
    nesting anywhere on the page breaks whichever form comes first."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)
    for url in (
        f"/settings/devices/{dev}",
        f"/settings/devices/{dev}?calibrating={dev}",
        f"/settings/devices/{dev}/calibration",
        f"/settings/devices?opened={dev}",
    ):
        body = client.get(url).get_data(as_text=True)
        depth = 0
        for tag in re.findall(r"</?form\b", body):
            depth += 1 if tag == "<form" else -1
            assert 0 <= depth <= 1, f"nested <form> tag in {url}"
        assert depth == 0, f"unbalanced <form> tags in {url}"


def test_orientation_card_buttons_target_calibrate_forms(app: Flask) -> None:
    """The orientation-card send button and the 1-4 answer buttons must
    associate with the hoisted calibrate forms, not sit as bare submit
    buttons that would fall through to the combined save."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)

    body = client.get(f"/settings/devices/{dev}").get_data(as_text=True)
    assert f'id="device-{dev}-calibrate"' in body
    assert f'action="/settings/devices/{dev}/calibrate"' in body
    assert f'form="device-{dev}-calibrate"' in body

    body = client.get(f"/settings/devices/{dev}?calibrating={dev}").get_data(as_text=True)
    assert f'id="device-{dev}-calibrate-apply"' in body
    assert f'action="/settings/devices/{dev}/calibrate/apply"' in body
    assert body.count(f'form="device-{dev}-calibrate-apply"') == 4


def test_preset_controls_stay_associated_with_the_combined_form(app: Flask) -> None:
    """Every control that edits a combined-save field must resolve to that
    form, including ones that are never submitted.

    The sleep interval renders as a preset ``<select>`` plus a hidden
    number input. The select carries no ``name`` (picking a preset copies
    its value into the input), so it used to rely on sitting inside the
    ``<form>`` element for the page to attribute its change event. Once
    the card's fields moved to ``form=""`` association, that stopped being
    true: choosing a preset changed the value with nothing hearing about
    it, the save bar never appeared, and the edit looked ignored until the
    operator touched some other field (#260)."""
    client = app.test_client()
    _sign_in(client)
    dev = _register_device(client)

    body = client.get(f"/settings/devices/{dev}").get_data(as_text=True)
    combined = f'form="device-{dev}-combined"'
    select = re.search(rf'<select[^>]*id="device-{dev}-sleep_interval_s-preset"[^>]*>', body)
    assert select is not None, "the sleep interval should render as a preset control"
    assert combined in select.group(0)
    # The input it writes into has to point at the same form, or the
    # value never reaches the save at all.
    number = re.search(r'<input[^>]*name="sleep_interval_s"[^>]*>', body)
    assert number is not None and combined in number.group(0)
