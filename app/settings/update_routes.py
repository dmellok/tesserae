"""Generic ``POST /settings/<section_kind>`` save handler.

One endpoint persists any of the five section kinds (``app``,
``panel``, ``broker``, ``renderer-<id>``, ``device-<id>``, ``plugin-<id>``).
The branch each section takes mirrors the per-source field shape:

* ``app`` / ``broker`` / ``panel`` go through :func:`_update_core` against
  the hardcoded :mod:`app.settings.field_defs` lists.
* ``renderer-`` filters ``device_setting``-flagged fields out (those live
  on the device card) and saves the rest, plus the sibling Enabled
  toggle that lives outside the manifest.
* ``plugin-`` does the same shape with no extras.
* ``device-`` saves the renderer-defined config and publishes the
  config topic retained.

Changes to broker / app / panel trigger ``_apply_broker_change`` so the
running transport picks up the new values without a restart.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from flask import current_app, flash, request
from werkzeug.wrappers import Response

from app import device_service
from app.state.settings_store import SECRET_MASK

from ._shared import (
    bp,
    coerce_form_value,
    config_fields_from_schema,
    devices,
    plugins,
    redirect_to_section,
    renderers,
    settings_store,
    transport,
    values_from_form,
)
from .field_defs import APP_FIELDS, BROKER_FIELDS, PANEL_FIELDS


@bp.post("/settings/<section_kind>")
def settings_update(section_kind: str) -> Response:
    """Persist a single section. ``section_kind`` is one of ``app``,
    ``broker``, ``renderer-<id>``, ``device-<id>``, or ``plugin-<id>``."""
    store = settings_store()

    handlers: dict[str, Callable[[], str]] = {
        "app": lambda: _update_core("app", APP_FIELDS),
        "panel": lambda: _update_core("app", PANEL_FIELDS),
        "broker": lambda: _update_core("broker", BROKER_FIELDS),
    }

    if section_kind in handlers:
        message = handlers[section_kind]()
        flash(message, "ok")
        # Broker / App / Panel changes need a transport + HA-discovery
        # refresh to take effect without a restart (base_url, panel dims,
        # ha_discovery_enabled all flow through there).
        if section_kind in ("broker", "app", "panel"):
            _apply_broker_change()
        return redirect_to_section(section_kind)

    if section_kind.startswith("renderer-"):
        rid = section_kind.removeprefix("renderer-")
        renderer = renderers().get(rid)
        if renderer is None:
            return Response(f"unknown renderer {rid!r}", status=404)
        # device_setting fields belong on the device card, not the
        # renderer card. Filter them here too so a hand-crafted POST
        # to the renderer endpoint can't override per-device tuning.
        fields = [f for f in renderer.manifest.get("settings", []) if not f.get("device_setting")]
        values = values_from_form(fields)
        store.update_for_namespace("renderers", rid, values, fields)
        # Per-renderer Enabled toggle lives outside the manifest, so it's
        # stored in a sibling section keyed by id. Browsers don't submit
        # unchecked checkboxes, treat the field's absence as "off".
        enabled = coerce_form_value({"type": "switch"}, request.form.get("_enabled"))
        existing = store.get_section("renderers_enabled")
        store.patch_section("renderers_enabled", {**existing, rid: bool(enabled)})
        flash(f"{renderer.name} settings saved.", "ok")
        return redirect_to_section(section_kind)

    if section_kind.startswith("plugin-"):
        pid = section_kind.removeprefix("plugin-")
        plugin = plugins().get(pid)
        if plugin is None:
            return Response(f"unknown plugin {pid!r}", status=404)
        fields = list(plugin.manifest.get("settings", []))
        values = values_from_form(fields)
        store.update_for_namespace("plugins", pid, values, fields)
        flash(f"{plugin.name} settings saved.", "ok")
        return redirect_to_section(section_kind)

    if section_kind.startswith("device-"):
        did = section_kind.removeprefix("device-")
        device = devices().get(did)
        if device is None:
            return Response(f"unknown device {did!r}", status=404)
        fields = config_fields_from_schema(device.config_schema)
        if not fields:
            # No config schema at all, nothing to save. Refuse rather
            # than silently no-op so the route stays loud about misuse.
            return Response(f"device {did!r} has no configurable fields", status=400)
        values = values_from_form(fields)
        ok, err = device.validate_config(values)
        if not ok:
            flash(f"Invalid {device.name} config: {err}", "error")
            return redirect_to_section(section_kind)
        # Checked against the device kind's own rules and stored atomically.
        problem = device_service.save_device_config(store, devices(), device, values, fields)
        if problem:
            flash(f"{device.name} config not saved. {problem}", "error")
            return redirect_to_section(section_kind)
        if device.transport == "relay":
            # No broker, no direct poll: queue a sealed config-doc upload to
            # the panel's relay mailbox (applied on its next wake). Must
            # precede the config_topic check; relay instances may retain
            # dormant MQTT topics from their kind manifest.
            publisher = current_app.config.get("RELAY_PUBLISHER")
            if publisher is not None:
                publisher.on_config_change(did)
            flash(f"{device.name} config saved and queued for the relay.", "ok")
            return redirect_to_section(section_kind)
        if device.transport == "rest" or device.config_topic is None:
            # REST instances may retain dormant MQTT topics for a later
            # transport switch. They still receive saved config through
            # the next status poll, never through a broker publish.
            flash(f"{device.name} config saved.", "ok")
            return redirect_to_section(section_kind)
        tr = transport()
        try:
            tr.publish(
                device.config_topic,
                device_service.mqtt_config_payload(store, device, values),
                qos=1,
                retain=True,
            )
            flash(f"{device.name} config saved and published.", "ok")
        except RuntimeError as exc:
            # Saved-but-not-published: the next broker connect will retain
            # the saved value, but tell the user the publish didn't land.
            flash(f"{device.name} config saved, publish failed: {exc}", "error")
        return redirect_to_section(section_kind)

    return Response(f"unknown section {section_kind!r}", status=404)


# -- internals ----------------------------------------------------------


def _update_core(section_name: str, fields: list[dict[str, Any]]) -> str:
    """Apply a single core section's form values. Honours the secret-mask
    convention so re-submitting a masked field doesn't blow the value
    away."""
    values = values_from_form(fields)
    existing = settings_store().get_section(section_name)
    out: dict[str, Any] = dict(existing)
    for field in fields:
        name = str(field["name"])
        is_secret = bool(field.get("secret"))
        disk = f"{name}_secret" if is_secret else name
        incoming = values.get(name)
        if is_secret and incoming == SECRET_MASK:
            continue
        if is_secret and incoming == "":
            # An empty secret means "clear it"; drop the key from disk.
            out.pop(disk, None)
        else:
            out[disk] = incoming
    settings_store().update_section(section_name, out)
    return f"{section_name.capitalize()} settings saved."


def _apply_broker_change() -> None:
    """Hot-swap the MQTT transport on broker setting changes.

    Also reconciles the keep-warm browser pool: when the App-section
    toggle flips to off, stop the pool so the resident Chromium memory
    is freed. When it flips back on, the next render lazy-starts the
    pool (no work needed here)."""
    rebuild = current_app.config.get("REBUILD_TRANSPORT")
    if callable(rebuild):
        rebuild()
    pool = current_app.config.get("BROWSER_POOL")
    if pool is not None:
        from app.renderer import BrowserPool, keep_browser_warm
        from app.state.settings_store import SettingsStore

        store: SettingsStore = current_app.config["SETTINGS_STORE"]
        keep_warm = keep_browser_warm(store)
        if not keep_warm:
            try:
                pool.stop()
            except Exception:
                current_app.logger.exception("browser pool stop failed")
            # Replace with a fresh instance so a later re-enable can
            # lazy-start cleanly, the stopped one is one-shot.
            from app.app_factory import _stop_at_exit

            fresh = BrowserPool()
            current_app.config["BROWSER_POOL"] = fresh
            _stop_at_exit(fresh.stop)
