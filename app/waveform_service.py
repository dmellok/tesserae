"""Custom waveform refresh for opted-in devices (EXPERIMENTAL, off by default).

A custom waveform can permanently damage an e-paper panel and voids its
warranty. This is use-at-your-own-risk: Tesserae is not responsible for
damage to a panel. Two switches must both be on before anything here acts:
the server-wide ``custom_waveforms`` switch, and the per-device opt-in the
operator confirms on the device page.

What the server does for an opted-in device:

1. asks it for the stock waveform set its panel is running (``want_set`` on
   ``/status``) and stores the upload under ``data/core/waveforms/<id>/``;
2. builds a table from that set (``app.waveforms``);
3. offers the table next to each frame (``waveform`` on ``/frame``), as a
   faster full refresh, or as a partial refresh when the frame on the glass
   is known: a second frame in which unchanged pixels carry the hold code.

The device makes the final call. Its firmware re-checks every table, keeps
the refresh budget, and uses the stock waveform whenever its panel is not
exactly in the state an offer assumes.

A stock set is the panel maker's data. It stays in this server's data
directory (never under ``renders``, which the LAN can read), is served to
nobody, and never appears in a log line.

Builds on "E-paper LUT research" by Jonas Niesner
(https://github.com/jonasniesner/epaper-lut-research); see ``app.waveforms``.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

from app import experiments, waveforms

logger = logging.getLogger(__name__)

SWITCH = "custom_waveforms"
SETTING = "custom_waveforms"
SCHEMA = 1
CLASS_S6_800 = waveforms.CLASS_S6_800

#: Pixel code with no waveform in the tables we build: the panel holds it.
HOLD_CODE = 0x4
_COLOUR_CODES = frozenset({0x0, 0x1, 0x2, 0x3, 0x5, 0x6})
#: A partial is offered only while at most this share of pixels changes;
#: beyond it a full refresh costs the same time and leaves nothing behind.
PARTIAL_MAX_CHANGED = 0.60
#: Stock sets kept per device: one per temperature band, with headroom.
MAX_SETS = 16

_DIGEST = re.compile(r"^[0-9a-f]{16}$")
_lock = threading.Lock()
_tables: dict[tuple[str, str], waveforms.BuiltTable | None] = {}


def advertised(body: Any) -> dict[str, Any] | None:
    """The ``waveform`` capability block of a heartbeat, or None."""
    if isinstance(body, (bytes, str)):
        try:
            body = json.loads(body)
        except (ValueError, TypeError):
            return None
    block = body.get("waveform") if isinstance(body, dict) else None
    if not isinstance(block, dict) or block.get("schema") != SCHEMA:
        return None
    if block.get("class") != CLASS_S6_800:
        return None
    return block


def switch_on(settings: Any) -> bool:
    return experiments.resolve(settings, SWITCH)


def opted_in(settings: Any, device_id: str) -> bool:
    """Both switches: the server-wide one and this device's own."""
    if not switch_on(settings):
        return False
    section = settings.get_section("devices") or {} if settings is not None else {}
    stored = section.get(device_id) if isinstance(section, dict) else None
    return isinstance(stored, dict) and stored.get(SETTING) is True


def _device_dir(data_dir: Path, device_id: str) -> Path:
    return Path(data_dir) / "waveforms" / re.sub(r"[^A-Za-z0-9_.-]", "_", device_id)


def has_set(data_dir: Path, device_id: str, digest: str) -> bool:
    return (
        bool(_DIGEST.match(digest or ""))
        and (_device_dir(data_dir, device_id) / f"{digest}.set").is_file()
    )


def load_set(data_dir: Path, device_id: str, digest: str) -> bytes | None:
    if not has_set(data_dir, device_id, digest):
        return None
    try:
        return (_device_dir(data_dir, device_id) / f"{digest}.set").read_bytes()
    except OSError:
        return None


def save_set(data_dir: Path, device_id: str, raw: bytes) -> waveforms.StockSet:
    """Validate and keep an uploaded stock set. Raises WaveformError."""
    stock = waveforms.inspect_stock_set(raw)
    folder = _device_dir(data_dir, device_id)
    with _lock:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{stock.digest}.set").write_bytes(bytes(raw))
        kept = sorted(folder.glob("*.set"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in kept[MAX_SETS:]:
            old.unlink(missing_ok=True)
            _tables.pop((device_id, old.stem), None)
        _tables.pop((device_id, stock.digest), None)
    logger.info("waveform: stored stock set %s for device=%s", stock.digest, device_id)
    return stock


def forget_device(data_dir: Path, device_id: str) -> None:
    """Drop everything held for a device (opt-out, or the device is removed)."""
    folder = _device_dir(data_dir, device_id)
    with _lock:
        for path in folder.glob("*.set") if folder.is_dir() else ():
            path.unlink(missing_ok=True)
        for key in [k for k in _tables if k[0] == device_id]:
            _tables.pop(key, None)


def table_for(data_dir: Path, device_id: str, set_digest: str) -> waveforms.BuiltTable | None:
    """The table built from one of this device's stored sets, or None when the
    set is not held or no recipe fits it."""
    key = (device_id, set_digest)
    with _lock:
        if key in _tables:
            return _tables[key]
    raw = load_set(data_dir, device_id, set_digest)
    if raw is None:
        return None
    try:
        built: waveforms.BuiltTable | None = waveforms.build_fast_full(raw)
    except waveforms.WaveformError as exc:
        logger.warning("waveform: no table for device=%s set=%s: %s", device_id, set_digest, exc)
        built = None
    with _lock:
        _tables[key] = built
    return built


def table_by_digest(data_dir: Path, device_id: str, table_digest: str) -> bytes | None:
    """Table bytes for a digest this device was offered."""
    if not _DIGEST.match(table_digest or ""):
        return None
    folder = _device_dir(data_dir, device_id)
    for path in folder.glob("*.set") if folder.is_dir() else ():
        built = table_for(data_dir, device_id, path.stem)
        if built is not None and built.digest == table_digest:
            return built.table
    return None


def hold_frame(new: bytes, old: bytes) -> tuple[bytes, float] | None:
    """``new`` with every pixel that already has its colour in ``old`` replaced
    by the hold code, and the share of pixels that change. None when the two
    frames cannot be compared (different sizes, or a code that is not one of
    the six colours, which would make a hold code ambiguous)."""
    if len(new) != len(old) or not new:
        return None
    ok = bytes((b >> 4) in _COLOUR_CODES and (b & 0x0F) in _COLOUR_CODES for b in range(256))
    if not all(ok[b] for b in set(new)) or not all(ok[b] for b in set(old)):
        return None
    out = bytearray(new)
    changed = 0
    for i, (n, o) in enumerate(zip(new, old, strict=True)):
        if n == o:
            out[i] = (HOLD_CODE << 4) | HOLD_CODE
            continue
        hi_same, lo_same = (n >> 4) == (o >> 4), (n & 0x0F) == (o & 0x0F)
        if hi_same:
            out[i] = (HOLD_CODE << 4) | (n & 0x0F)
        elif lo_same:
            out[i] = (n & 0xF0) | HOLD_CODE
        changed += 2 - hi_same - lo_same
    return bytes(out), changed / (len(new) * 2)


def status_envelope(
    settings: Any, data_dir: Path | None, device_id: str, body: Any
) -> dict[str, Any] | None:
    """The top-level ``waveform`` object of a ``/status`` reply, or None.

    Sent only to a device that advertises the capability AND is opted in, so
    every other device's reply is byte-identical to before."""
    block = advertised(body)
    if block is None or data_dir is None or not opted_in(settings, device_id):
        return None
    out: dict[str, Any] = {"enabled": True}
    digest = block.get("set")
    if (
        isinstance(digest, str)
        and _DIGEST.match(digest)
        and not has_set(data_dir, device_id, digest)
    ):
        out["want_set"] = digest
    return out


def frame_offer(
    *,
    settings: Any,
    data_dir: Path | None,
    renders_dir: Path | None,
    device_id: str,
    capability: Any,
    latest: dict[str, Any],
    on_glass: str,
) -> dict[str, Any] | None:
    """The ``waveform`` object of a ``/frame`` reply, or None.

    ``capability`` is the device's last advertised block; ``on_glass`` is the
    digest it sent as If-None-Match ("" when it sent none)."""
    block = advertised({"waveform": capability})
    if block is None or data_dir is None or not opted_in(settings, device_id):
        return None
    if latest.get("ext") != "bin":
        return None
    set_digest = block.get("set")
    if not isinstance(set_digest, str):
        return None
    built = table_for(data_dir, device_id, set_digest)
    if built is None:
        return None
    base = f"/api/v1/device/{device_id}/waveform"
    offer: dict[str, Any] = {
        "schema": SCHEMA,
        "mode": "fast_full",
        "table": built.digest,
        "base_set": built.base_set,
        "table_url": f"{base}/table/{built.digest}",
        "pwr": built.pwr.hex(),
        "vdcs": built.vdcs,
        "budget": built.budget,
    }
    new_digest = str(latest.get("digest") or "")
    if (
        renders_dir is not None
        and on_glass
        and on_glass != new_digest
        and on_glass.isalnum()
        and new_digest.isalnum()
    ):
        try:
            new = (Path(renders_dir) / f"{new_digest}.bin").read_bytes()
            old = (Path(renders_dir) / f"{on_glass}.bin").read_bytes()
        except OSError:
            return offer
        held = hold_frame(new, old)
        if held is not None and 0 < held[1] <= PARTIAL_MAX_CHANGED:
            offer["mode"] = "partial"
            offer["frame_url"] = f"{base}/frame/{new_digest}/{on_glass}"
            offer["over"] = on_glass
    return offer
