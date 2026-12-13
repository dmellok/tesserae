"""Device discovery, manifest validation, and registry.

A device is a folder under ``devices/`` with a ``device.json`` manifest and
a ``device.py`` exporting ``parse_status`` and (if the device declares a
``config_topic``) ``validate_config``. Mirrors the plugin / renderer
loaders' drop-a-folder pattern.

Devices are the consumer side of one or more renderers:

* The device's ``status_topic`` is subscribed at boot; each incoming
  heartbeat passes through ``parse_status()`` to be normalised for the UI.
* If a ``config_topic`` is declared, the device's ``validate_config()`` is
  called before each publish so the broker never sees a malformed payload.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from inspect import signature
from pathlib import Path
from types import ModuleType
from typing import Any

import jsonschema

from app import schema_validation

logger = logging.getLogger(__name__)

HOST_MAJOR_VERSION: int = 1

_COMPAT_RE = re.compile(r"^(\d+)\.(x|\d+)")


@dataclass(frozen=True)
class LoaderError:
    device_id: str
    path: Path
    message: str


@dataclass(frozen=True)
class Device:
    """A loaded device with its manifest and parse/validate hooks.

    Two flavours coexist in one registry:

    * **Kinds** (loaded from ``devices/<id>/device.json``), the
      built-in device manifests that ship with the app. ``kind_of`` is
      None: a kind IS its own kind.
    * **Instances** (loaded from ``data/devices/<id>.json``), user-
      created devices that pick a kind for the parse/validate hooks
      and config schema, then override id / name / topics / panel /
      config. Multi-head installs use instances so each physical
      display gets its own MQTT topic + panel.
    """

    id: str
    path: Path
    manifest: dict[str, Any]
    module: ModuleType
    data_dir: Path
    kind_of: str | None = None  # None = built-in kind; else the kind id this instance inherits from

    @property
    def name(self) -> str:
        return str(self.manifest["name"])

    @property
    def display_name(self) -> str:
        """Short label for device pickers. When the user didn't set a
        custom name, ``name`` is the auto-generated ``"Kind (id)"``
        default, which duplicates the id. Collapse that case to just
        the id so the picker reads ``lounge_frame`` instead of
        ``Pi BIN client (lounge_frame), lounge_frame``."""
        if self.name.endswith(f"({self.id})"):
            return self.id
        return self.name

    @property
    def icon(self) -> str:
        """Phosphor icon slug (no ``ph-`` prefix) for device pickers and the
        settings card. Comes from the manifest, kinds declare a sensible
        default in ``device.json`` and instances inherit it until the user
        picks their own. Falls back to a generic display glyph."""
        raw = self.manifest.get("icon")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        return "monitor"

    @property
    def refresh_floor_s(self) -> int | None:
        """The repaint floor this panel's profile lists, in seconds, or None
        when it lists none. ``app.hardware_catalog`` copies it onto the
        manifest root, and 41 of the bundled profiles carry one.

        What the profile declares, not what the device does. Nothing on the
        server gates on it, and the values are authored by protocol rather
        than measured, so callers present it and never enforce it."""
        raw = self.manifest.get("refresh_floor_s")
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            return None
        return raw

    @property
    def renderer_ids(self) -> list[str]:
        return [str(r) for r in self.manifest.get("renderers", [])]

    @property
    def transport(self) -> str:
        """Which transport delivers frames to this device. ``"mqtt"`` is
        the default for backward compat (every pre-0.52 instance keeps
        working unchanged). ``"rest"`` means the device polls
        ``/api/v1/device/<id>/*`` instead, so the push pipeline skips the
        MQTT publish for it. ``"push"`` means neither: an out-of-band
        publisher delivers the frame (the OpenDisplay-via-HA kind hands
        it to Home Assistant's ``opendisplay.upload_image`` on each
        render), so there's no broker and nothing to poll.

        Unlike ``"rest"`` / ``"mqtt"`` (chosen per-instance), ``"push"``
        is declared on the kind manifest: a push kind's instances are
        always push. ``"relay"`` is a per-instance out-of-band transport
        like ``"push"``, but the frame is sealed and uploaded to a cloud
        relay mailbox the remote panel polls (see app/relay_publisher.py);
        it skips the broker the same way ``"rest"`` does. A missing field
        reads as the ``"mqtt"`` default."""
        raw = self.manifest.get("transport")
        if isinstance(raw, str):
            val = raw.strip().lower()
            if val in ("rest", "push", "relay"):
                return val
        return "mqtt"

    @property
    def status_topic(self) -> str | None:
        """MQTT topic for status heartbeats. ``None`` for devices that
        don't use MQTT, e.g. TRMNL clients poll ``/api/display`` and
        their status comes from HTTP request headers, parsed by
        ``app.trmnl_api`` rather than a transport subscription."""
        topic = self.manifest.get("status_topic")
        return str(topic) if isinstance(topic, str) and topic else None

    @property
    def config_topic(self) -> str | None:
        topic = self.manifest.get("config_topic")
        return str(topic) if isinstance(topic, str) else None

    @property
    def config_schema(self) -> dict[str, dict[str, Any]]:
        schema = self.manifest.get("config_schema") or {}
        if not isinstance(schema, dict):
            return {}
        return {str(k): dict(v) for k, v in schema.items() if isinstance(v, dict)}

    @property
    def panel(self) -> dict[str, Any] | None:
        """Declared panel dims for this device, or None if the device is
        renderer-only / panel-agnostic. Multi-head installs use this so
        each device sizes its pages independently of the global default."""
        block = self.manifest.get("panel")
        if not isinstance(block, dict):
            return None
        try:
            w = int(block["w"])
            h = int(block["h"])
        except (KeyError, TypeError, ValueError):
            return None
        out: dict[str, Any] = {"w": w, "h": h}
        orientation = block.get("orientation")
        if orientation in ("landscape", "landscape_flipped", "portrait", "portrait_flipped"):
            out["orientation"] = orientation
        if isinstance(block.get("name"), str):
            out["name"] = block["name"]
        if isinstance(block.get("gamut"), str):
            out["gamut"] = block["gamut"]
        # A renderer dedicated to one gamut (a TRMNL device pinned to the
        # 1-bit or a grey PNG renderer) decides what the panel paints, so
        # its gamut wins over the stored one. Set per load by
        # ``app.renderer_loader.clone_for_instances``; absent otherwise.
        renderer_gamut = self.manifest.get("_renderer_gamut")
        if isinstance(renderer_gamut, str) and renderer_gamut:
            out["gamut"] = renderer_gamut
        # v0.69.18 (regression from v0.69.16): the manifest ``vflip`` opt-in
        # (PicPak BWRY 4.2\" and any successor with the same hardware
        # bottom-to-top scan quirk) has to survive this manifest -> device
        # allow-list too, otherwise it drops out silently on the way to
        # ``device_panel()`` / ``Panel(...)`` and the renderer's
        # ``if panel.vflip`` branch never fires (issue #65, credit @varanu5).
        if bool(block.get("vflip")):
            out["vflip"] = True
        try:
            underscan = int(block.get("underscan", 0))
        except (TypeError, ValueError):
            underscan = 0
        if underscan > 0:
            out["underscan"] = underscan
        # Firmware-native row stride (when the manifest carries it; the
        # v0.20 add-device path writes it for preset-picked panels, and
        # the startup backfill in app.device_service patches existing
        # esp32 instance manifests). Without this passthrough the dict
        # arrives at device_panel() missing the keys and the dims-only
        # preset-matching fallback wins, for a 1200×1600 Waveshare
        # 13.3" it picks Inky 13.3" (1600×1200) by dict order and the
        # renderer packs at the wrong stride.
        for stride_key in ("native_w", "native_h"):
            raw = block.get(stride_key)
            if raw is None:
                continue
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            if value > 0:
                out[stride_key] = value
        # Hidden-column padding (Seeed 2.13" BWRY: 122 visible in a
        # 128-wide JD79676 buffer). 0 is meaningful (hidden columns after
        # the visible area), so pass any non-negative int through rather
        # than gating on truthiness like underscan.
        raw_offset = block.get("col_offset")
        if raw_offset is not None:
            try:
                offset = int(raw_offset)
            except (TypeError, ValueError):
                offset = -1
            if offset >= 0:
                out["col_offset"] = offset
        return out

    @property
    def locale(self) -> str | None:
        """This device's own locale override, or ``None`` if it doesn't
        declare one. An instance's manifest is a copy of its kind's
        manifest with per-instance fields layered on (see
        ``load_instance_file``), so this reads correctly for both —
        an instance's own ``locale`` wins, falling through to the
        kind's if the instance didn't set one. ``None`` here means
        "defer to the app-wide default", resolved by
        ``app.locale_resolve.resolve_locale``."""
        value = self.manifest.get("locale")
        return str(value) if isinstance(value, str) and value.strip() else None

    def parse_status(self, payload: bytes) -> dict[str, Any]:
        """Normalise a heartbeat payload. Falls back to ``{"raw": ...}`` if
        the device's parser raises so the UI still has something to show."""
        try:
            result = self.module.parse_status(payload)
        except Exception as err:
            logger.warning("device %s parse_status raised: %s", self.id, err)
            return {"error": f"{type(err).__name__}: {err}"}
        if not isinstance(result, dict):
            return {"error": f"parse_status returned {type(result).__name__}, expected dict"}
        return dict(result)

    def validate_config(self, payload: dict[str, Any]) -> tuple[bool, str | None]:
        """Check a config payload against the device's validator.

        Used both before an MQTT publish (transport-bound devices like
        ESP32 / Pi clients) and before stashing config for the next
        non-MQTT exchange (HTTP-polled TRMNL clients embed the saved
        values in the next ``/api/display`` response). Independent of
        the transport, the validator decides validity, the caller
        decides what to do with the bytes."""
        validate_fn = getattr(self.module, "validate_config", None)
        if not callable(validate_fn):
            return True, None
        result = validate_fn(payload)
        if (
            not isinstance(result, tuple)
            or len(result) != 2
            or not isinstance(result[0], bool)
            or (result[1] is not None and not isinstance(result[1], str))
        ):
            return False, f"validate_config returned malformed result: {result!r}"
        return bool(result[0]), result[1]

    def config_field_defaults(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, field_spec in self.config_schema.items():
            if "default" in field_spec:
                out[name] = field_spec["default"]
        return out


@dataclass
class DeviceRegistry:
    devices: dict[str, Device] = field(default_factory=dict)
    errors: list[LoaderError] = field(default_factory=list)

    def get(self, device_id: str) -> Device | None:
        return self.devices.get(device_id)

    def all(self) -> list[Device]:
        return list(self.devices.values())


def _load_schema(schema_path: Path) -> dict[str, Any]:
    raw = json.loads(schema_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{schema_path} must contain a JSON object")
    return raw


def _apply_kind_override(manifest: dict[str, Any], override: dict[str, Any]) -> None:
    """Merge a per-kind override dict (already whitelisted + coerced
    by ``KindOverridesStore``) into a kind manifest in place.

    The five fields map as follows:

    * ``display_name`` → ``manifest["display_name_default"]``: read by
      ``create_instance`` when the user submits the Add-device form
      with no display name.
    * ``panel_preset`` → ``manifest["panel"]["w"/"h"]`` (resolved via
      ``app.panel.PANEL_PRESETS``). ``"custom"`` defers to the
      ``panel_w`` / ``panel_h`` keys below.
    * ``panel_w`` / ``panel_h`` → ``manifest["panel"]["w"/"h"]``
      (overrides preset values if both are present and preset is
      ``"custom"``; ignored otherwise).
    * ``panel_orientation`` → ``manifest["panel"]["orientation"]``.
    * ``sleep_interval_s`` → ``manifest["sleep_interval_s_default"]``.

    Anything outside the whitelist is already gone before we get here.
    """
    from app.panel import PANEL_PRESETS

    panel = manifest.setdefault("panel", {})
    if not isinstance(panel, dict):
        panel = {}
        manifest["panel"] = panel

    preset_id = override.get("panel_preset")
    if isinstance(preset_id, str) and preset_id in PANEL_PRESETS:
        p = PANEL_PRESETS[preset_id]
        panel["w"] = p.w
        panel["h"] = p.h
        panel["preset"] = preset_id

    if override.get("panel_w") and override.get("panel_h"):
        panel["w"] = int(override["panel_w"])
        panel["h"] = int(override["panel_h"])

    orientation = override.get("panel_orientation")
    if isinstance(orientation, str):
        panel["orientation"] = orientation

    display_name = override.get("display_name")
    if isinstance(display_name, str) and display_name:
        manifest["display_name_default"] = display_name

    sleep = override.get("sleep_interval_s")
    if isinstance(sleep, int) and sleep > 0:
        manifest["sleep_interval_s_default"] = sleep


def _import_device_module(device_id: str, module_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"_tesserae_devices.{device_id}.device", module_path
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load spec for {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _compat_ok(declared: str, host_major: int) -> bool:
    m = _COMPAT_RE.match(declared)
    if not m:
        return False
    return int(m.group(1)) == host_major


def _validate_exports(module: ModuleType, *, requires_config: bool) -> str | None:
    parse_fn = getattr(module, "parse_status", None)
    if not callable(parse_fn):
        return "device.py is missing required export 'parse_status'"
    parse_sig = signature(parse_fn)
    if len(parse_sig.parameters) < 1:
        return "parse_status must accept a single payload (bytes) argument"
    if requires_config:
        validate_fn = getattr(module, "validate_config", None)
        if not callable(validate_fn):
            return "device.py declares a config_topic but is missing 'validate_config'"
        validate_sig = signature(validate_fn)
        if len(validate_sig.parameters) < 1:
            return "validate_config must accept a single payload (dict) argument"
    return None


def discover(
    devices_dir: Path,
    *,
    schema_path: Path,
    data_root: Path,
    hardware_dir: Path | None = None,
    hardware_schema_path: Path | None = None,
) -> DeviceRegistry:
    """Walk ``devices_dir`` and return a registry of validated devices.

    When ``hardware_dir`` and ``hardware_schema_path`` are supplied, the
    catalog under ``hardware_dir`` is walked after the folder discovery
    and each SKU JSON registers as an additional kind derived from its
    referenced protocol. Folder-defined kinds always win on id conflict
    (so existing devices/<id>/ entries can't be silently shadowed). See
    ``app.hardware_catalog`` for the SKU schema and layering rules.
    """
    registry = DeviceRegistry()
    if not devices_dir.exists():
        return registry

    schema = _load_schema(schema_path)
    # Built-in kinds can carry a small overrides layer (issue #22)
    # under ``data/devices/_kind_overrides/<kind_id>.json``. Resolve
    # the store once per discover() call so each kind's manifest can
    # be merged before the Device dataclass is constructed.
    from app.state.kind_overrides import KindOverridesStore

    kind_overrides_store = KindOverridesStore(data_root)

    for child in sorted(devices_dir.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue

        device_id = child.name

        manifest_path = child / "device.json"
        if not manifest_path.exists():
            registry.errors.append(LoaderError(device_id, child, "device.json missing"))
            continue

        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            registry.errors.append(
                LoaderError(device_id, child, f"device.json invalid JSON: {err}")
            )
            continue

        if not isinstance(raw, dict):
            registry.errors.append(
                LoaderError(device_id, child, "device.json must be a JSON object")
            )
            continue
        manifest: dict[str, Any] = raw

        compat = manifest.get("tesserae_compat")
        if not isinstance(compat, str) or not _compat_ok(compat, HOST_MAJOR_VERSION):
            registry.errors.append(
                LoaderError(
                    device_id,
                    child,
                    f"tesserae_compat={compat!r} does not match host major {HOST_MAJOR_VERSION}",
                )
            )
            continue

        try:
            schema_validation.validate(manifest, schema)
        except jsonschema.ValidationError as err:
            field_path = ".".join(str(p) for p in err.absolute_path) or "<root>"
            registry.errors.append(
                LoaderError(device_id, child, f"manifest schema [{field_path}]: {err.message}")
            )
            continue

        module_path = child / "device.py"
        if not module_path.exists():
            registry.errors.append(LoaderError(device_id, child, "device.py missing"))
            continue

        try:
            module = _import_device_module(device_id, module_path)
        except Exception as err:
            registry.errors.append(LoaderError(device_id, child, f"device.py import failed: {err}"))
            continue

        export_err = _validate_exports(module, requires_config="config_topic" in manifest)
        if export_err is not None:
            registry.errors.append(LoaderError(device_id, child, export_err))
            continue

        if device_id in registry.devices:
            registry.errors.append(LoaderError(device_id, child, "duplicate device id"))
            continue

        data_dir = data_root / device_id
        data_dir.mkdir(parents=True, exist_ok=True)

        # Apply any per-kind override layer before the manifest is
        # frozen onto the Device. Whitelist + coercion happens inside
        # KindOverridesStore.get(); the helper below merges the
        # resulting dict into the manifest's panel block + a few
        # top-level default keys (issue #22).
        override = kind_overrides_store.get(device_id)
        if override:
            _apply_kind_override(manifest, override)

        registry.devices[device_id] = Device(
            id=device_id,
            path=child,
            manifest=manifest,
            module=module,
            data_dir=data_dir,
        )
        logger.info(
            "Loaded device %s (renderers=%s, status=%s)",
            device_id,
            manifest.get("renderers"),
            manifest.get("status_topic") or "http-polled",
        )

    # ----- hardware catalog ------------------------------------------
    # SKU JSONs under ``hardware/`` register as additional kinds derived
    # from their referenced protocol folder. Runs after folder discovery
    # so existing kinds win on id conflict (back-compat: no folder-defined
    # kind can be silently shadowed by a catalog entry).
    if hardware_dir is not None and hardware_schema_path is not None:
        from app.hardware_catalog import apply_to_registry, discover_hardware

        catalog_entries, catalog_errors = discover_hardware(
            hardware_dir, schema_path=hardware_schema_path
        )
        registry.errors.extend(catalog_errors)
        apply_to_registry(registry, catalog_entries, data_root=data_root)

    # ----- user-defined instances ------------------------------------
    # data_root is already data/devices/ (see main.py), so scan it directly.
    if data_root.exists():
        for inst_file in sorted(data_root.iterdir()):
            if not inst_file.is_file() or not inst_file.name.endswith(".json"):
                continue
            # A device id never holds a dot, so ``kitchen.bak.json`` or an
            # editor's ``.kitchen.json`` is a copy, not a display. Loading
            # it made a second display with the same token (#541).
            if inst_file.name.startswith(".") or "." in inst_file.stem:
                registry.errors.append(
                    LoaderError(
                        inst_file.stem,
                        inst_file,
                        "skipped: looks like a backup copy (device ids have no dots)",
                    )
                )
                continue
            load_instance_file(registry, inst_file=inst_file, data_root=data_root)

    return registry


def has_buttons(device: Any) -> bool:
    """Whether the device may send Tesserae button presses. ``"buttons":
    false`` in its kind's manifest or hardware entry says it can't (a panel
    with no physical buttons, or whose protocol forwards none); absent means
    it may, which is how every device has always been treated."""
    manifest = getattr(device, "manifest", None)
    return not (isinstance(manifest, dict) and manifest.get("buttons") is False)


def has_touch(device: Any) -> bool:
    """Whether the device's panel takes taps Tesserae dispatches (``"touch":
    true``; absent means display-only)."""
    manifest = getattr(device, "manifest", None)
    return isinstance(manifest, dict) and manifest.get("touch") is True


def supports_capability(device: Any, name: str) -> bool:
    """Opt out of legacy device controls without changing existing kinds."""
    manifest = getattr(device, "manifest", {})
    return not (isinstance(manifest, dict) and manifest.get(name) is False)


def has_battery(device: Any) -> bool:
    """Whether the device may run on a battery. ``"battery": false`` in its
    kind's manifest says it is mains powered; absent means it may. A display
    marked "No battery (powered)" carries the same ``false`` (#704)."""
    manifest = getattr(device, "manifest", None)
    return not (isinstance(manifest, dict) and manifest.get("battery") is False)


def marked_no_battery(device: Any) -> bool:
    """Whether the operator marked this display "No battery (powered)"."""
    manifest = getattr(device, "manifest", None)
    return isinstance(manifest, dict) and manifest.get("no_battery") is True


# What a display says of its battery in a heartbeat.
BATTERY_STATUS_KEYS = ("battery_pct", "battery_mv")


def drop_battery_readings(device: Any, *parsed: dict[str, Any]) -> None:
    """Take the battery out of each parsed heartbeat of a display marked
    "No battery (powered)". A board with no cell fitted reads a floating pin
    and reports whatever it finds there (#704)."""
    if not marked_no_battery(device):
        return
    for block in parsed:
        for key in BATTERY_STATUS_KEYS:
            block.pop(key, None)


def uses_renderer_settings(device: Any) -> bool:
    """Whether the per-device renderer settings reach the display.
    ``"renderer_settings": false`` says the kind sends the composition itself."""
    manifest = getattr(device, "manifest", None)
    return not (isinstance(manifest, dict) and manifest.get("renderer_settings") is False)


def takes_input(device: Any) -> bool:
    """Whether the device can produce any input event (a button or a tap)."""
    return has_buttons(device) or has_touch(device)


def colour_depths(kind_manifest: dict[str, Any]) -> dict[str, str]:
    """A kind's ``colour_depths`` catalog block (gamut -> renderer id),
    limited to renderers the kind offers. Empty for every kind without one."""
    raw = kind_manifest.get("colour_depths")
    if not isinstance(raw, dict):
        return {}
    offered = {str(r) for r in kind_manifest.get("renderers") or []}
    return {
        str(g): str(r)
        for g, r in raw.items()
        if isinstance(g, str) and isinstance(r, str) and r in offered
    }


def effective_renderer_pick(
    kind_manifest: dict[str, Any], pick: str | None, advertised: Any
) -> str | None:
    """The renderer an instance actually uses, given its stored ``pick``
    (``None`` = no pick) and the gamuts its firmware has advertised.
    ``None`` means the kind's primary renderer.

    Without a ``colour_depths`` block this is just ``pick``. With one, the
    primary renderer is the baseline every firmware paints, and any other
    depth's renderer is used only when the device advertised that gamut.
    With no pick, ``colour_depth_default`` names the depth a capable device
    starts on; it says ``mono`` on every kind today, so nothing changes
    until a kind's catalog entry flips it."""
    depths = colour_depths(kind_manifest)
    if not depths:
        return pick
    renderers = [str(r) for r in kind_manifest.get("renderers") or []]
    primary = renderers[0] if renderers else None
    gamut_of = {r: g for g, r in depths.items()}
    capable = {str(g) for g in advertised} if isinstance(advertised, list) else set()

    def allowed(rid: str) -> bool:
        if rid == primary:
            return True
        gamut = gamut_of.get(rid)
        return gamut is None or gamut in capable

    if pick is None:
        default = kind_manifest.get("colour_depth_default")
        rid = depths.get(default) if isinstance(default, str) else None
        if rid is not None and rid != primary and allowed(rid):
            return rid
        return None
    return pick if allowed(pick) else None


def load_instance_file(
    registry: DeviceRegistry,
    *,
    inst_file: Path,
    data_root: Path,
) -> Device | None:
    """Load one user-defined instance file into ``registry`` in place.

    An instance file under ``data/devices/<id>.json`` is a JSON object:
      ``{ id, kind, name, status_topic?, config_topic?, panel? }``
    Instances inherit the kind's parse_status / validate_config, but
    override everything else (their own id, MQTT topics, panel dims).
    Returns the new Device on success, ``None`` if validation failed
    (the error is appended to ``registry.errors``).

    Shared by the startup discover() loop and the Settings UI's
    add-device flow so both go through identical validation."""
    instance_id = inst_file.stem
    try:
        raw_inst = json.loads(inst_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        registry.errors.append(LoaderError(instance_id, inst_file, f"invalid JSON: {err}"))
        return None
    if not isinstance(raw_inst, dict):
        registry.errors.append(
            LoaderError(instance_id, inst_file, "instance file must be a JSON object")
        )
        return None
    kind_id = str(raw_inst.get("kind") or "")
    kind = registry.devices.get(kind_id)
    if kind is None or kind.kind_of is not None:
        registry.errors.append(
            LoaderError(
                instance_id,
                inst_file,
                f"unknown or non-kind device {kind_id!r} (instances must reference a built-in kind)",
            )
        )
        return None
    if instance_id in registry.devices:
        registry.errors.append(
            LoaderError(instance_id, inst_file, f"id {instance_id!r} already in use")
        )
        return None
    inst_manifest: dict[str, Any] = dict(kind.manifest)
    inst_manifest["name"] = str(raw_inst.get("name") or kind.name)
    if isinstance(raw_inst.get("icon"), str) and raw_inst["icon"].strip():
        inst_manifest["icon"] = raw_inst["icon"].strip()
    # Per-instance transport selection (added v0.52). When ``"rest"``
    # the push pipeline skips MQTT publish (the device polls
    # /api/v1/device/<id>/frame instead). Absence is treated as MQTT
    # by Device.transport so every pre-0.52 instance file reads as
    # MQTT without rewriting on upgrade.
    if isinstance(raw_inst.get("transport"), str) and raw_inst["transport"].strip():
        inst_manifest["transport"] = raw_inst["transport"].strip().lower()
    if raw_inst.get("status_topic"):
        inst_manifest["status_topic"] = str(raw_inst["status_topic"])
    if "config_topic" in raw_inst:
        topic = raw_inst["config_topic"]
        if topic is None:
            inst_manifest.pop("config_topic", None)
        else:
            inst_manifest["config_topic"] = str(topic)
    if isinstance(raw_inst.get("panel"), dict):
        inst_manifest["panel"] = dict(raw_inst["panel"])
    # Per-device quiet-hours override (see app.quiet_hours). Optional;
    # absent or empty means fall back to the app-level setting.
    if isinstance(raw_inst.get("quiet_hours"), dict):
        inst_manifest["quiet_hours"] = dict(raw_inst["quiet_hours"])
    # Per-device battery-display offset (see app.battery_offset). Optional;
    # absent means no display correction applied to raw firmware readings.
    if isinstance(raw_inst.get("battery_offset"), dict):
        inst_manifest["battery_offset"] = dict(raw_inst["battery_offset"])
    # "No battery (powered)" (#704): this display is wired, whatever its kind
    # may run on. It then reads as a mains kind does everywhere has_battery()
    # is asked, and its battery readings are dropped as they arrive.
    if raw_inst.get("no_battery") is True:
        inst_manifest["no_battery"] = True
        inst_manifest["battery"] = False
    # Per-device access token, currently only TRMNL devices use this
    # (HTTP-polled clients identify themselves by token in lieu of MQTT
    # topics). Carry it through so app.trmnl_api can look up the
    # device on incoming /api/display requests.
    if isinstance(raw_inst.get("access_token"), str) and raw_inst["access_token"].strip():
        inst_manifest["access_token"] = raw_inst["access_token"].strip()
    # Per-device locale override (see app.locale_resolve).
    if isinstance(raw_inst.get("locale"), str) and raw_inst["locale"].strip():
        inst_manifest["locale"] = raw_inst["locale"].strip()
    # Per-panel cloud-relay frame key (base64url of the 32-byte X25519+HKDF
    # shared secret, set at rendezvous pairing). Carried through so
    # app.relay_publisher can seal each frame for a transport="relay" device.
    if isinstance(raw_inst.get("relay_frame_key"), str) and raw_inst["relay_frame_key"].strip():
        inst_manifest["relay_frame_key"] = raw_inst["relay_frame_key"].strip()
    # TRMNL ``friendly_id`` (six-character human-readable id, e.g.
    # ``7B3X9K``). Surfaced in /api/setup + /api/display so the BYOS
    # firmware can show it on the setup screen / about screen the way
    # the official TRMNL devices do. Auto-populated at instance
    # creation in device_service; older instances (pre-0.44.0) won't
    # have one yet.
    if isinstance(raw_inst.get("friendly_id"), str) and raw_inst["friendly_id"].strip():
        inst_manifest["friendly_id"] = raw_inst["friendly_id"].strip()
    # TRMNL ``mac``: when present, app.trmnl_api authenticates
    # /api/display calls by the ``Id`` header (MAC) rather than the
    # access token, matching the official Terminus BYOS behaviour
    # where the access token is optional and the MAC is the primary
    # identity. Auto-populated when a native TRMNL device first hits
    # /api/setup; KOReader (no MAC) keeps using token-based auth.
    if isinstance(raw_inst.get("mac"), str) and raw_inst["mac"].strip():
        inst_manifest["mac"] = raw_inst["mac"].strip()
    # Per-instance renderer pick for kinds that offer more than one
    # (e.g. circuitpython_generic → png / bmp). Kept on the manifest so
    # clone_for_instances() clones only the chosen renderer and the two
    # never fight over the device's single latest-render slot. Ignored
    # unless it names one of the kind's renderers; absent means the
    # kind's first renderer, which is every single-renderer built-in.
    #
    # Kinds with ``colour_depths`` (one board, firmware that paints mono or
    # 4-level grey) gate the pick on what the device has advertised it can
    # paint: ``renderer_pick`` keeps the operator's stored choice, and
    # ``renderer_id`` is only the renderer that is actually used. A grey pick
    # on a unit that never advertised ``gray_4`` (or rolled its firmware
    # back) renders mono, since its firmware rejects a grey frame on length.
    advertised = raw_inst.get("advertised_gamuts")
    if isinstance(advertised, list):
        inst_manifest["advertised_gamuts"] = [str(g) for g in advertised if isinstance(g, str)]
    if raw_inst.get("grey_prompt_dismissed") is True:
        inst_manifest["grey_prompt_dismissed"] = True
    # ``app.mac_claim.CLOSED_KEY``: this display has used its token, so its
    # MAC no longer collects it from /discover (#515). Read back here, or a
    # restart or any reload of the instance would open the claim again until
    # the display's next request.
    if raw_inst.get("mac_claim_closed") is True:
        inst_manifest["mac_claim_closed"] = True
    selected_renderer = raw_inst.get("renderer_id")
    pick = (
        selected_renderer
        if isinstance(selected_renderer, str) and selected_renderer in kind.renderer_ids
        else None
    )
    if pick is not None:
        inst_manifest["renderer_pick"] = pick
    effective = effective_renderer_pick(kind.manifest, pick, inst_manifest.get("advertised_gamuts"))
    if effective is not None:
        inst_manifest["renderer_id"] = effective
        chosen_renderers = [effective]
    else:
        inst_manifest.pop("renderer_id", None)
        chosen_renderers = kind.renderer_ids[:1]
    # Point the instance at its cloned renderers so the settings UI
    # and any code that reads device.renderer_ids sees the per-
    # instance ids that clone_for_instances() will create.
    inst_manifest["renderers"] = [f"{r}__{instance_id}" for r in chosen_renderers]
    # Push kinds (OpenDisplay-via-HA) deliver frames through a Home
    # Assistant service call, not MQTT or a REST poll. Force the push
    # transport and drop any MQTT topic an older instance file baked in
    # (instances created before the kind dropped its status_topic), so
    # the card reads "HA" instead of a misleading "MQTT" and the push
    # pipeline never publishes to a broker for it.
    if str(kind.manifest.get("transport") or "").strip().lower() == "push":
        inst_manifest["transport"] = "push"
        inst_manifest.pop("status_topic", None)
        inst_manifest.pop("config_topic", None)
    inst_data_dir = data_root / instance_id
    inst_data_dir.mkdir(parents=True, exist_ok=True)
    device = Device(
        id=instance_id,
        path=inst_file,
        manifest=inst_manifest,
        module=kind.module,
        data_dir=inst_data_dir,
        kind_of=kind_id,
    )
    registry.devices[instance_id] = device
    logger.info(
        "Loaded device instance %s (kind=%s, status=%s)",
        instance_id,
        kind_id,
        inst_manifest.get("status_topic"),
    )
    return device
