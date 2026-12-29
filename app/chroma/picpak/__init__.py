"""PicPak photo mode. Wire format shared with firmware/main/chroma.h."""

from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path
from typing import Any

from flask import Flask
from PIL import Image

from app.chroma import LIMITS, Profile, load_profile, render_pixels
from app.device_loader import Device
from app.device_service import PICPAK_CHROMA_KINDS
from app.state.settings_store import SettingsStore

MAGIC = b"PPC1"
HEADER = struct.Struct("<4sc3xI")
PAYLOAD = 400 * 300 // 2
# Profiles A and C share the same physical shades.
WIRE_PANEL = {"A": "A", "B": "B", "C": "A"}
DEFAULTS = {"mode": "standard", "panel": "A", "exposure": 0, "contrast": 100, "saturation": 100}


def supported(device: Device | None, status: dict[str, Any]) -> bool:
    if device is None or device.kind_of not in PICPAK_CHROMA_KINDS:
        return False
    panel = device.panel or {}
    parsed = status.get("parsed")
    version = parsed.get("picpak_chroma") if isinstance(parsed, dict) else None
    return (
        type(version) is int
        and version == 1
        and (panel.get("w"), panel.get("h")) in ((400, 300), (300, 400))
        and panel.get("gamut") == "bwry_4"
    )


def options(store: SettingsStore, device_id: str) -> dict[str, Any]:
    raw = store.get_for_runtime("devices", device_id, [{"name": "picpak_chroma"}])
    saved = raw.get("picpak_chroma")
    if not isinstance(saved, dict) or saved.get("panel") not in tuple(WIRE_PANEL):
        return dict(DEFAULTS)
    result = dict(DEFAULTS)
    result["panel"] = saved["panel"]
    if saved.get("mode") == "photo":
        result["mode"] = "photo"
    for key, (low, high) in LIMITS.items():
        value = saved.get(key)
        if type(value) is int and low <= value <= high:
            result[key] = value
    return result


def active_photo_options(
    device: Device, status: dict[str, Any], store: SettingsStore
) -> dict[str, Any] | None:
    """The mode used for the next frame requires both firmware support and opt-in."""
    if not supported(device, status):
        return None
    saved = options(store, device.id)
    return saved if saved["mode"] == "photo" else None


# Wire numbers match firmware/main/display_mode.h. Higher revisions win,
# with the server breaking a tie if both ends changed while disconnected.
SPEEDS = ("5s", "10s", "native", "photo")
MAX_REVISION = 2147483646


def speed_for_mode(mode: str, current: int) -> int:
    """Keep the four-colour speed when firmware offers only a format choice."""
    if mode == "photo":
        return 3
    return 2 if current == 3 else current


def display(data: dict[str, Any]) -> tuple[int, int] | None:
    mode, rev = data.get("picpak_mode"), data.get("picpak_rev")
    if type(mode) is int and 0 <= mode < 4 and type(rev) is int and 0 <= rev <= MAX_REVISION:
        return mode, rev
    return None


def saved_display(store: SettingsStore, device_id: str) -> tuple[int, int] | None:
    return display((store.get_section("devices") or {}).get(device_id) or {})


def publish_display(app: Flask, device: Device) -> None:
    from app.device_service import device_config_doc, mqtt_config_payload

    if device.transport == "relay":
        publisher = app.config.get("RELAY_PUBLISHER")
        if publisher is not None:
            publisher.on_config_change(device.id)
    elif device.transport == "mqtt" and device.config_topic:
        transport = app.config.get("MQTT_TRANSPORT")
        if transport is not None:
            store = app.config["SETTINGS_STORE"]
            doc = device_config_doc(store, device)
            values = {key: doc[key] for key in ("sleep_interval_s",) if key in doc}
            try:
                transport.publish(
                    device.config_topic,
                    mqtt_config_payload(store, device, values),
                    qos=1,
                    retain=True,
                )
            except RuntimeError:
                app.logger.warning("PicPak display sync deferred for %s", device.id)


def receive_display(app: Flask, device: Device, parsed: dict[str, Any]) -> bool:
    """Adopt a portal change once. Return whether the frame format changed."""
    from app.chroma import check_encoder
    from app.device_service import CONFIG_SAVE_LOCK

    reported = display(parsed)
    if reported is None or not supported(device, {"parsed": parsed}):
        return False
    store = app.config["SETTINGS_STORE"]
    with CONFIG_SAVE_LOCK:
        saved = saved_display(store, device.id)
        current = options(store, device.id)
        mode, rev = reported
        if saved is not None and rev <= saved[1]:
            # The server wins ties, including choices made on pre-sync firmware.
            mode, rev = saved
            speed = speed_for_mode(current["mode"], mode)
            if speed != mode:
                mode, rev = speed, min(rev + 1, MAX_REVISION)
        elif saved is None and rev == 0 and current["mode"] == "photo":
            mode, rev = 3, 1

        if mode == 3:
            # A portal edit bypasses Calibration. A restored server can also
            # have a saved Photo choice but no longer have a working encoder.
            try:
                check_encoder()
            except RuntimeError as exc:
                mode = saved[0] if saved and saved[0] != 3 else 2
                rev = min(rev + 1, MAX_REVISION)
                app.logger.warning("PicPak %s stays in four colours. %s", device.id, exc)

        target = "photo" if mode == 3 else "standard"
        changed: bool = current["mode"] != target
        if changed or saved != (mode, rev):
            store.update_item(
                "devices",
                device.id,
                {
                    "picpak_mode": mode,
                    "picpak_rev": rev,
                    "picpak_chroma": dict(current, mode=target),
                },
            )
        elif saved == reported:
            return False
    publish_display(app, device)
    return changed


def profile(panel: str) -> Profile:
    if panel not in WIRE_PANEL:
        raise ValueError("Invalid PicPak calibration")
    return load_profile(Path(__file__).parent, panel)


def swatches(panel: str) -> tuple[str, ...]:
    return tuple(profile(panel).data["indexed_colors"])


def swatch_chart(panel: str, width: int, height: int, inset: int = 0) -> bytes:
    """An indexed PNG keeps the physical shade numbers through rotation and flipping."""
    chart = Image.new("P", (width, height), 1)
    chart.putpalette(b"".join(bytes.fromhex(c[1:]) for c in swatches(panel)))
    w, h = width - 2 * inset, height - 2 * inset
    xs = [inset + (i * w + 3) // 4 for i in range(5)]
    ys = [inset + (i * h + 3) // 4 for i in range(5)]
    for row in range(4):
        for col in range(4):
            chart.paste(row * 4 + col, (xs[col], ys[row], xs[col + 1], ys[row + 1]))
    output = io.BytesIO()
    chart.save(output, "PNG")
    return output.getvalue()


def encode(image: Image.Image, options: dict[str, Any], *, vflip: bool) -> bytes:
    panel = options["panel"]
    if options.get("swatches"):
        import numpy as np

        from app.chroma.dbs import Frame

        if image.mode != "P":
            raise ValueError("Chroma swatches require indexed pixels")
        pixels = Frame(np.asarray(image)).pack(vflip=vflip)
    else:
        pixels = render_pixels(image, profile(panel), options, vflip=vflip)
    # Include the panel ID in the checksum. Never send waveforms over the network.
    prefix = HEADER.pack(MAGIC, WIRE_PANEL[panel].encode("ascii"), 0)[:8]
    return prefix + struct.pack("<I", zlib.crc32(pixels, zlib.crc32(prefix))) + pixels


def unpack(artifact: bytes) -> tuple[str, bytes]:
    if len(artifact) != HEADER.size + PAYLOAD:
        raise ValueError("Invalid Chroma frame size")
    magic, panel, crc = HEADER.unpack_from(artifact)
    pixels = artifact[HEADER.size :]
    if (
        magic != MAGIC
        or panel not in (b"A", b"B")
        or artifact[5:8] != bytes(3)
        or zlib.crc32(pixels, zlib.crc32(artifact[:8])) != crc
    ):
        raise ValueError("Invalid Chroma frame")
    return panel.decode("ascii"), pixels
