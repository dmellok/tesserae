"""HTTP API for TRMNL-compatible clients.

TRMNL clients (jailbroken Kindles running the KOReader trmnl-display
plugin, TRMNL devices, any BYOS-compatible client) poll
``GET /api/display`` on a fixed cadence and paint whatever PNG the
server hands back. Authentication is a per-device ``access-token``
header, the user generates it in Tesserae's Settings → Devices and
pastes it into the client's config. No MAC, no pairing flow, no MQTT.

Three endpoints:

* ``GET /api/display``, polled by every client on every wake. Returns
  ``{image_url, filename, refresh_rate, ...}`` pointing at the latest
  rendered frame for the device. Also captures the client's status
  headers (battery, RSSI, panel dims, firmware version) into the same
  ``DEVICE_STATUS`` cache the MQTT devices feed, so Settings → Devices
  shows freshness + battery uniformly.

* ``GET /api/setup/``, first-boot flow. Native TRMNL clients call it
  to exchange a MAC for a token; the KOReader plugin skips it. We
  respond with whatever token the request brought (or a generated one
  if pairing-style discovery makes sense later) so the client doesn't
  give up.

* ``POST /api/log/``, optional client-side diagnostics. Native TRMNLs
  use it; the KOReader plugin doesn't. We accept anything, log the
  body, and return 200.

Until the renderer + per-device latest-render map land, ``/api/display``
returns a server-generated test pattern at the client's requested
dimensions (read from ``png-width`` / ``png-height`` headers, like the
recon server). That keeps the flow demonstrable end-to-end while the
production pipeline integration comes together.
"""

from __future__ import annotations

import io
import json
import logging
import threading
import time
from typing import Any

from flask import Blueprint, Flask, Response, current_app, jsonify, request, url_for

from app import device_poll
from app.device_loader import Device, DeviceRegistry, drop_battery_readings
from app.discovery import record_trmnl_discovery
from app.render_signing import sign_render_query

logger = logging.getLogger(__name__)

bp = Blueprint("trmnl_api", __name__)

# Device kind id that the API recognises. Lookup goes
# ``access_token header → device manifest → kind_of`` so a device
# instance with a different kind_of can't be addressed via /api/display
# even if the user pasted its token somewhere by mistake.
TRMNL_KIND_ID = "trmnl_client"


# -- registry helpers ---------------------------------------------------


def _devices() -> DeviceRegistry:
    return current_app.config["DEVICE_REGISTRY"]  # type: ignore[no-any-return]


def _device_status() -> dict[str, dict[str, Any]]:
    return current_app.config["DEVICE_STATUS"]  # type: ignore[no-any-return]


def _is_trmnl_instance(dev: Device) -> bool:
    """True for a device instance on the TRMNL BYOS protocol: the bare
    ``trmnl_client`` kind or a hardware-catalog SKU on it (``trmnl_x``,
    ``seeed_xiao_75``). Matching on the kind id alone left every catalog
    SKU's instances unable to poll."""
    if dev.kind_of is None:
        return False
    if dev.kind_of == TRMNL_KIND_ID:
        return True
    from app.device_service import kind_protocol

    kind = _devices().devices.get(dev.kind_of)
    return kind is not None and kind_protocol(kind) == TRMNL_KIND_ID


def _kind_for_model(model: str | None) -> str:
    """The kind a freshly seen native TRMNL device is provisioned on: the
    hardware-catalog SKU on the TRMNL protocol whose ``protocol_config``
    ``model_header`` equals the ``Model`` header (case-insensitive), else
    the bare ``trmnl_client`` kind. A TRMNL X (``Model: x``) lands on
    ``trmnl_x`` and so starts on its 16-grey renderer."""
    wanted = (model or "").strip().lower()
    if not wanted:
        return TRMNL_KIND_ID
    from app.device_service import kind_protocol

    matches = []
    for dev in _devices().devices.values():
        if dev.kind_of is not None or dev.id == TRMNL_KIND_ID:
            continue
        if kind_protocol(dev) != TRMNL_KIND_ID:
            continue
        config = dev.manifest.get("protocol_config")
        header = config.get("model_header") if isinstance(config, dict) else None
        if isinstance(header, str) and header.strip().lower() == wanted:
            matches.append(dev.id)
    return min(matches) if matches else TRMNL_KIND_ID


def _device_by_token(token: str) -> Device | None:
    """Find a TRMNL device instance by its ``access_token``.

    Token comparison is case-sensitive constant-time-ish (we iterate
    every instance, not just on match), which is fine for the
    typical single-digit-instance count. ``secrets.compare_digest``
    isn't strictly necessary at this volume but using it keeps the
    code honest if the fleet grows."""
    import secrets

    if not token:
        return None
    matched: Device | None = None
    for dev in _devices().all():
        if not _is_trmnl_instance(dev):
            continue
        stored = dev.manifest.get("access_token")
        if not isinstance(stored, str) or not stored:
            continue
        if secrets.compare_digest(stored, token):
            matched = dev
            # Don't break, finish the scan so timing leaks nothing.
    return matched


def _device_by_mac(mac: str) -> Device | None:
    """Find a TRMNL device instance by its stored ``mac``.

    Matches Terminus's primary identity model: native TRMNL firmware
    always sends its MAC in the ``Id`` header, the access token is
    informational. We look up by MAC first (case-insensitive, the
    XIAO firmware sends uppercase + colons, KOReader users don't
    set this at all)."""
    if not mac:
        return None
    target = mac.upper()
    for dev in _devices().all():
        if not _is_trmnl_instance(dev):
            continue
        stored = dev.manifest.get("mac")
        if not isinstance(stored, str) or not stored:
            continue
        if stored.upper() == target:
            return dev
    return None


def _device_by_request() -> Device | None:
    """Resolve the requesting device using BYOS auth precedence.

    MAC first (``Id`` header) since that's what native TRMNL firmware
    uses as its primary identity, then access token as the fallback
    for KOReader and any client without a MAC."""
    mac = request.headers.get("Id") or request.headers.get("id") or ""
    if mac:
        device = _device_by_mac(mac)
        if device is not None:
            return device
    token = _request_token()
    if token:
        return _device_by_token(token)
    return None


def _public_render_fetch_allowed() -> bool:
    """Whether the gate serves a signed ``/renders/`` address to a caller
    outside the local network (the operator's opt-in)."""
    from app.auth import _public_rest_clients_enabled

    return _public_rest_clients_enabled()


def _caller_is_local() -> bool:
    """Whether this request comes from the local network (the fixed private
    ranges plus the operator's trusted networks), as the auth gate judges it.

    The BYOS contract trusts a MAC on its own, which is sound only where the
    caller has to be on the LAN to send one. From anywhere else a MAC is a
    guessable public identifier (the instance id even carries its last six
    digits), so the public paths below ask for the device's access token."""
    from app.auth import _is_private_client

    return _is_private_client()


def _token_matches(device: Device) -> bool:
    """Whether the request carries ``device``'s own access token."""
    import secrets

    stored = device.manifest.get("access_token")
    token = _request_token()
    if not isinstance(stored, str) or not stored or not token:
        return False
    return secrets.compare_digest(stored, token)


# A caller that is not on the local network may leave at most this many
# entries waiting in the Discovered strip. Entries are keyed by the MAC or
# token the caller chose, so without a bound anyone who can reach the port
# could fill the strip (and the process's memory) with invented devices.
_PUBLIC_DISCOVERY_CAP = 32


def _record_discovery(token: str) -> None:
    """Offer the calling client in Settings → Devices → Discovered."""
    cache = current_app.config.get("DISCOVERY_CACHE")
    if cache is None:
        return
    if not _caller_is_local() and len(cache) >= _PUBLIC_DISCOVERY_CAP:
        logger.warning(
            "trmnl: not listing the client at %s under Discovered: %d devices are "
            "already waiting there. Register or dismiss some first.",
            request.remote_addr,
            len(cache),
        )
        return
    record_trmnl_discovery(
        cache,
        token=token,
        headers=_headers_as_dict(),
        remote_addr=request.remote_addr,
    )


def _refuse_unproven(device: Device, endpoint: str) -> tuple[Response, int]:
    """403 for a caller outside the local network that named ``device`` by
    MAC without its access token. Says how to recover in the server log,
    since the device itself can only show a failure."""
    logger.warning(
        "trmnl: refused %s for device=%s from %s: the request came from outside the "
        "local network and did not carry the device's access token, and a MAC "
        "address alone is not proof of identity there. Pair the device again on "
        "the local network, or remove it under Settings → Devices and register it "
        "again from the Discovered list.",
        endpoint,
        device.id,
        request.remote_addr,
    )
    return (
        jsonify({"status": 403, "error": "Access token required from outside the local network."}),
        403,
    )


# Known TRMNL hardware models → panel pixel dimensions. The native
# firmware's ``buildSetupHeaders`` (see
# https://github.com/usetrmnl/trmnl-firmware/blob/main/lib/trmnl/src/api-client/request_headers.cpp)
# sends ``ID / Content-Type / FW-Version / Model`` on /api/setup; it
# does NOT include Width/Height (those land on /api/display). So we
# look up panel dims from the ``Model`` header at setup time instead
# of waiting for the first display poll, otherwise the device's
# stored panel size stays at the original-TRMNL 800x480 default and
# the composer designs at the wrong canvas size even though the
# rendered PNG comes out right (the /api/display path reads dims
# from the request headers).
#
# Models sourced from https://github.com/usetrmnl/trmnl-firmware
# (``include/config.h``, ``DEVICE_MODEL`` defines) and panel pixel
# counts from https://github.com/bitbank2/FastEPD (``BB_PANEL_*``
# entries in ``FastEPD.inl``). Add new entries as the lineup grows;
# unknown models fall through to the original-TRMNL default.
_TRMNL_MODEL_PANEL: dict[str, tuple[int, int]] = {
    # Original TRMNL (BOARD_OG and friends), 7.5" 800x480 e-paper.
    "TRMNL": (800, 480),
    "og": (800, 480),
    # TRMNL X (BOARD_TRMNL_X, BOARD_TRMNL_X_EPDIY), 13.3" 1872x1404.
    "x": (1872, 1404),
}


def _panel_dims_from_model(model: str | None) -> tuple[int, int]:
    """Resolve a panel pixel size from the ``Model`` header. Matches
    keys case-insensitively; unknown models default to the original
    TRMNL panel so legacy clients keep working unchanged."""
    if not model:
        return 800, 480
    key = model.strip()
    if key in _TRMNL_MODEL_PANEL:
        return _TRMNL_MODEL_PANEL[key]
    lowered = key.lower()
    if lowered in _TRMNL_MODEL_PANEL:
        return _TRMNL_MODEL_PANEL[lowered]
    return 800, 480


def _auto_provision_by_mac(mac: str) -> Device | None:
    """Auto-create a TRMNL instance for a fresh device polling with a
    novel MAC. Matches Terminus's first-touch behaviour, the device
    polls, the server creates a record, the device gets a frame on
    its very next iteration. Returns the new ``Device`` on success,
    ``None`` on auto-create failure (logged; caller falls back to
    the discovery-cache path)."""
    from app import device_service

    registry = current_app.config["DEVICE_REGISTRY"]
    data_root = current_app.config["DEVICE_DATA_ROOT"]
    renderers = current_app.config["RENDERER_REGISTRY"]

    mac_clean = "".join(c for c in mac.lower() if c.isalnum())
    instance_id = f"trmnl_{mac_clean[-6:]}" if mac_clean else "trmnl_new"
    model = request.headers.get("Model") or "TRMNL"
    # Width/Height headers are present on /api/display but not
    # /api/setup, so we look them up by Model. Width/Height still win
    # if a non-native client (e.g. KOReader with png-width / png-height
    # plumbed into setup) sends them, since the request is the source
    # of truth when it actually carries the data.
    panel_w_default, panel_h_default = _panel_dims_from_model(model)
    try:
        panel_w = int(
            request.headers.get("Width") or request.headers.get("png-width") or panel_w_default
        )
        panel_h = int(
            request.headers.get("Height") or request.headers.get("png-height") or panel_h_default
        )
    except ValueError:
        panel_w, panel_h = panel_w_default, panel_h_default
    result = device_service.create_instance(
        devices=registry,
        renderers=renderers,
        data_root=data_root,
        instance_id=instance_id,
        kind_id=_kind_for_model(model),
        name=model,
        panel_overrides={"w": panel_w, "h": panel_h},
        mac=mac,
        api_key_strength="native",
    )
    if not result.ok or result.device is None:
        logger.warning(
            "trmnl: auto-provision failed for mac=%s: %s",
            mac,
            result.error,
        )
        return None
    logger.info(
        "trmnl: auto-provisioned device %r (mac=%s, model=%r)",
        result.device.id,
        mac,
        request.headers.get("Model"),
    )
    return result.device


# -- request shape ------------------------------------------------------


def _request_token() -> str:
    """Pull the access token from the request headers, tolerating the
    handful of spellings BYOS clients use."""
    for k in ("access-token", "Access-Token", "Authorization"):
        v = request.headers.get(k)
        if v:
            # Authorization: Bearer <token>, strip the scheme if present.
            return v.removeprefix("Bearer ").strip()
    return ""


def _headers_as_dict() -> dict[str, str]:
    """Flatten request.headers to a plain dict for parse_status."""
    return dict(request.headers.items())


# Largest screen a BYOS client is expected to report (Kindle Scribe is
# 1860×2480). Anything past this is a garbage header, not a panel.
MAX_REPORTED_DIM = 4096


def _reported_panel_dims() -> tuple[int, int] | None:
    """The pixel buffer the client says it paints, or ``None`` when the
    request doesn't carry a usable size.

    Reads the BYOS-spec headers (``png-width`` / ``png-height`` for
    KOReader, ``Width`` / ``Height`` for native TRMNL firmware). Both
    halves must be present and parse to a positive size no larger than
    ``MAX_REPORTED_DIM``; a zero, negative, or absurd value is treated
    as no report rather than clamped, so it can never be adopted as a
    panel."""
    for w_key, h_key in (("png-width", "png-height"), ("Width", "Height")):
        raw_w = request.headers.get(w_key)
        raw_h = request.headers.get(h_key)
        if not raw_w or not raw_h:
            continue
        try:
            w, h = int(raw_w), int(raw_h)
        except ValueError:
            continue
        if 0 < w <= MAX_REPORTED_DIM and 0 < h <= MAX_REPORTED_DIM:
            return w, h
    return None


def _requested_panel_dims(device: Device) -> tuple[int, int]:
    """The dimensions the client wants the next placeholder at.

    Uses the size the client reported when it sent one, else the
    device's panel block. A second client on the same token with a
    different screen still gets a placeholder at its own size; the
    rendered frames themselves are shaped by the panel block, which
    follows the first client that reported (see
    ``_adopt_reported_panel``)."""
    reported = _reported_panel_dims()
    if reported is not None:
        return reported
    panel = device.panel or {}
    return int(panel.get("w") or 800), int(panel.get("h") or 480)


def _adopt_reported_panel(device: Device, w: int, h: int) -> bool:
    """Persist the client's reported pixel size onto the device panel,
    the first time a client reports one. Returns True when it wrote.

    BYOS clients declare the exact buffer they paint on every poll
    (KOReader sends ``png-width`` / ``png-height`` = the e-reader's
    physical screen, e.g. 758×1024 on a Paperwhite 2; native TRMNL
    firmware sends ``Width`` / ``Height``). The trmnl renderers need
    that as the panel's ``native_w / native_h`` so they can turn the
    composition onto the real screen: without it a portrait Kindle
    stretched every landscape frame across its long axis, which is
    exactly the squashed-landscape-into-portrait report.

    Adoption is a one-shot: once the panel block carries a native size
    (from this path, a manifest, or a hand edit) later polls leave it
    alone, so two clients of different sizes on one token don't take
    turns rewriting the file and reshaping each other's frames. The
    device card's panel settings are the place to change it after
    that. The composition dims are seeded at the same time to the
    reported pair ordered for the stored orientation, so "Rotation:
    90°" is an exact 90° turn of the composition onto the buffer
    rather than a letterboxed stretch; a canvas the user already
    changed away from the kind's defaults is left as it is.

    The instance's in-memory manifest is patched in place after the
    file write, so the next render's ``device_panel`` sees the native
    block without the registry pop + reload that a panel-settings save
    does (that reload is not safe against the background threads that
    iterate the registry, and this runs from a request thread).

    Best-effort: any failure leaves the stored panel untouched and is
    caught by the caller."""
    if not (0 < w <= MAX_REPORTED_DIM and 0 < h <= MAX_REPORTED_DIM):
        return False
    panel = device.panel or {}
    if panel.get("native_w") is not None or panel.get("native_h") is not None:
        return False
    from app.device_service import INSTANCE_FILE_LOCK

    with INSTANCE_FILE_LOCK:
        return _write_adopted_panel(device, w, h)


def _write_adopted_panel(device: Device, w: int, h: int) -> bool:
    """``_adopt_reported_panel``'s read-patch-write, under the instance-file lock."""
    inst_file = device.path
    try:
        raw = json.loads(inst_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    block = dict(raw.get("panel") or {})
    if block.get("native_w") is not None or block.get("native_h") is not None:
        return False
    # Seed the composition canvas to the reported pair ordered for the
    # stored orientation (landscape -> wide, portrait -> tall), unless
    # the user already changed the dims from the kind's defaults. The
    # renderer then turns that canvas onto the buffer (90° only when
    # the two disagree on aspect), so a landscape orientation on a
    # portrait Kindle seeds 1024×758 and a landscape TRMNL OG (800×480
    # buffer) keeps 800×480.
    defaults = _kind_default_panel_dims(device)
    try:
        cur_dims = (int(block["w"]), int(block["h"]))
    except (KeyError, TypeError, ValueError):
        cur_dims = None
    orientation = str(block.get("orientation") or "landscape").lower()
    if orientation.startswith("portrait"):
        desired = (h, w) if w > h else (w, h)
    else:
        desired = (h, w) if h > w else (w, h)
    if cur_dims is None or cur_dims == defaults or cur_dims in ((w, h), (h, w)):
        block["w"], block["h"] = desired
    block["native_w"], block["native_h"] = w, h
    raw["panel"] = block
    try:
        inst_file.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return False
    device.manifest["panel"] = dict(block)
    logger.info(
        "trmnl: adopted reported buffer %dx%d for device=%s (composition %dx%d)",
        w,
        h,
        device.id,
        int(block.get("w") or 0),
        int(block.get("h") or 0),
    )
    return True


def _kind_default_panel_dims(device: Device) -> tuple[int, int] | None:
    """The kind's shipped panel template dims, or None when the kind
    doesn't declare a panel (so ``_adopt_reported_panel`` can tell a
    still-default canvas from a deliberately custom one)."""
    registry = current_app.config.get("DEVICE_REGISTRY")
    if registry is None:
        return None
    kind = registry.devices.get(str(getattr(device, "kind_of", "") or ""))
    if kind is None:
        return None
    kind_panel = kind.manifest.get("panel") or {}
    try:
        return int(kind_panel["w"]), int(kind_panel["h"])
    except (KeyError, TypeError, ValueError):
        return None


# -- status capture -----------------------------------------------------


def _update_status_from_headers(device: Device) -> dict[str, Any]:
    """Run the device's ``parse_status`` against the request headers
    and cache the result, same as the MQTT subscribers do on every
    heartbeat. Returns the merged parsed dict so the caller can log it.

    Mirrors ``transport_wiring._subscribe_device_status``: parsed fields
    are merged over the prior cached dict (so a header-light poll doesn't
    blank the last-known battery / RSSI), and the HA discovery instance -
    if running, is notified so TRMNL clients show up in Home Assistant
    alongside MQTT devices with the same Battery / Signal / IP sensors."""
    from app.transport_wiring import merge_status_parsed

    payload = json.dumps(_headers_as_dict()).encode("utf-8")
    parsed = device.parse_status(payload)
    cache = _device_status()
    prev = dict(cache.get(device.id, {}).get("parsed", {}))
    drop_battery_readings(device, parsed, prev)  # "No battery (powered)", #704
    merged = merge_status_parsed(prev, parsed)
    received_at = time.time()
    cache[device.id] = {
        "received_at": received_at,
        "parsed": merged,
    }
    # Battery history: same hook the MQTT subscriber writes through, so
    # TRMNL poll-based devices accumulate the same drain-rate samples
    # the admin page + widget expect.
    #
    # Reads ``merged`` not ``parsed`` so the
    # ``merge_status_parsed``-derived ``battery_pct`` (from
    # ``battery_mv`` via the LiPo curve) is visible. TRMNL kit firmware
    # only sends the voltage header, so parse_status returns
    # ``battery_pct=None`` and the derivation runs during the merge.
    battery_history = current_app.config.get("BATTERY_HISTORY")
    if (
        battery_history is not None
        and "error" not in parsed
        and merged.get("battery_pct") is not None
    ):
        try:
            battery_history.record(
                device.id,
                pct=int(merged["battery_pct"]),
                battery_mv=(
                    int(merged["battery_mv"]) if merged.get("battery_mv") is not None else None
                ),
                timestamp=received_at,
            )
        except (TypeError, ValueError):
            pass
        except Exception:
            logger.exception("battery_history: record failed for %s", device.id)
    ha = current_app.config.get("HA_DISCOVERY")
    if ha is not None:
        try:
            ha.note_device_heartbeat(device.id, merged)
        except Exception:
            logger.exception("HA discovery: heartbeat notify failed for %s", device.id)
    return merged


def _follow_firmware_renderer(device: Device) -> Device:
    """Move the device onto the renderer its firmware can paint, when its
    kind ties renderers to firmware versions (``renderer_min_firmware``):
    the XIAO 7.5" TRMNL kind takes the 2-bit grey PNG from TRMNL firmware
    1.6.0 and the 1-bit PNG below it.

    Reads the raw ``FW-Version`` header that native TRMNL firmware sends on
    every poll, never the ``User-Agent`` fallback ``parse_status`` uses for
    KOReader, so a plugin version can't be mistaken for TRMNL firmware. On
    a move the cached frame (old format) is dropped and repainted, so the
    next poll collects the new one (the caller has already picked this
    poll's frame). Best-effort: any failure leaves the
    device as it was."""
    fw = request.headers.get("FW-Version")
    if not fw:
        return device
    try:
        from app import device_service

        result, changed = device_service.sync_renderer_for_firmware(
            devices=_devices(),
            renderers=current_app.config["RENDERER_REGISTRY"],
            data_root=current_app.config["DEVICE_DATA_ROOT"],
            instance_id=device.id,
            fw_version=fw,
        )
    except Exception:
        logger.exception("trmnl: firmware renderer sync failed for device=%s", device.id)
        return device
    if not changed or result.device is None:
        return device
    push_mgr = current_app.config.get("PUSH_MANAGER")
    if push_mgr is not None:
        try:
            push_mgr.invalidate_and_repaint(device.id)
        except Exception:
            logger.exception("trmnl: repaint after renderer move failed for device=%s", device.id)
    return result.device


# -- routes -------------------------------------------------------------


# The firmware reports why it woke in ``Update-Source``: "timer" for a scheduled
# poll, the GPIO wake source ("EXT0", "GPIO"...) for a press on its button.
BUTTON_WAKE_SOURCES = frozenset({"ext0", "ext1", "gpio", "button"})
# The firmware gives up on /api/display after 15 s, so answer before that.
BUTTON_STEP_WAIT_S = 10.0
BUTTON_RETRY_S = 5
_button_steps: dict[str, threading.Thread] = {}
_button_steps_lock = threading.Lock()


def _woken_by_button() -> bool:
    return (request.headers.get("Update-Source") or "").strip().lower() in BUTTON_WAKE_SOURCES


def _step_on_button_wake(device_id: str) -> bool:
    """Move the display to its next page because its button woke it. Returns
    False when the page is still rendering after ``BUTTON_STEP_WAIT_S``. A
    request that lands while a step is running (a client retry) joins it
    instead of skipping a page."""
    service = current_app.config.get("BUTTON_SERVICE")
    if service is None:
        return True
    app = current_app._get_current_object()  # type: ignore[attr-defined]

    def _run() -> None:
        try:
            with app.app_context():
                service.step(
                    device_id=device_id,
                    forward=True,
                    source="trmnl_button",
                    lock_timeout_s=20.0,
                    settle_max_s=45.0,
                )
        except Exception:
            logger.exception("trmnl: button step failed for device=%s", device_id)

    with _button_steps_lock:
        thread = _button_steps.get(device_id)
        if thread is None or not thread.is_alive():
            thread = threading.Thread(target=_run, name="tesserae-trmnl-button", daemon=True)
            _button_steps[device_id] = thread
            thread.start()
    thread.join(BUTTON_STEP_WAIT_S)
    return not thread.is_alive()


@bp.get("/api/display")
def display() -> Response | tuple[Response, int]:
    """Steady-state polling endpoint. The client polls; we hand back a
    JSON envelope pointing at the latest render artifact for the
    device the request identifies.

    Auth precedence matches Terminus's official BYOS contract: MAC
    address (``Id`` header) first, access token as a fallback. Native
    TRMNL firmware always sends the MAC; the token is informational
    on that path. KOReader doesn't send a MAC, so it stays
    token-authenticated."""
    device = _device_by_request()
    # If the polling device sent its MAC but we don't have a record
    # for it (common when the firmware cached a stale api_key in flash
    # and never re-calls /api/setup), auto-provision right here.
    # Terminus does the same: any MAC-bearing client polling /api/
    # display can self-register. The device's own stored token
    # doesn't matter on subsequent polls because MAC auth is primary.
    local = _caller_is_local()
    if device is None and local:
        # Only for a caller on the local network: creating a device, with a
        # fresh access token, for whoever sends a MAC is not something to
        # offer the internet. A remote first-time client lands in the
        # Discovered strip below and waits for the operator.
        mac = (request.headers.get("Id") or request.headers.get("id") or "").strip()
        if mac:
            device = _auto_provision_by_mac(mac)
    if device is not None and not local and not _token_matches(device):
        # Resolved by MAC alone (or by a MAC whose token is someone else's).
        # Answering would let a stranger who knows the MAC read what the
        # panel shows, rewrite its reported status and re-shape its panel.
        return _refuse_unproven(device, "/api/display")
    token = _request_token()  # Still used for the discovery-cache fallback below.
    if device is None:
        logger.info(
            "trmnl: rejected /api/display from %s (token=%r, ua=%r)",
            request.remote_addr,
            token[:8] + "…" if len(token) > 8 else token,
            request.headers.get("User-Agent"),
        )
        # Drop the unknown token into the discovery cache so the
        # Settings → Devices → Discovered strip can offer one-click
        # pairing, same UX as MQTT-side auto-discovery, just with
        # the token preserved (the user already has it on their
        # device; making them re-paste a fresh one would be silly).
        if token:
            _record_discovery(token)
        # Same status code TRMNL native uses for "unknown device".
        return (
            jsonify(
                {
                    "status": 404,
                    "error": "Unknown access token. Pair this device under Settings → Devices.",
                }
            ),
            404,
        )

    _update_status_from_headers(device)
    # ``refresh_rate`` is the next-poll cadence. The configured
    # ``refresh_rate_s`` is the ceiling; app.device_poll pulls it earlier
    # for the next projected dashboard change or a widget staleness hint,
    # reshapes it onto a wake-alignment grid, and stretches it to sleep
    # through a quiet window the device asked to sleep through. Same
    # decision the v1 REST path's ``next_poll_s`` uses. A fault anywhere
    # in that degrades to the static configured value.
    configured_refresh = _refresh_rate_for(device)
    try:
        refresh_rate = device_poll.next_poll_s(device, configured_s=configured_refresh)
    except Exception:
        logger.exception("trmnl: dynamic refresh_rate failed for device=%s", device.id)
        refresh_rate = configured_refresh
    w, h = _requested_panel_dims(device)
    reported = _reported_panel_dims()
    if reported is not None:
        # The client just told us the pixel buffer it paints. Persist it
        # as the panel's native dims (first report only) so the trmnl
        # renderers rotate the composition onto the real screen instead
        # of serving a frame the client's scaler then stretches out of
        # shape. A poll with no size headers adopts nothing: the panel
        # block's own dims are not a hardware fact. Best-effort: a
        # failure here must never break the poll.
        try:
            _adopt_reported_panel(device, *reported)
        except Exception:
            logger.exception("trmnl: panel adoption failed for device=%s", device.id)

    if _woken_by_button() and not _step_on_button_wake(device.id):
        # The next page is still being drawn: serve the current frame and have
        # the client come straight back for the new one.
        refresh_rate = BUTTON_RETRY_S

    # Real render path: PushManager records the most recent successful
    # publish per device. Serve that artifact (already on disk under
    # /renders/<digest>.<ext>) so the client paints exactly what the
    # composer last produced. Falls back to the size-matched placeholder
    # when nothing's been rendered yet, fresh install, post-restart
    # before the first scheduled push, etc., so the client still has
    # something to paint instead of looping on an error.
    push_mgr = current_app.config.get("PUSH_MANAGER")
    latest = push_mgr.latest_render_for(device.id) if push_mgr is not None else None
    if latest:
        # Signed the way ``/frame`` signs it (issue #151), so a client that
        # reaches this server over a public address (a tunnel or reverse
        # proxy forwarding the real client IP) can fetch the artifact:
        # ``/renders/`` is otherwise LAN / session only, and an unsigned URL
        # from here was a 403 for every such client (#622). The gate honours
        # the signature only with "Allow REST clients on public networks"
        # on; on a LAN the private-client check passes first and the query
        # is ignored. ``filename`` stays bare: it is what the client compares
        # to decide whether the frame changed, and a signature differs on
        # every poll.
        render_path = f"/renders/{latest['filename']}"
        image_url = f"{request.url_root.rstrip('/')}{render_path}"
        sig_query = sign_render_query(current_app.secret_key, render_path)
        if sig_query:
            image_url = f"{image_url}?{sig_query}"
        filename = latest["filename"]
        if not local and not _public_render_fetch_allowed():
            # The poll is answered, but the image fetch that follows will be
            # refused, and all the device can report is a 403 (#622).
            logger.warning(
                "trmnl: device=%s polled from %s, outside the local network, and its "
                "image fetch will be refused with 403. Turn on Settings → Server → "
                "Network & integrations → Allow REST clients on public networks, or "
                "add its network under Settings → System → Authentication → Trusted "
                "networks.",
                device.id,
                request.remote_addr,
            )
    else:
        image_url = url_for(
            "trmnl_api.placeholder_png",
            device_id=device.id,
            width=w,
            height=h,
            _external=True,
        )
        filename = f"placeholder-{device.id}-{w}x{h}.png"

    # After the frame for this poll is chosen, so a renderer move serves the
    # current frame once more and the repaint in the new format is waiting
    # for the next poll, rather than this one getting the placeholder.
    device = _follow_firmware_renderer(device)

    # One line per successful poll, so a poll can be matched to the render
    # it collected and the cadence it was told to come back on. Rejected
    # and unknown-token polls were already logged; this is the other half.
    logger.info(
        "trmnl: served /api/display to device=%s filename=%s refresh_rate=%s",
        device.id,
        filename,
        refresh_rate,
    )

    # Envelope shape matches Terminus's official /api/display response
    # so any TRMNL-compatible firmware reads the same fields it would
    # against the upstream BYOS server. Fields populated:
    #
    #   filename, image_url           render artefact
    #   image_url_timeout             HTTP timeout (0 = firmware default)
    #   refresh_rate                  next poll cadence in seconds
    #   special_function              "sleep" (deep-sleep until next poll;
    #                                 matches Terminus's default)
    #   firmware_url, firmware_version, update_firmware, reset_firmware
    #                                 OTA hooks; Tier 2 (#11) wires them
    #   maximum_compatibility         false = let firmware use modern
    #                                 features (partial refresh, etc.).
    #                                 Matches Terminus's per-device flag.
    #   friendly_id                   stable human-readable id
    manifest_friendly = device.manifest.get("friendly_id")
    friendly = manifest_friendly if isinstance(manifest_friendly, str) else device.id
    return jsonify(
        {
            "status": 0,
            "filename": filename,
            "image_url": image_url,
            "image_url_timeout": 0,
            "refresh_rate": refresh_rate,
            "special_function": "sleep",
            "firmware_url": "",
            "firmware_version": "",
            "update_firmware": False,
            "reset_firmware": False,
            "maximum_compatibility": False,
            "friendly_id": friendly,
        }
    )


@bp.get("/api/setup/")
@bp.get("/api/setup")
def setup() -> Response:
    """First-boot / pairing endpoint.

    Implements the official Terminus BYOS contract:

    * Device sends its MAC in the ``Id`` header.
    * Server looks up an existing device by MAC. If found, returns its
      api_key + friendly_id.
    * If not found, auto-creates a fresh TRMNL instance keyed by MAC,
      mints a high-entropy api_key + friendly_id, persists, and
      returns them.

    Result: a box-fresh TRMNL device that's been pointed at a Tesserae
    URL (via the firmware's captive portal) self-provisions on first
    boot. No admin click, no token typed into a config screen, no
    TRMNL mobile app, the user just sees the new device appear in
    Settings → Devices a few seconds after it joins WiFi.

    KOReader / Kindle callers that don't send a MAC fall back to the
    pre-0.44.1 path: token preserved if provided, discovery cache
    entry written, admin clicks Register. This stays the simplest
    flow for the type-the-token-on-the-Kindle case.
    """
    mac = (request.headers.get("Id") or request.headers.get("id") or "").strip()
    local = _caller_is_local()
    # Known device by MAC? Hand back its existing credentials: to anyone on
    # the local network, and elsewhere only to a caller that already holds
    # them, since this response *is* the access token.
    if mac:
        existing = _device_by_mac(mac)
        if existing is not None:
            if not local and not _token_matches(existing):
                refusal, status = _refuse_unproven(existing, "/api/setup")
                refusal.status_code = status
                return refusal
            api_key = str(existing.manifest.get("access_token") or "")
            manifest_friendly = existing.manifest.get("friendly_id")
            friendly = manifest_friendly if isinstance(manifest_friendly, str) else existing.id
            return _setup_response(api_key, friendly, existing.id)

    # Known device by token? (Rare on /api/setup; mostly KOReader.)
    token = _request_token()
    if token:
        existing = _device_by_token(token)
        if existing is not None:
            api_key = token
            manifest_friendly = existing.manifest.get("friendly_id")
            friendly = manifest_friendly if isinstance(manifest_friendly, str) else existing.id
            return _setup_response(api_key, friendly, existing.id)

    # Unknown device. If we have a MAC and the caller is on the local
    # network, auto-create a TRMNL instance: the device is implicitly
    # trusted there and the admin gets to see + manage it after the fact
    # rather than having to approve it up front. A caller from anywhere
    # else takes the discovery flow below and waits for that approval.
    if mac and local:
        new_device = _auto_provision_by_mac(mac)
        if new_device is not None:
            api_key = str(new_device.manifest.get("access_token") or "")
            manifest_friendly = new_device.manifest.get("friendly_id")
            friendly = manifest_friendly if isinstance(manifest_friendly, str) else new_device.id
            return _setup_response(api_key, friendly, new_device.id)

    # No MAC, or auto-create failed. Fall back to the discovery flow:
    # mint a token, record, hand it to the device, let admin
    # one-click Register from the Discovered strip.
    from app.device_service import generate_access_token

    registry = current_app.config.get("DEVICE_REGISTRY")
    if registry is None:
        api_key = "registry-unavailable"
        friendly = "unpaired"
    else:
        api_key = generate_access_token(registry)
        _record_discovery(api_key)
        friendly = "pending"
    return _setup_response(api_key, friendly, friendly)


def _setup_response(api_key: str, friendly: str, image_slug: str) -> Response:
    """Build the BYOS /api/setup JSON response. ``image_slug`` keeps
    the placeholder PNG URL stable per device, falling back to the
    friendly_id for unpaired callers."""
    # Reflect the client's requested panel dims back in the hello image
    # so the setup-time fetch confirms end-to-end at the right size.
    # Native TRMNL firmware sends Width/Height, KOReader sends
    # png-width/png-height.
    try:
        w = int(request.headers.get("Width") or request.headers.get("png-width") or 800)
        h = int(request.headers.get("Height") or request.headers.get("png-height") or 480)
    except ValueError:
        w, h = 800, 480
    image_url = url_for(
        "trmnl_api.placeholder_png",
        device_id=image_slug,
        width=w,
        height=h,
        _external=True,
    )
    return jsonify(
        {
            "status": 200,
            "api_key": api_key,
            "friendly_id": friendly,
            "image_url": image_url,
            "filename": f"setup-{image_slug}-{w}x{h}.png",
            # Terminus includes a friendly welcome string. Mirror that
            # so a TRMNL firmware that parses it gets the same shape.
            "message": "Welcome to Tesserae.",
        }
    )


@bp.post("/api/log/")
@bp.post("/api/log")
def device_log() -> Response:
    """Client-side diagnostics POST.

    Terminus's official log payload is either::

        {"logs": [{"creation_timestamp": "...", "message": "...", ...}, ...]}

    or the nested form::

        {"log": {"logs_array": [...]}}

    Both carry one entry per device-side log line. We extract whichever
    shape the firmware sent, log each entry individually so they stay
    readable in journald / docker logs, and return 200. Bodies we
    can't parse as either shape still log as raw text rather than
    erroring, native TRMNL firmware refuses to continue polling if
    /api/log/ 404s (or 500s), so we always succeed.

    Per-device log persistence is a follow-up; for now the server log
    is the only surface."""
    body = request.get_data(cache=False) or b""
    token = _request_token()
    device = _device_by_token(token)
    target = device.id if device else "unknown"

    entries = _extract_log_entries(body)
    if entries:
        for idx, entry in enumerate(entries):
            ts = entry.get("creation_timestamp") if isinstance(entry, dict) else None
            ts_label = f"[{ts}] " if isinstance(ts, str | int) and ts else ""
            logger.info(
                "trmnl: /api/log/ from %s entry %d/%d %s%s",
                target,
                idx + 1,
                len(entries),
                ts_label,
                _safe_log_repr(entry),
            )
    else:
        try:
            decoded = body.decode("utf-8", errors="replace")[:1024]
        except Exception:
            decoded = repr(body[:1024])
        logger.info("trmnl: /api/log/ from %s (%d bytes): %s", target, len(body), decoded)
    return jsonify({"status": 200})


def _extract_log_entries(body: bytes) -> list[Any]:
    """Return the Terminus-shaped log entry list, or ``[]`` when the
    body isn't JSON or doesn't match either documented shape.

    Documented shapes (see Terminus's ``StoreDeviceLogRequest``):

    * ``{"logs": [...]}`` (flat list of entries)
    * ``{"log": {"logs_array": [...]}}`` (nested under ``log`` key)
    """
    if not body:
        return []
    try:
        decoded = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(decoded, dict):
        return []
    flat = decoded.get("logs")
    if isinstance(flat, list):
        return flat
    nested = decoded.get("log")
    if isinstance(nested, dict):
        arr = nested.get("logs_array")
        if isinstance(arr, list):
            return arr
    return []


def _safe_log_repr(entry: Any) -> str:
    """Render a single log entry as a single-line string for journald /
    docker, capping length so a misbehaving client can't flood disk."""
    if isinstance(entry, dict):
        try:
            text = json.dumps(entry, separators=(",", ":"))
        except (TypeError, ValueError):
            text = repr(entry)
    else:
        text = repr(entry)
    return text[:1024]


@bp.post("/api/log/level/")
@bp.post("/api/log/level")
def device_log_level() -> Response:
    """BYOS log-level config endpoint.

    Some TRMNL native firmwares query this on boot to learn what log
    verbosity the server wants. Tesserae doesn't drive remote log
    levels (we just record whatever the device sends), but the
    firmware refuses to continue polling if this 404s, so we
    acknowledge with a sensible default and log the body."""
    body = request.get_data(cache=False) or b""
    token = _request_token()
    device = _device_by_token(token)
    target = device.id if device else "unknown"
    try:
        decoded = body.decode("utf-8", errors="replace")[:512]
    except Exception:
        decoded = repr(body[:512])
    logger.info(
        "trmnl: /api/log/level from %s (%d bytes): %s",
        target,
        len(body),
        decoded,
    )
    return jsonify({"status": 200, "log_level": "info"})


# -- placeholder image (until the renderer lands) -----------------------


@bp.get("/api/trmnl/placeholder/<device_id>/<int:width>x<int:height>.png")
def placeholder_png(device_id: str, width: int, height: int) -> Response:
    """Return a server-generated test pattern at the requested dims.

    Stand-in for the real render artifact, used until the trmnl_png
    renderer + latest-render map ship. Same shape as the recon
    server's hello image: thick border, diagonal X, centre crosshairs,
    corner brackets. Visible on any panel.

    Constrained to <= 4096px per axis so a malicious or buggy client
    can't OOM the box by requesting an enormous canvas."""
    width = max(1, min(width, 4096))
    height = max(1, min(height, 4096))

    from PIL import Image, ImageDraw

    img = Image.new("L", (width, height), 255)  # 8-bit greyscale, white
    draw = ImageDraw.Draw(img)

    # Thick border (scales with the smaller dim).
    border = max(4, min(width, height) // 60)
    draw.rectangle((0, 0, width - 1, border - 1), fill=0)
    draw.rectangle((0, height - border, width - 1, height - 1), fill=0)
    draw.rectangle((0, 0, border - 1, height - 1), fill=0)
    draw.rectangle((width - border, 0, width - 1, height - 1), fill=0)

    # Diagonal X corner-to-corner.
    draw.line((0, 0, width - 1, height - 1), fill=0, width=3)
    draw.line((width - 1, 0, 0, height - 1), fill=0, width=3)

    # Centre crosshair.
    cx, cy = width // 2, height // 2
    draw.line((0, cy, width - 1, cy), fill=0, width=1)
    draw.line((cx, 0, cx, height - 1), fill=0, width=1)

    # Device id stamped near top-left so the panel reads as
    # "this is YOUR device", not a generic test pattern.
    draw.text(
        (border + 8, border + 8),
        f"{device_id}\n{width} x {height}\nplaceholder, awaiting first render",
        fill=0,
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    body = buf.getvalue()
    return Response(body, mimetype="image/png", headers={"Content-Length": str(len(body))})


# -- internals ----------------------------------------------------------


def _refresh_rate_for(device: Device) -> int:
    """The cadence the device should poll at, read from its saved
    settings (Settings → Devices → refresh_rate_s) with the manifest
    default as fallback.

    The fallback must come from the kind's config_schema, not a
    constant: the settings card renders the schema default in the
    form, so serving anything else means an instance that has never
    been saved polls at a rate the UI never showed. That skew is
    invisible until someone compares the form against the device's
    reported ``Refresh-Rate`` header and concludes the setting
    "reverted"."""
    from app.state.settings_store import SettingsStore

    store: SettingsStore = current_app.config["SETTINGS_STORE"]
    schema = device.config_schema or {}
    spec = schema.get("refresh_rate_s") if isinstance(schema, dict) else None
    default = spec.get("default") if isinstance(spec, dict) else None
    if not isinstance(default, int) or default <= 0:
        default = 900
    fields = [{"name": "refresh_rate_s", "type": "number", "default": default}]
    values = store.get_for_runtime("devices", device.id, fields)
    try:
        return int(values.get("refresh_rate_s") or default)
    except (TypeError, ValueError):
        return default


def register(app: Flask) -> None:
    app.register_blueprint(bp)
