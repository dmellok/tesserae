"""Custom waveforms (experimental): the two switches, the stock-set upload,
the table offer on /frame, and the hold-coded frame of a partial refresh.

The stock set here is the synthetic one from test_waveforms (no real
waveform data); ``aligned=True`` plus a VCOM bit makes it shaped like the
reTerminal E1002's, the one panel this has run on.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest
from flask import Flask

from app import waveform_service, waveforms
from app.main import REPO_ROOT, create_app
from tests.test_waveforms import _swing, fake_set_73

DEVICE = "study_e1002"
FRAME_BYTES = 800 * 480 // 2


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


@pytest.fixture
def stock_set() -> bytes:
    return _swing(fake_set_73(aligned=True), 1)


def _paired(app: Flask, device_id: str = DEVICE):
    client = app.test_client()
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "device_id": device_id,
                "kind": "seeed_reterminal_e1002",
                "panel_w": 800,
                "panel_h": 480,
                "fw_version": "99.0.0",
            }
        ),
    )
    return client, resp.get_json()["device_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _status(client, token: str, set_digest: str | None, device_id: str = DEVICE) -> dict:
    block: dict = {"schema": 1, "class": "s6-800", "count": 0, "last": "no_offer"}
    if set_digest:
        block["set"] = set_digest
    resp = client.post(
        f"/api/v1/device/{device_id}/status",
        headers={**_auth(token), "Content-Type": "application/json"},
        data=json.dumps({"fw_version": "99.0.0", "waveform": block}),
    )
    assert resp.status_code == 200
    return resp.get_json()


def _switch(app: Flask, on: bool = True) -> None:
    app.config["SETTINGS_STORE"].patch_section("experiments", {"custom_waveforms": on})


def _opt_in(app: Flask, device_id: str = DEVICE) -> None:
    app.config["SETTINGS_STORE"].update_item("devices", device_id, {"custom_waveforms": True})


def _upload(client, token: str, raw: bytes, device_id: str = DEVICE):
    return client.post(
        f"/api/v1/device/{device_id}/waveform/set",
        headers={
            **_auth(token),
            "Content-Type": "application/octet-stream",
            "X-Tesserae-Waveform-Set": waveforms.set_digest(raw),
        },
        data=raw,
    )


def _frame_bytes(fill: int, patch: int | None = None) -> bytes:
    """A 4bpp frame of one colour, optionally with a block of another."""
    buf = bytearray([(fill << 4) | fill]) * FRAME_BYTES
    if patch is not None:
        for row in range(100, 140):
            start = row * 400 + 50
            buf[start : start + 60] = bytes([(patch << 4) | patch]) * 60
    return bytes(buf)


def _seed_frame(app: Flask, data: bytes, device_id: str = DEVICE) -> str:
    digest = hashlib.sha256(data).hexdigest()[:16]
    (Path(app.config["RENDERS_DIR"]) / f"{digest}.bin").write_bytes(data)
    app.config["PUSH_MANAGER"]._latest_renders[device_id] = {
        "digest": digest,
        "ext": "bin",
        "filename": f"{digest}.bin",
        "renderer_id": "esp32_bin",
        "timestamp": time.time(),
        "composition_digest": "comp",
        "preview_digest": "prev",
    }
    return digest


def _frame(client, token: str, on_glass: str | None = None, device_id: str = DEVICE) -> dict:
    headers = _auth(token)
    if on_glass:
        headers["If-None-Match"] = f'"{on_glass}"'
    resp = client.get(f"/api/v1/device/{device_id}/frame", headers=headers)
    assert resp.status_code == 200
    return resp.get_json()


def _ready(app: Flask, stock_set: bytes):
    """A device that is switched on, opted in, and has uploaded its set."""
    client, token = _paired(app)
    _switch(app)
    _opt_in(app)
    digest = waveforms.set_digest(stock_set)
    assert _status(client, token, digest)["waveform"] == {"enabled": True, "want_set": digest}
    assert _upload(client, token, stock_set).status_code == 200
    return client, token, digest


# ---- off unless both switches are on ---------------------------------------


def test_the_switch_is_off_by_default_and_says_what_it_risks():
    from app import experiments

    assert experiments._DEFAULTS["custom_waveforms"] is False
    row = next(r for r in experiments.CATALOG if r["name"] == "custom_waveforms")
    text = (row["label"] + " " + row["description"]).lower()
    assert "at your own risk" in text
    assert "not responsible" in text and "damage" in text


def test_nothing_changes_for_a_device_until_both_switches_are_on(app, stock_set):
    client, token = _paired(app)
    digest = waveforms.set_digest(stock_set)
    _seed_frame(app, _frame_bytes(1))

    # Capable firmware, both switches off.
    assert "waveform" not in _status(client, token, digest)
    assert "waveform" not in _frame(client, token)
    assert _upload(client, token, stock_set).status_code == 403

    # Server-wide switch on, device not opted in.
    _switch(app)
    assert "waveform" not in _status(client, token, digest)
    assert "waveform" not in _frame(client, token)
    assert _upload(client, token, stock_set).status_code == 403

    # Device opted in, server-wide switch off again.
    _opt_in(app)
    _switch(app, False)
    assert "waveform" not in _status(client, token, digest)
    assert _upload(client, token, stock_set).status_code == 403


def test_a_device_that_does_not_advertise_the_capability_is_left_alone(app):
    client, token = _paired(app)
    _switch(app)
    _opt_in(app)
    resp = client.post(
        f"/api/v1/device/{DEVICE}/status",
        headers={**_auth(token), "Content-Type": "application/json"},
        data=json.dumps({"fw_version": "1.68.0"}),
    )
    assert "waveform" not in resp.get_json()


# ---- the stock set ----------------------------------------------------------


def test_the_server_asks_for_a_set_once_and_keeps_it_out_of_renders(app, stock_set):
    client, token, digest = _ready(app, stock_set)
    # Held now: no second ask.
    assert _status(client, token, digest)["waveform"] == {"enabled": True}
    stored = list(Path(app.config["RENDERS_DIR"]).parent.glob("waveforms/*/*.set"))
    assert [p.read_bytes() for p in stored] == [stock_set]
    assert not list(Path(app.config["RENDERS_DIR"]).glob("*.set"))


def test_a_new_temperature_band_means_a_new_set_is_asked_for(app, stock_set):
    client, token, _ = _ready(app, stock_set)
    other = "0123456789abcdef"
    assert _status(client, token, other)["waveform"] == {"enabled": True, "want_set": other}


@pytest.mark.parametrize("raw", [b"", bytes(800), b"\xff" * 800, bytes(799)])
def test_a_bad_read_is_refused(app, raw):
    client, token = _paired(app)
    _switch(app)
    _opt_in(app)
    assert _upload(client, token, raw).status_code == 400


def test_an_oversized_or_mislabelled_upload_is_refused(app, stock_set):
    client, token = _paired(app)
    _switch(app)
    _opt_in(app)
    assert _upload(client, token, stock_set + b"\x00").status_code == 413
    resp = client.post(
        f"/api/v1/device/{DEVICE}/waveform/set",
        headers={**_auth(token), "X-Tesserae-Waveform-Set": "0000000000000000"},
        data=stock_set,
    )
    assert resp.status_code == 400


def test_another_devices_token_cannot_upload_or_fetch(app, stock_set):
    client, token, _ = _ready(app, stock_set)
    _, other_token = _paired(app, "other_e1002")
    assert _upload(client, other_token, stock_set).status_code == 403
    _seed_frame(app, _frame_bytes(1))
    offer = _frame(client, token)["waveform"]
    assert client.get(offer["table_url"], headers=_auth(other_token)).status_code == 403
    assert client.get(offer["table_url"]).status_code == 401


# ---- the offer --------------------------------------------------------------


def test_a_fast_full_offer_names_a_table_built_from_the_devices_own_set(app, stock_set):
    client, token, digest = _ready(app, stock_set)
    _seed_frame(app, _frame_bytes(1))
    body = _frame(client, token)
    offer = body["waveform"]
    built = waveforms.build_fast_full(stock_set)
    assert offer == {
        "schema": 1,
        "mode": "fast_full",
        "table": built.digest,
        "base_set": digest,
        "table_url": f"/api/v1/device/{DEVICE}/waveform/table/{built.digest}",
        "pwr": built.pwr.hex(),
        "vdcs": built.vdcs,
        "budget": 10,
    }
    # The normal frame is still there: the device falls back to it.
    assert "/renders/" in body["url"]
    table = client.get(offer["table_url"], headers=_auth(token))
    assert table.status_code == 200
    assert table.data == built.table
    assert hashlib.sha256(table.data).hexdigest()[:16] == offer["table"]


def test_no_offer_while_the_devices_current_set_is_not_held(app, stock_set):
    client, token, _ = _ready(app, stock_set)
    _seed_frame(app, _frame_bytes(1))
    _status(client, token, "0123456789abcdef")  # the panel moved to another band
    assert "waveform" not in _frame(client, token)


def test_no_offer_when_no_recipe_fits_the_set(app):
    # Stock-shaped, but with a VCOM swing in its first row: refused, not guessed.
    odd = _swing(fake_set_73(aligned=True), 0)
    client, token, _ = _ready(app, odd)
    _seed_frame(app, _frame_bytes(1))
    assert "waveform" not in _frame(client, token)


def test_a_small_change_over_the_frame_on_the_glass_is_offered_as_a_partial(app, stock_set):
    client, token, _ = _ready(app, stock_set)
    old = _seed_frame(app, _frame_bytes(1))
    new_bytes = _frame_bytes(1, patch=5)
    new = _seed_frame(app, new_bytes)
    offer = _frame(client, token, on_glass=old)["waveform"]
    assert offer["mode"] == "partial"
    assert offer["over"] == old
    assert offer["frame_url"] == f"/api/v1/device/{DEVICE}/waveform/frame/{new}/{old}"

    held = client.get(offer["frame_url"], headers=_auth(token))
    assert held.status_code == 200
    assert len(held.data) == FRAME_BYTES
    changed = [i for i, b in enumerate(held.data) if b != 0x44]
    assert len(changed) == 40 * 60  # exactly the block that changed
    assert all(held.data[i] == 0x55 for i in changed)
    assert all(new_bytes[i] == 0x55 for i in changed)


def test_a_partial_is_not_offered_without_a_known_or_similar_base(app, stock_set):
    client, token, _ = _ready(app, stock_set)
    old = _seed_frame(app, _frame_bytes(1))
    _seed_frame(app, _frame_bytes(1, patch=5))
    # The device did not say what it shows.
    assert _frame(client, token)["waveform"]["mode"] == "fast_full"
    # It shows a frame the server no longer has.
    assert _frame(client, token, on_glass="feedfacefeedface")["waveform"]["mode"] == "fast_full"
    # Nearly everything changes: a full refresh is the honest choice.
    _seed_frame(app, _frame_bytes(3))
    assert _frame(client, token, on_glass=old)["waveform"]["mode"] == "fast_full"


def test_hold_frame_pixel_rules():
    new = bytes([0x11, 0x15, 0x51, 0x55, 0x23])
    old = bytes([0x11, 0x11, 0x11, 0x11, 0x23])
    held, share = waveform_service.hold_frame(new, old)
    assert held == bytes([0x44, 0x45, 0x54, 0x55, 0x44])
    assert share == 4 / 10
    # Sizes differ, or a code that is not one of the six colours: no partial.
    assert waveform_service.hold_frame(new, old[:-1]) is None
    assert waveform_service.hold_frame(bytes([0x14]), bytes([0x11])) is None
    assert waveform_service.hold_frame(bytes([0x11]), bytes([0x17])) is None


# ---- opting out -------------------------------------------------------------


def test_the_opt_in_is_offered_only_to_a_capable_device_with_the_switch_on(app, stock_set):
    client, token = _paired(app)
    page = f"/settings/devices/{DEVICE}"
    assert b"custom_waveforms" not in client.get(page).data
    _switch(app)
    assert b"custom_waveforms" not in client.get(page).data  # firmware has not advertised it
    _status(client, token, None)
    html = client.get(page).data.decode()
    assert 'name="custom_waveforms"' in html
    assert "at your own risk" in html.lower()
    assert "not responsible for any damage" in html.lower()
    assert "confirm(" in html


def _save(client, checked: bool):
    data = {"sleep_interval_s": "60", "button_wake_s": "0", "custom_waveforms__present": "1"}
    if checked:
        data["custom_waveforms"] = "on"
    return client.post(f"/settings/devices/{DEVICE}/save", data=data)


def test_saving_the_device_page_opts_in_and_opting_out_deletes_the_sets(app, stock_set):
    client, token = _paired(app)
    _switch(app)
    store = app.config["SETTINGS_STORE"]

    def stored() -> dict:
        return (store.get_section("devices") or {}).get(DEVICE) or {}

    assert _save(client, True).status_code in (200, 302)
    assert stored().get("custom_waveforms") is True

    digest = waveforms.set_digest(stock_set)
    _status(client, token, digest)
    assert _upload(client, token, stock_set).status_code == 200
    sets = Path(app.config["RENDERS_DIR"]).parent / "waveforms"
    assert list(sets.glob("*/*.set"))

    assert _save(client, False).status_code in (200, 302)
    assert "custom_waveforms" not in stored()
    assert not list(sets.glob("*/*.set"))
    assert "waveform" not in _status(client, token, digest)


def test_the_opt_in_cannot_be_saved_while_the_server_switch_is_off(app):
    client, _ = _paired(app)
    assert _save(client, True).status_code in (200, 302)
    stored = (app.config["SETTINGS_STORE"].get_section("devices") or {}).get(DEVICE) or {}
    assert "custom_waveforms" not in stored


def test_a_save_from_a_page_without_the_toggle_leaves_the_opt_in_alone(app):
    client, _ = _paired(app)
    _switch(app)
    _opt_in(app)
    resp = client.post(
        f"/settings/devices/{DEVICE}/save", data={"sleep_interval_s": "60", "button_wake_s": "0"}
    )
    assert resp.status_code in (200, 302)
    stored = (app.config["SETTINGS_STORE"].get_section("devices") or {}).get(DEVICE) or {}
    assert stored.get("custom_waveforms") is True
