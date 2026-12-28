"""Short-lived Home Assistant buzzer requests for REST displays."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from time import monotonic

from flask import Flask

from app.quiet_hours import device_is_quiet

_LOCK = threading.Lock()
_TTL = 30
_COOLDOWN = 5


def _allowed(app: Flask, device_id: str) -> bool:
    device = app.config["DEVICE_REGISTRY"].get(device_id)
    if device is None or device.kind_of != "seeed_reterminal_sticky":
        return False
    settings = app.config["SETTINGS_STORE"]
    cfg = (settings.get_section("devices") or {}).get(device_id) or {}
    if cfg.get("ha_alert_enabled") is not True:
        return False
    tz = app.config.get("RESOLVE_TIMEZONE")
    return not device_is_quiet(
        settings.get_section("app") or {}, device, datetime.now(UTC), tz() if callable(tz) else None
    )


def request_alert(app: Flask, device_id: str) -> None:
    """Coalesce bursts. No disk writes or retained commands for a sleeping frame."""
    if not _allowed(app, device_id):
        return
    with _LOCK:
        now = monotonic()
        alerts = app.extensions.setdefault("tesserae_alerts", {})
        last = alerts.get(device_id)
        if last and (last[0] > now or last[1] > now):
            return
        alerts[device_id] = (now + _TTL, 0)


def take_alert(app: Flask, device_id: str) -> bool:
    """Consume once on an authenticated heartbeat. Recheck after settings changes."""
    with _LOCK:
        alerts = app.extensions.get("tesserae_alerts")
        if not alerts or device_id not in alerts:
            return False
        deadline, cooldown = alerts[device_id]
        now = monotonic()
        if deadline <= now:
            if cooldown <= now:
                del alerts[device_id]
            return False
        alerts[device_id] = (0, now + _COOLDOWN)
    return _allowed(app, device_id)
