"""tesserae_status: dashboard status strip.

Server-side prep:

* Reads the running Tesserae version so the widget's update chip can
  compare to api.tesserae.ink/version/latest client-side.
* Resolves panel-side signals from the render target: battery,
  temperature, humidity and Wi-Fi label (from RSSI), plus broker label
  (present when MQTT is configured).
* Counts device kinds with a firmware update available, using the
  in-memory firmware_check cache (:mod:`app.firmware_check`). Passive
  read; the widget never triggers a fresh fetch on its own.
* Emits the widget-scoped install id (set by the composer when the
  manifest declares ``needs_scoped_id``) so the client's update-check
  chip can pass it to api.tesserae.ink for aggregate install counts
  without any cross-widget correlation.

Layout, chip mode, background colour and auto-contrast happen entirely
client-side; the payload just carries the values the chips render.
"""

from __future__ import annotations

from math import isfinite
from typing import Any

from flask import current_app


def _server_version() -> str | None:
    """Return the running server version, read from ``pyproject.toml``.

    Tesserae is deployed by git clone + editable install (never as a
    pinned wheel), so ``importlib.metadata`` reports the version at
    install time not what's actually running. ``pyproject.toml`` is
    the truer signal after a ``git pull``.
    """
    try:
        from pathlib import Path

        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if not pyproject.exists():
            return None
        text = pyproject.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("version") and "=" in stripped:
                _, _, rhs = stripped.partition("=")
                return rhs.strip().strip('"').strip("'") or None
    except Exception:
        return None
    return None


def _panel_battery(target_device_id: str = "") -> int | None:
    """Return the battery percentage of the render's target device.

    When ``target_device_id`` is set (per-device push render), use that
    device's reading directly so a page bound to Kitchen + Living Room
    displays each panel's own battery, not the min across all bound
    devices. Empty target (editor preview / virtual panel push) falls
    back to the pre-v0.71.x min-across-devices behaviour.
    """
    status_cache = current_app.config.get("DEVICE_STATUS") or {}
    if target_device_id:
        entry = status_cache.get(target_device_id) or {}
        parsed = entry.get("parsed") or {}
        pct = parsed.get("battery_pct")
        if isinstance(pct, (int, float)) and 0 < float(pct) <= 100:
            return int(pct)
        return None
    battery_pcts: list[int] = []
    for entry in status_cache.values():
        parsed = (entry or {}).get("parsed") or {}
        pct = parsed.get("battery_pct")
        if isinstance(pct, (int, float)) and 0 < float(pct) <= 100:
            battery_pcts.append(int(pct))
    return min(battery_pcts) if battery_pcts else None


def _wifi_label(target_device_id: str = "") -> str | None:
    """Return a coarse Wi-Fi strength label ("Excellent" / "Good" /
    "Fair" / "Weak") derived from RSSI.

    Per-device render: use the target device's RSSI. Empty target
    falls back to the worst RSSI across bound devices (pre-v0.71.x
    behaviour) so single-panel and virtual-panel renders still work.
    """

    def _label_for(rssi_val: int) -> str:
        if rssi_val >= -55:
            return "Excellent"
        if rssi_val >= -65:
            return "Good"
        if rssi_val >= -75:
            return "Fair"
        return "Weak"

    status_cache = current_app.config.get("DEVICE_STATUS") or {}
    if target_device_id:
        entry = status_cache.get(target_device_id) or {}
        parsed = entry.get("parsed") or {}
        rssi = parsed.get("rssi")
        try:
            value = int(rssi) if rssi is not None else None
        except (TypeError, ValueError):
            value = None
        if value is None:
            return None
        return _label_for(value)
    worst: int | None = None
    for entry in status_cache.values():
        parsed = (entry or {}).get("parsed") or {}
        rssi = parsed.get("rssi")
        try:
            value = int(rssi) if rssi is not None else None
        except (TypeError, ValueError):
            value = None
        if value is None:
            continue
        if worst is None or value < worst:
            worst = value
    if worst is None:
        return None
    return _label_for(worst)


def _panel_environment(target_device_id: str = "") -> tuple[float | None, float | None]:
    """Return temperature and humidity from one panel heartbeat.

    Per-device renders always use the target panel. Editor previews and
    virtual-panel renders have no target, so use the most recently received
    heartbeat carrying either environmental field. Never aggregate across
    panels: an average room temperature would not describe any actual device,
    and temperature from one panel must not be paired with humidity from
    another.
    """

    def _number(value: Any) -> float | None:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if isfinite(number) else None

    def _sample(entry: Any) -> tuple[float | None, float | None]:
        parsed = (entry or {}).get("parsed") or {}
        temperature_c = _number(parsed.get("temperature_c"))
        humidity_pct = _number(parsed.get("humidity_pct"))
        if humidity_pct is not None:
            humidity_pct = max(0.0, min(100.0, humidity_pct))
        return temperature_c, humidity_pct

    status_cache = current_app.config.get("DEVICE_STATUS") or {}
    if target_device_id:
        return _sample(status_cache.get(target_device_id) or {})

    latest_sample = (None, None)
    latest_received_at = float("-inf")
    for entry in status_cache.values():
        sample = _sample(entry)
        if sample == (None, None):
            continue
        received_at = _number((entry or {}).get("received_at"))
        sort_value = received_at if received_at is not None else float("-inf")
        if latest_sample == (None, None) or sort_value > latest_received_at:
            latest_sample = sample
            latest_received_at = sort_value
    return latest_sample


def _broker_configured() -> bool:
    """True when an MQTT broker URL is set in the app settings."""
    settings = current_app.config.get("SETTINGS_STORE")
    if settings is None:
        return False
    try:
        section = settings.get_section("broker") or {}
    except Exception:
        return False
    url = section.get("mqtt_url") or section.get("url")
    return bool(url)


def _firmware_updates_available(target_device_id: str = "") -> int:
    """Count device kinds with a registered instance on an older firmware
    than the aggregator reports.

    When ``target_device_id`` is set (per-device push render), only that
    display counts, so the mark on a bar is about the display it is drawn
    on: another display a version behind, or an old entry left by a
    re-flash, no longer raises it there. Empty target (editor preview /
    virtual panel push) keeps the count across every registered display,
    as the battery and Wi-Fi chips do.

    Skips the lookup entirely when the master ``settings.app.online_features``
    switch is off (no outbound api.tesserae.ink calls). Otherwise reads the
    in-memory firmware_check cache without triggering fresh fetches.
    """
    if not _online_enabled():
        return 0
    from app import firmware_check as firmware_check_module

    devices = current_app.config.get("DEVICE_REGISTRY")
    if devices is None:
        return 0
    status_cache = current_app.config.get("DEVICE_STATUS") or {}
    outdated_kinds: set[str] = set()
    for device in devices.all():
        if device.kind_of is None:
            continue
        if target_device_id and device.id != target_device_id:
            continue
        parsed = (status_cache.get(device.id) or {}).get("parsed") or {}
        current_fw = parsed.get("fw_version")
        current_str = str(current_fw) if isinstance(current_fw, (str, int, float)) else None
        latest = firmware_check_module.latest_for_kind(device.kind_of)
        state = firmware_check_module.compare_versions(current_str, latest)
        if state == "outdated":
            outdated_kinds.add(device.kind_of)
    return len(outdated_kinds)


def _online_enabled() -> bool:
    """Whether outbound api.tesserae.ink calls are allowed for this widget.

    Reads the master ``settings.app.online_features`` switch (on by default).
    When off, the widget makes no update-check or firmware call at all."""
    from app import online

    return online.online_enabled(current_app.config.get("SETTINGS_STORE"))


def _firmware_check_enabled() -> bool:
    """Back-compat alias for :func:`_online_enabled` (firmware rides the
    master online-features switch now)."""
    return _online_enabled()


def fetch(
    options: dict[str, Any], settings: dict[str, Any], *, ctx: dict[str, Any]
) -> dict[str, Any]:
    """Return the payload the client.js renders."""
    del settings

    def _bool(name: str, default: bool) -> bool:
        raw = options.get(name)
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return default

    # v0.71.x per-device render: composer sets ``target_device_id`` on
    # ctx for widgets that opt into ``render.per_device_id`` in their
    # manifest. Empty string means "no specific target" (editor
    # preview, virtual panel push); helpers fall back to the min-
    # across-devices aggregate in that case.
    target_device_id = str(ctx.get("target_device_id") or "")
    version = _server_version()
    show_temperature = _bool("show_temperature", True)
    show_humidity = _bool("show_humidity", True)
    temperature_c, humidity_pct = (
        _panel_environment(target_device_id) if show_temperature or show_humidity else (None, None)
    )

    return {
        "mode": str(options.get("mode") or "bar"),
        "chipMode": str(options.get("chipMode") or "icon-text"),
        "dashboardName": str(options.get("dashboardName") or "").strip(),
        "page_name": str(ctx.get("page_name") or ""),
        "page_icon": str(ctx.get("page_icon") or ""),
        "leadingIcon": _bool("leadingIcon", True),
        "show_identity": _bool("show_identity", True),
        "bar_height": str(options.get("bar_height") or "normal"),
        # #639: a column down one side, and the bar drawn over the dashboard.
        "orientation": str(options.get("orientation") or "horizontal"),
        "bar_side": str(options.get("bar_side") or "left"),
        "bar_width": str(options.get("bar_width") or "normal"),
        "overlay": _bool("overlay", False),
        "panelBg": str(options.get("panelBg") or "#1B1A16"),
        "time_format": str(options.get("time_format") or "24h"),
        "units": str(options.get("units") or "metric"),
        # Chip visibility flags
        "show_time": _bool("show_time", True),
        "show_temperature": show_temperature,
        "show_humidity": show_humidity,
        "show_battery": _bool("show_battery", True),
        "show_wifi": _bool("show_wifi", True),
        "show_broker": _bool("show_broker", True),
        "broker_label": str(options.get("broker_label") or "HA"),
        # Master online-features switch gates the client's version fetch and
        # the install id it would send; off means no api.tesserae.ink call.
        "check_for_updates": _bool("check_for_updates", False) and _online_enabled(),
        "show_firmware_updates": _bool("show_firmware_updates", True),
        # Values populated server-side
        "temperature_c": temperature_c if show_temperature else None,
        "humidity_pct": humidity_pct if show_humidity else None,
        "battery_pct": (_panel_battery(target_device_id) if _bool("show_battery", True) else None),
        "wifi_label": _wifi_label(target_device_id) if _bool("show_wifi", True) else None,
        "broker_available": _broker_configured() if _bool("show_broker", True) else False,
        "version": version,
        "firmware_updates": (
            _firmware_updates_available(target_device_id)
            if _bool("show_firmware_updates", True)
            else 0
        ),
        # Aggregate-only install identifier for the update-check fetch. Withheld
        # entirely when online features are off.
        "install_scoped_id": (ctx.get("widget_scoped_id") or "") if _online_enabled() else "",
    }
