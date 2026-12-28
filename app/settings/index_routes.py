"""Settings index: ``GET /settings`` + ``GET /settings/<area>``.

The big ``_build_sections`` walker lives here too, it composes one
section dict per editable card across plugins, renderers, devices, and
the hardcoded core (App / Panel / Broker). The template walks the same
shape regardless of source. Helpers below (``_values_for_core``,
``_broker_mqtt_url``, ``_status_view``) exist solely to support that.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import abort, current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.wrappers import Response

from app import backup as _backup_mod
from app import (
    device_service,
    device_timetable,
    fraimic,
    meural,
    meural_pending,
    next_update,
    palette_profiles,
    samsung_frame,
    test_patterns,
)
from app import firmware_check as firmware_check_module
from app import install_id as install_id_module
from app import updater as _updater_mod
from app.button_actions import DEFAULT_BUTTON_MAP, registered_actions
from app.clock_text import clock_of
from app.device_loader import (
    Device,
    has_battery,
    has_buttons,
    marked_no_battery,
    supports_capability,
    uses_renderer_settings,
)
from app.ha_options import is_ha_addon
from app.network import detect_local_ip, docker_bridge_ip_warning, is_docker_bridge_ip, url_host
from app.online import online_enabled
from app.panel import PANEL_PRESET_CHOICES, PANEL_PRESETS
from app.state.settings_store import SECRET_MASK
from app.widget_options import localized_option_specs

from . import visionect_routes
from ._shared import (
    AREA_KINDS,
    AREAS,
    bp,
    config_fields_from_schema,
    device_kinds,
    device_status,
    devices,
    discovery_cache,
    format_discovered,
    format_relative,
    health_for_age,
    mark_unreadable_secrets,
    note_refresh_floor,
    plugins,
    render_for_admin,
    render_sync_sig,
    renderers,
    settings_store,
    take_button_map_draft,
)
from .field_defs import APP_FIELD_GROUPS, APP_FIELDS, BROKER_FIELDS, PANEL_FIELDS


def _pending_pairings() -> list[dict[str, Any]]:
    """Snapshot of currently-valid REST pairing codes for the Devices
    tab's Pair card. The store lives in app.config under
    ``PAIRING_STORE`` and is installed by app_factory. Defensive
    against the store not being installed (test paths without REST
    wiring) so the existing Settings page keeps rendering."""
    store = current_app.config.get("PAIRING_STORE")
    if store is None:
        return []
    return [
        {
            "code": p.code,
            "issued_at": p.issued_at,
            "expires_at": p.expires_at,
            "note": p.note,
            "seconds_left": max(0, int(p.expires_at - time.time())),
        }
        for p in store.list_pending()
    ]


def _control_panels_url(device: Device) -> str | None:
    from app import native_routes

    if native_routes.is_on() and native_routes.can_draw(device):
        return url_for("native_admin.library", device=device.id)
    return None


@bp.get("/displays")
def displays() -> str:
    """Read the same frame and timing data as device detail, without building its forms."""
    from app.history_routes import history_view
    from app.tz_resolve import app_timezone

    registry = devices()
    rows = []
    for device in sorted(registry.all(), key=lambda d: d.display_name.casefold()):
        if device.kind_of is None:
            continue
        kind = registry.get(device.kind_of)
        status = _status_view(device)
        if status["smart_sync"].get("state") == "off":
            status["smart_sync"]["next_update"] = next_update.view_for_device(device)
        overview = _device_overview(device, {"status": status, "state": {}})
        battery = overview["battery"]
        low = battery["low"]
        health = status["health"]
        rows.append(
            {
                "id": device.id,
                "name": device.display_name,
                "model": kind.display_name if kind else device.kind_of,
                "health": health,
                "seen": status["relative"],
                "low": low,
                "power": battery["value"] if status["parsed"] else "Unknown",
                "attention": low or health != "ok",
                "control_panels_url": _control_panels_url(device),
                "overview": overview,
            }
        )
    recent = history_view(
        current_app.config["EVENT_LOG"].list(type="push", exclude_statuses=("warmed",), limit=8),
        fold_presses=True,
    )
    return render_template(
        "displays.html",
        fleet=rows,
        recent=recent[:3],
        today=datetime.now(app_timezone()).strftime("%A, %d %B %Y").replace(", 0", ", "),
    )


@bp.get("/settings/find")
def find_settings() -> str:
    return render_template("settings_find.html")


@bp.get("/settings")
def settings() -> Response:
    """Land on the Server sub-page by default."""
    return redirect(url_for("auth.settings_area", area="server"))


@bp.get("/settings/<area>", endpoint="settings_area")
def settings_area(area: str) -> str | Response:
    """Render one sub-page of /settings, scoped to a single area
    (server / renderers / devices / plugins)."""
    if area not in AREA_KINDS:
        return Response(f"unknown settings area {area!r}", status=404)
    # Only the kinds this tab shows get built. The device view-models in
    # particular are the dear part of a render (status, timetable, palette
    # and firmware lookups per display), and the Server tab has no use for
    # them.
    sections = _build_sections(AREA_KINDS[area])
    # Server tab: replace the single "App" card with the seven grouped
    # section cards (Network / Location / Quiet hours / Low-battery /
    # Display / Marketplace / Privacy). The Broker + Virtual-panel
    # cards stay where they are. ``app_field_groups`` is None on
    # other tabs so the template's conditional skips it.
    app_field_groups: list[dict[str, Any]] | None = None
    if area == "server":
        app_field_groups = _build_app_field_groups()
        sections = [s for s in sections if s["kind"] != "app"]
    # Devices area needs the kinds list (for the Add-device form) so the
    # template doesn't have to dig into the registry directly.
    # Sorted by the name the picker shows, since that is what a person
    # scans for (#344); the registry's own order is by folder id.
    device_kinds_list = (
        sorted(
            ({"id": d.id, "name": d.name, "panel": d.panel} for d in device_kinds()),
            key=lambda k: str(k["name"]).casefold(),
        )
        if area == "devices"
        else []
    )
    discovered = (
        [d for d in format_discovered(discovery_cache().all()) if d["id"] not in devices().devices]
        if area == "devices"
        else []
    )
    # Issue #17: the Discovered strip splits by transport so the
    # structural distinction (REST auto-claim by MAC vs MQTT
    # publishes-on-topic) is visible at a glance, not buried in a
    # single green pill. ``parsed.transport == "rest"`` flags
    # auto-claim rows; everything else (no parsed.transport, or
    # an explicit ``"mqtt"``) lands in the MQTT group.
    discovered_rest = [d for d in discovered if d.get("parsed", {}).get("transport") == "rest"]
    discovered_mqtt = [d for d in discovered if d.get("parsed", {}).get("transport") != "rest"]
    # Signature of what we're rendering, so the client-side poller knows
    # the baseline and can auto-refresh when the discovered set changes.
    discovered_sig = ",".join(sorted(f"{d['id']}:{d.get('kind') or ''}" for d in discovered))

    # System page payload: current update state + cached check + recent
    # history + on-disk backups. The check is NOT auto-refreshed (it hits
    # the network); the user clicks "Check for updates" to refresh.
    system_state = None
    system_last_check = None
    system_history: list[Any] = []
    system_backups: list[Any] = []
    system_webhook_token_set = False
    # One-shot reveal after /settings/system/webhook/regenerate, pop
    # so a refresh doesn't re-show the token. Only honoured on the
    # System tab, which is the only place the modal renders.
    system_webhook_reveal_token = (
        session.pop("_webhook_token_reveal", "") if area == "system" else ""
    )
    # Agent access card: whether the feature is on and whether an agent has
    # connected. The switch, token and instructions live on the Agent page.
    from app import experiments as _experiments

    system_mcp_enabled = _experiments.is_enabled("mcp")
    system_mcp_token_set = False
    # Which bridge has actually connected, and whether it's behind the release
    # this repo ships. Stays empty until something calls /api/mcp, which is what
    # keeps the card out of the way on an install that never uses an agent.
    from app import mcp_bridge as _mcp_bridge

    system_mcp_bridge = _mcp_bridge.status(settings_store())
    # Features card: one row per catalogued switch, with the resolved state
    # and whether an env var pins it (row renders read-only then).
    # ``needs_online`` marks a row whose feature is hosted on api.tesserae.ink
    # and is therefore inert while the master online switch is off. Enabling
    # such a flag used to change nothing with no explanation anywhere (#224).
    _online_on = _firmware_check_enabled()
    system_experiments = [
        {
            **entry,
            "enabled": _experiments.is_enabled(entry["name"]),
            "env_forced": _experiments.env_override(entry["name"]) is not None,
            "needs_online": entry["name"] in _experiments.REQUIRES_ONLINE and not _online_on,
        }
        for entry in _experiments.CATALOG
    ]
    # Same one-shot pattern for TRMNL access tokens after devices_add
    # creates a trmnl_client instance. Only honoured on the Devices
    # tab, that's where the modal lives and where the user is when
    # the redirect lands.
    trmnl_token_reveal: dict[str, Any] | None = (
        session.pop("_trmnl_token_reveal", None) if area == "devices" else None
    )
    in_container = bool(os.environ.get("TESSERAE_IN_DOCKER"))
    # Set by installers that own the upgrade path themselves, so the
    # Settings → System card can point at their command instead of the
    # generic "re-run install.sh" advice. ``community-script`` is the
    # Proxmox VE helper script (``update`` in the container shell).
    install_method = os.environ.get("TESSERAE_INSTALL_METHOD", "").strip()
    system_release_check = None
    system_release_pending = False
    system_release_offline = False
    system_git_available = True
    if area == "system":
        upd = current_app.config["UPDATER"]
        # Three install shapes:
        #  - Docker (``TESSERAE_IN_DOCKER`` set): no .git in the image,
        #    use release API.
        #  - Bare non-git (pip wheel, release tarball, etc.): also no
        #    .git, same release-API view. Without this branch the page
        #    flashed "Update state unavailable: not a git repository"
        #    on every load.
        #  - Git checkout: full in-app updater (check / apply / rollback).
        system_git_available = upd.has_git_repo()
        if in_container or not system_git_available:
            # Skip the API check under ``app.testing`` so tests don't
            # start network threads, the rest of the branch (the docker /
            # bare-install hint) still renders. Outside tests this never
            # waits on GitHub: it renders what is cached and the page
            # polls /settings/system/release-check while a refresh runs.
            # The check asks api.github.com, so like every other outbound
            # call it waits for Online features: an opted-out install
            # makes no request just because someone opened this page.
            system_release_offline = not online_enabled(settings_store())
            if not current_app.testing and not system_release_offline:
                system_release_check = upd.release_check_status(
                    current_app.config.get("APP_VERSION", "0.0.0")
                )
                system_release_pending = upd.release_check_pending()
        else:
            try:
                system_state = upd.current_state()
            except _updater_mod.UpdaterError as err:
                flash(f"Update state unavailable: {err}", "error")
            system_last_check = upd.last_check
            system_history = list(reversed(upd.history()))
        system_backups = _backup_mod.list_all(current_app.config["DATA_ROOT"])
        # Surface only whether a webhook token is set, never the value
        # itself, so a screenshot of Settings → System doesn't leak it.
        # The disk key is ``webhook_token_secret`` (``_secret`` suffix
        # is the convention for masked fields); ``get_section`` returns
        # raw on-disk keys so we look up the suffixed form here.
        _app_raw = settings_store().get_section("app")
        system_webhook_token_set = bool(
            (_app_raw.get("webhook_token_secret") or _app_raw.get("webhook_token") or "").strip()
        )
        from app import mcp_tokens as _mcp_tokens

        system_mcp_token_set = bool(_mcp_tokens.list_tokens(settings_store()))

    # Auth state for the System → Authentication card. Cheap to compute,
    # so we read it for any tab, the template only uses it on System.
    from app import auth as _auth

    system_password_set = _auth.password_is_set(settings_store())
    system_password_required = _auth.password_required(settings_store())
    system_trusted_networks = _auth.trusted_networks(settings_store())
    system_trusted_networks_env = str(current_app.config.get("TRUSTED_NETWORKS") or "").strip()

    # Issue #16 unified Add-device card needs the default transport
    # (REST or MQTT) + a "broker_configured" flag so the MQTT branch
    # can show a "set up the broker first" warning band when no
    # external host is set. ``broker.host`` is the canonical signal
    # for the warning (per the design handoff); the built-in
    # embedded broker doesn't satisfy it, so the user has to point
    # at a configured external host before adding MQTT devices.
    if area == "devices":
        _app_raw = settings_store().get_section("app")
        _broker_raw = settings_store().get_section("broker")
        default_transport = (_app_raw.get("default_transport") or "rest").strip().lower()
        if default_transport not in ("rest", "mqtt"):
            default_transport = "rest"
        broker_configured = bool((_broker_raw.get("host") or "").strip())
        kind_default_rows = _build_kind_default_rows()
    else:
        default_transport = "rest"
        broker_configured = False
        kind_default_rows = []

    visionect_kinds, visionect_listener = (
        visionect_routes.add_card_context() if area == "devices" else ([], None)
    )
    fraimic_kinds = (
        [
            {"value": d.id, "label": str(d.name)}
            for d in fraimic.fraimic_kinds(current_app.config["DEVICE_REGISTRY"])
            if d.id != fraimic.KIND  # the catalog models; the generic kind is the fallback
        ]
        if area == "devices"
        else []
    )

    return render_template(
        "settings.html",
        sections=sections,
        app_field_groups=app_field_groups,
        active_area=area,
        areas=AREAS,
        device_kinds=device_kinds_list,
        panel_preset_choices=PANEL_PRESET_CHOICES if area == "devices" else [],
        panel_presets=PANEL_PRESETS if area == "devices" else {},
        discovered_devices=discovered,
        discovered_rest=discovered_rest,
        discovered_mqtt=discovered_mqtt,
        discovered_sig=discovered_sig,
        visionect_kinds=visionect_kinds,
        fraimic_kinds=fraimic_kinds,
        meural_pending=_meural_pending_view() if area == "devices" else {},
        visionect_listener=visionect_listener,
        default_transport=default_transport,
        broker_configured=broker_configured,
        # Drives the OpenDisplay transport branch: a Tesserae that can
        # reach Home Assistant (the add-on, or any install with the Home
        # Assistant Core plugin configured) gets the push (opendisplay_ha)
        # form, otherwise the bridge instructions.
        opendisplay_via_ha=is_ha_addon() or _ha_core_configured(),
        opendisplay_add=_opendisplay_add_view() if area == "devices" else {},
        in_ha=is_ha_addon(),
        kind_default_rows=kind_default_rows,
        # When set (via ?calibrating=<id>), the matching device card shows
        # the "which number is in the top-left?" answer form.
        calibrating=request.args.get("calibrating") or "",
        system_state=system_state,
        system_last_check=system_last_check,
        system_history=system_history,
        system_backups=system_backups,
        system_dev_mode=bool(current_app.debug),
        # The official Docker image sets TESSERAE_IN_DOCKER=1 so the
        # Settings → System tab can hide the in-app self-update card
        # (a layered filesystem would lose changes on the next image
        # rebuild) and show a "docker pull" hint instead.
        system_in_container=in_container,
        system_git_available=system_git_available,
        system_install_method=install_method,
        system_release_check=system_release_check,
        system_release_offline=system_release_offline,
        system_release_pending=system_release_pending,
        system_webhook_token_set=system_webhook_token_set,
        system_webhook_reveal_token=system_webhook_reveal_token,
        system_mcp_enabled=system_mcp_enabled,
        system_mcp_token_set=system_mcp_token_set,
        system_mcp_bridge=system_mcp_bridge,
        system_experiments=system_experiments,
        system_password_set=system_password_set,
        system_password_required=system_password_required,
        system_trusted_networks=system_trusted_networks,
        system_trusted_networks_env=system_trusted_networks_env,
        # v0.70.0: install-identifier metadata for the Settings -> System
        # "Install identifier" section (regeneration button + display).
        install_id_meta=(
            install_id_module.read_metadata(Path(current_app.config["DATA_ROOT"]))
            if area == "system"
            else None
        ),
        # Master online-features switch state (on by default), so the System
        # tab can render the "Online features" switch. Governs every outbound
        # api.tesserae.ink call: update checks + the marketplace install count.
        online_features_enabled=(_firmware_check_enabled() if area == "system" else True),
        trmnl_token_reveal=trmnl_token_reveal,
        # Pending REST pairing codes for the Devices area's Pair card.
        # Only computed on the devices tab; the template doesn't reference
        # it elsewhere. Empty list when no codes are live OR when the
        # store isn't wired (the testing harness doesn't always install
        # one).
        pairing_codes=_pending_pairings() if area == "devices" else [],
        pairing_reveal=session.pop("_rest_pairing_reveal", None),
        # About tab: version. Community + sponsor links come from the
        # app-wide context processor (community_*_url) since the footer and
        # the onboarding wrap-up step share the same set. ``APP_VERSION`` is
        # the version app_factory resolved at boot (from importlib.metadata
        # or the git tag fallback); reusing it keeps a single source of truth
        # across the About card and other surfaces.
        about_app_version=str(current_app.config.get("APP_VERSION") or "unknown"),
    )


# -- internals: section building ---------------------------------------


_SLEEP_INTERVAL_CHOICES: list[dict[str, Any]] = [
    {"value": 60, "label": "1 minute"},
    {"value": 300, "label": "5 minutes"},
    {"value": 900, "label": "15 minutes"},
    {"value": 1800, "label": "30 minutes"},
    {"value": 3600, "label": "1 hour"},
]


def _build_kind_default_rows() -> list[dict[str, Any]]:
    """Build the per-kind defaults rows for the "Built-in device
    kinds" card on the Devices tab (issue #22).

    One entry per built-in kind (``device.kind_of is None``), in the
    same order the Add-device "Kind" dropdown surfaces them.
    ``has_override`` drives the MODIFIED badge; the rest of the dict
    is what the inline form needs to render preselected values.
    Plugin-defined kinds get a ``plugin_source`` annotation; that
    branch is deliberately empty for now (out of scope per the
    handoff) but the column is reserved so the template doesn't
    need to grow when it lands."""
    from app.state.kind_overrides import KindOverridesStore

    store = KindOverridesStore(current_app.config["DEVICE_DATA_ROOT"])
    rows: list[dict[str, Any]] = []
    for d in device_kinds():
        panel = d.panel or {}
        rows.append(
            {
                "id": d.id,
                "name": d.name,
                "icon": d.icon or "cpu",
                "current": {
                    "display_name": str(d.manifest.get("display_name_default") or d.name or ""),
                    "panel_preset": str(panel.get("preset") or "custom"),
                    "panel_w": int(panel.get("w") or 0),
                    "panel_h": int(panel.get("h") or 0),
                    "panel_orientation": str(panel.get("orientation") or "landscape"),
                    "sleep_interval_s": int(d.manifest.get("sleep_interval_s_default") or 300),
                },
                "has_override": store.has_override(d.id),
                "plugin_source": None,
                "save_endpoint": url_for("auth.devices_kind_defaults_save", kind_id=d.id),
                "reset_endpoint": url_for("auth.devices_kind_defaults_reset", kind_id=d.id),
            }
        )
    return rows


def _build_app_field_groups() -> list[dict[str, Any]]:
    """Compose the seven grouped section cards for the redesigned
    Settings → Server page. Iterates ``APP_FIELD_GROUPS`` for the
    visual order + master-toggle wiring, then fans out the matching
    ``APP_FIELDS`` entries by their ``group`` key. Each group dict
    carries everything the template needs:

    * ``title`` / ``description`` / ``icon`` – the section header.
    * ``master_field`` (or None) – the field with ``group_role:
      "master"`` whose switch lives in the header row.
    * ``master_state`` – the current value of the master, so dependent
      controls below can render dimmed on the first paint.
    * ``fields`` – dependent + plain fields, in declared order.
    * ``meta_label`` / ``meta_value`` – read-only chip pinned to the
      header (currently Network gets the NETWORK IP).

    The shape mirrors a regular section dict (``id`` / ``state`` /
    ``endpoint``) so the template can render the group with the same
    form-post path the legacy App card uses; the save handler still
    receives a flat ``{name: value}`` POST.
    """
    store = settings_store()
    app_raw = store.get_section("app")
    state = _values_for_core("app", APP_FIELDS, app_raw)
    app_fields = _app_fields_with_locale_choices()
    endpoint = url_for("auth.settings_update", section_kind="app")
    network_ip = detect_local_ip()

    groups: list[dict[str, Any]] = []
    for spec in APP_FIELD_GROUPS:
        group_fields = [f for f in app_fields if f.get("group") == spec["id"]]
        master_field = next(
            (f for f in group_fields if f.get("group_role") == "master"),
            None,
        )
        # Dependent + plain fields render under the section body. The
        # master keeps its place in the header so it isn't duplicated.
        # ``hidden: True`` marks legacy fields that still load off disk
        # but no longer render in the UI (v0.69.6 retired the flat
        # ``latitude`` / ``longitude`` pair on the location group in
        # favour of the ``location_search`` picker; keeping them in
        # ``APP_FIELDS`` avoids "unknown key" grumbles from a pre-v0.69.6
        # settings.json).
        body_fields = [
            f for f in group_fields if f.get("group_role") != "master" and not f.get("hidden")
        ]
        master_state = state.get(master_field["name"]) if master_field else None
        meta_value = None
        if spec.get("meta_label") == "NETWORK IP":
            meta_value = network_ip
        groups.append(
            {
                "id": spec["id"],
                "title": spec["title"],
                "description": spec["description"],
                "icon": spec["icon"],
                "master_field": master_field,
                "master_state": master_state,
                "fields": body_fields,
                "state": state,
                "endpoint": endpoint,
                "meta_label": spec.get("meta_label"),
                "meta_value": meta_value,
            }
        )
    return groups


_TEST_PATTERN_GAMUT_LABELS: dict[str, tuple[str, ...]] = {
    "waveshare_e6": ("black", "white", "yellow", "red", "blue", "green"),
    # BWRY has no blue or green ink. Without this entry the lookup below
    # falls back to the E6 row and the solid-fill picker offers a PicPak
    # two colours it physically cannot paint.
    "bwry_4": ("black", "white", "yellow", "red"),
    # Grayscale panels have levels, not inks. Without these the lookup
    # falls back to the E6 row and offers a grey panel six colours it
    # cannot paint.
    "gray_4": ("black", "dark grey", "light grey", "white"),
    "gray_8": tuple(f"level {i}" for i in range(8)),
    "gray_16": tuple(f"level {i}" for i in range(16)),
    "inky_7colour": (
        "black",
        "white",
        "green",
        "blue",
        "red",
        "yellow",
        "orange",
    ),
}

_TEST_PATTERN_GAMUT_HEXES: dict[str, tuple[str, ...]] = {
    "waveshare_e6": (
        "#000000",
        "#ffffff",
        "#ffff00",
        "#ff0000",
        "#0000ff",
        "#00ff00",
    ),
    # Nominal (not measured) primaries: this picker drives a solid-fill
    # test pattern, whose point is to send the panel a pure palette index
    # and see what the ink actually does. Feeding it measured values
    # would beg the question.
    "bwry_4": ("#000000", "#ffffff", "#ffff00", "#ff0000"),
    # Nominal ramps for the same reason as BWRY above: the solid-fill
    # pattern's job is to send one pure level and see what the panel
    # actually prints, which is exactly the measurement a calibrated
    # ramp is derived from. Feeding it the calibrated values would beg
    # the question.
    "gray_4": ("#000000", "#555555", "#aaaaaa", "#ffffff"),
    "gray_8": tuple(f"#{v:02x}{v:02x}{v:02x}" for v in (round(i * 255 / 7) for i in range(8))),
    "gray_16": tuple(f"#{i * 17:02x}{i * 17:02x}{i * 17:02x}" for i in range(16)),
    "inky_7colour": (
        "#000000",
        "#ffffff",
        "#00ff00",
        "#0000ff",
        "#ff0000",
        "#ffff00",
        "#ff8c00",
    ),
}


def _orphan_state_counts_for(device: Device) -> dict[str, Any]:
    """Peek at how much per-device state a delete-with-wipe would touch.
    Returns counts for the modal's checkbox row; the template hides
    the row when ``total`` is 0. Cheap to compute; the page store +
    event log queries are indexed."""
    from pathlib import Path

    from app import device_cleanup as _cleanup

    summary = _cleanup.list_orphan_state(
        device_id=device.id,
        page_store=current_app.config["PAGE_STORE"],
        event_log=current_app.config["EVENT_LOG"],
        settings_store=settings_store(),
        data_root=Path(current_app.config["DATA_ROOT"]),
        devices=current_app.config.get("DEVICE_REGISTRY"),
    )
    return {
        "page_count": len(summary.page_ids),
        "event_count": summary.event_count,
        "settings_count": summary.setting_keys_devices + summary.setting_keys_renderers,
        "has_calibration_image": summary.has_calibration_image,
        # Pages kept for a live co-owner, with this device dropped from their
        # binding. Counted separately so the modal doesn't imply they're deleted.
        "unbound_page_count": len(summary.unbound_page_ids),
        # History rows kept because they also went to another device, with this
        # one dropped from their delivery chips. Counted separately for the same
        # reason: they aren't being deleted (#229).
        "relabelled_event_count": summary.relabelled_event_count,
        "total": summary.total,
    }


_DEPTH_LABELS: dict[str, str] = {"mono": "Mono", "gray_4": "4-level grey"}


def _colour_depth_for(device: Device) -> dict[str, Any] | None:
    """The Colour depth control for a device whose kind declares
    ``colour_depths`` (mono or 4-level grey on the same board), else None.

    ``options`` map each depth to its renderer id, so the control posts the
    same ``renderer_id`` field the renderer picker does. ``enabled`` is
    False until the firmware has advertised ``gray_4``; ``value`` is the
    stored pick (so a grey pick waiting on firmware still shows) and
    ``in_use`` the depth actually rendered. ``prompt`` is True when the
    device is on mono, can paint grey, and nobody chose "Keep mono"."""
    from app.device_loader import colour_depths

    if device.kind_of is None:
        return None
    kind = devices().get(device.kind_of)
    depths = colour_depths(kind.manifest) if kind is not None else {}
    if not depths:
        return None
    primary = kind.renderer_ids[0] if kind is not None and kind.renderer_ids else ""
    options = [
        {"value": rid, "label": _DEPTH_LABELS.get(gamut, gamut)} for gamut, rid in depths.items()
    ]
    picked = device.manifest.get("renderer_pick") or device.manifest.get("renderer_id") or primary
    in_use = device.manifest.get("renderer_id") or primary
    capable = device_service.advertises_gamut(device, "gray_4")
    in_use_gamut = next((g for g, r in depths.items() if r == in_use), "mono")
    picked_gamut = next((g for g, r in depths.items() if r == picked), "mono")
    return {
        "options": options,
        "value": picked,
        "enabled": capable,
        "in_use": in_use_gamut,
        "in_use_label": _DEPTH_LABELS.get(in_use_gamut, in_use_gamut),
        "waiting": picked_gamut != in_use_gamut,
        "grey_renderer": depths.get("gray_4", ""),
        "prompt": (
            capable
            and in_use_gamut == "mono"
            and "gray_4" in depths
            and not device.manifest.get("grey_prompt_dismissed")
        ),
    }


def _renderer_choice_for(device: Device) -> dict[str, Any] | None:
    """The renderer picker for a device whose kind offers more than one.

    Most kinds have a single renderer, so this returns ``None`` and the
    card shows no picker. When a kind lists two or more (``trmnl_client``:
    1-bit ``trmnl_png`` vs 16-grey ``trmnl_png_gray16``), surface a
    dropdown: the extension-matching auto-select can't tell two ``.png``
    renderers apart, so the operator picks. ``value`` is the active
    renderer id (the kind's first when nothing is pinned)."""
    if device.kind_of is None:
        return None
    kind = devices().get(device.kind_of)
    rids = list(getattr(kind, "renderer_ids", []))
    if len(rids) < 2:
        return None
    from app.device_loader import colour_depths

    if kind is not None and colour_depths(kind.manifest):
        return None  # shown as the Colour depth control instead
    reg = renderers()
    options: list[dict[str, str]] = []
    for rid in rids:
        base = reg.get(rid)
        options.append({"value": rid, "label": base.name if base is not None else rid})
    return {"options": options, "value": device.manifest.get("renderer_id") or rids[0]}


def _has_custom_image(instance_id: str) -> bool:
    """True when the device has a user-uploaded calibration image on
    disk. Used to conditionally surface the "Your uploaded image"
    pattern in the picker + the delete button."""
    from pathlib import Path

    path = Path(current_app.config["DATA_ROOT"]) / "calibration_images" / f"{instance_id}.png"
    return path.exists()


def _palette_profile_slug_for(device: Device) -> str:
    """Read the device's active palette profile slug from the settings
    store.

    Self-heals for panels whose gamut has a matching profile family
    (spectra6 / inky_7colour / bwry_4): when the stored slug is empty OR
    points at a profile that no longer resolves, backfill the family's
    default bundled slug and persist it. This keeps the Calibration
    tab's tone / palette section rendered across saves that would
    otherwise leave the slug in a broken state (issue #52 follow-up,
    the "section vanishes after saving a slider" symptom).

    Devices whose gamut has no matching family (mono, rgb24, rgb16)
    still return "" so the section stays hidden as intended. ``bwry_4``
    joined the families with profiles in v0.282.0, and self-heals to its
    NOMINAL preset, which renders identically to no profile at all, so
    unlocking the tab doesn't restyle a PicPak that already looks right.
    """
    raw = settings_store().get_for_runtime(
        "devices",
        device.id,
        [{"name": "palette_profile_slug", "type": "string", "default": ""}],
    )
    slug = str(raw.get("palette_profile_slug") or "").strip()

    family = _palette_family_for(device)
    if not family:
        return slug

    if slug and _resolves_to_profile(slug):
        return slug

    from app.palette_profiles.bundled import default_slug_for

    fallback = default_slug_for(family)
    if slug != fallback:
        settings_store().update_for_namespace(
            "devices",
            device.id,
            {"palette_profile_slug": fallback},
            [{"name": "palette_profile_slug", "type": "string", "default": ""}],
        )
    return fallback


def _resolves_to_profile(slug: str) -> bool:
    """True when a slug resolves to a bundled or on-disk user profile.
    Used by the slug self-heal to detect stale slugs that would otherwise
    hide the tone editor."""
    if palette_profiles.bundled_profile(slug) is not None:
        return True
    from pathlib import Path

    store = palette_profiles.PaletteProfileStore(Path(current_app.config["DATA_ROOT"]))
    return store.load(slug) is not None


def _palette_family_for(device: Device) -> str:
    """Which palette-profile family a device's picker filters against.

    Maps panel gamut to the bundled profile family: ``waveshare_e6`` /
    ``spectra_6`` → ``spectra6``, ``inky_7colour`` / ``acep_7colour``
    → ``inky_7colour``, ``bwry_4`` → ``bwry_4``. Panels without a
    matching profile family (mono, ``rgb24``, ``rgb16``, unknown gamut)
    return empty so the section builder can null out every palette
    endpoint for them; the whole Calibration-tab palette + tone editor
    then hides on the template side.

    Empty gamut is treated as ``spectra6`` (legacy default for the
    fleet majority) so devices that haven't declared a gamut yet
    still see the picker.
    """
    panel = device.panel or {}
    gamut = str(panel.get("gamut") or "").strip()
    if gamut in ("inky_7colour", "acep_7colour"):
        return "inky_7colour"
    if gamut in ("waveshare_e6", "spectra_6", ""):
        return "spectra6"
    if gamut == "bwry_4":
        return "bwry_4"
    # Grayscale ramps. These profiles carry no ``palette`` at all, only
    # a ``gray`` ramp of what the panel's levels actually print, which
    # is what the grey packers quantise against.
    if gamut in ("gray_4", "gray_8", "gray_16"):
        return gamut
    # mono, rgb24, rgb16, unknown: no bundled profile family applies,
    # hide the picker rather than showing incompatible Spectra 6
    # profiles as the pre-v0.69.11 default did.
    return ""


def _palette_profile_colors_for(device: Device) -> list[dict[str, str]] | None:
    """Ordered list of the active profile's palette colours for the
    colour-picker grid on the Calibration tab. Returns None when no
    profile is applied (the template hides the picker in that case)."""
    slug = _palette_profile_slug_for(device)
    if not slug:
        return None
    profile = palette_profiles.bundled_profile(slug)
    if profile is None:
        from pathlib import Path

        store = palette_profiles.PaletteProfileStore(Path(current_app.config["DATA_ROOT"]))
        profile = store.load(slug)
    if profile is None:
        return None
    # Grayscale panels edit a ramp, not named inks. Same editor grid and
    # the same ``<input type="color">`` cells, keyed ``level0..levelN``,
    # so one level per cell and the live preview's query params line up.
    # Without this a grey panel was offered Spectra 6 ink pickers that
    # its profile has no slots for and its packer would never read.
    family = _palette_family_for(device)
    if family in ("gray_4", "gray_8", "gray_16"):
        levels = {"gray_4": 4, "gray_8": 8}.get(family, 16)
        ramp = profile.gray.as_tuples(levels) or _test_pattern_gray_ramp(levels)
        return [
            {
                "name": f"level{i}",
                "label": f"Level {i}" + (" (black)" if i == 0 else ""),
                "hex": f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}",
            }
            for i, rgb in enumerate(ramp)
        ]
    out = [
        {"name": "black", "label": "Black", "hex": profile.palette.black},
        {"name": "white", "label": "White", "hex": profile.palette.white},
        {"name": "yellow", "label": "Yellow", "hex": profile.palette.yellow},
        {"name": "red", "label": "Red", "hex": profile.palette.red},
    ]
    # A 4-ink BWRY panel stops here. ``PaletteColors`` keeps six slots so
    # the stored schema is identical for every family, but the quantizer
    # slices a profile palette to the gamut's length, so blue / green are
    # discarded before dithering. Offering them would be two swatches
    # that silently do nothing.
    #
    # Scoped to bwry_4 on purpose. Trimming by the gamut's palette length
    # generalises better, but it is not behaviour-neutral for the other
    # families (a spectra6 profile carrying an orange would lose it), and
    # this change is meant to touch PicPak only. Every other gamut takes
    # the original path below unchanged.
    if family == "bwry_4":
        return out
    out.append({"name": "blue", "label": "Blue", "hex": profile.palette.blue})
    out.append({"name": "green", "label": "Green", "hex": profile.palette.green})
    if profile.palette.orange:
        out.append({"name": "orange", "label": "Orange", "hex": profile.palette.orange})
    return out


def _test_pattern_gray_ramp(levels: int) -> tuple[tuple[int, int, int], ...]:
    """Evenly-spaced fallback so the ramp editor still populates on a
    profile that carries no ``gray`` block (a colour profile applied to a
    grey panel, or one saved before ramps existed)."""
    from app.test_patterns import gray_ramp_palette

    return gray_ramp_palette(levels)


def _palette_profile_tone_for(device: Device) -> dict[str, Any]:
    """Active profile's tone + dither values, or the neutral defaults
    when no profile is applied. Feeds the tone-editor sliders in the
    Calibration tab so they pre-populate on render."""
    slug = _palette_profile_slug_for(device)
    if not slug:
        return {
            "exposure": 0,
            "s_curve": 0,
            "serpentine": False,
            "diffusion_strength": 100,
            "bundled": False,
            "editable": False,
        }
    profile = palette_profiles.bundled_profile(slug)
    if profile is None:
        from pathlib import Path

        store = palette_profiles.PaletteProfileStore(Path(current_app.config["DATA_ROOT"]))
        profile = store.load(slug)
    if profile is None:
        return {
            "exposure": 0,
            "s_curve": 0,
            "serpentine": False,
            "diffusion_strength": 100,
            "bundled": False,
            "editable": False,
        }
    return {
        "exposure": profile.tone.exposure,
        "s_curve": profile.tone.s_curve,
        "serpentine": profile.dither.serpentine,
        "diffusion_strength": profile.dither.diffusion_strength,
        "smoothing_radius": profile.edges.smoothing_radius,
        "preserve_line_art": profile.edges.preserve_line_art,
        "protect_native_colours": profile.edges.protect_native_colours,
        "lab_compress_min": profile.tone.lab_compress_min,
        "lab_compress_max": profile.tone.lab_compress_max,
        "color_match": profile.dither.color_match,
        "bundled": profile.bundled,
        "editable": True,
    }


def _palette_profile_choices_for(device: Device) -> list[dict[str, Any]]:
    """Bundled + user profiles offered to this device, scoped to the
    matching palette family. Empty for panels whose gamut has no
    bundled profile family (mono, ``bwry_4``, ``rgb24``, ``rgb16``);
    the section builder null-gates the palette endpoints in that case
    so the picker hides entirely (v0.69.11)."""
    from app.settings.palette_routes import profile_choices_for

    family = _palette_family_for(device)
    if not family:
        return []
    return profile_choices_for(family)


def _test_pattern_colors_for(device: Device) -> list[dict[str, Any]]:
    """Palette entries for the solid-fill colour picker on the
    Calibration tab. Snap to the device's declared gamut so the labels
    line up with the panel's actual colours; unknown gamuts fall back
    to the E6 default palette. Returns a list of ``{index, label, hex}``
    dicts keyed for the template. Empty list on mono panels: the
    solid-fill pattern isn't offered there, so the picker has nothing
    to gate."""
    panel = device.panel or {}
    gamut = str(panel.get("gamut") or "waveshare_e6")
    if gamut == "mono":
        return []
    labels = _TEST_PATTERN_GAMUT_LABELS.get(gamut, _TEST_PATTERN_GAMUT_LABELS["waveshare_e6"])
    hexes = _TEST_PATTERN_GAMUT_HEXES.get(gamut, _TEST_PATTERN_GAMUT_HEXES["waveshare_e6"])
    return [
        {"index": i, "label": labels[i], "hex": hexes[i]}
        for i in range(min(len(labels), len(hexes)))
    ]


def _build_sections(kinds: set[str] | None = None) -> list[dict[str, Any]]:
    """One section dict per editable card. ``kinds`` names the section
    kinds to build (an ``AREA_KINDS`` entry); ``None`` builds them all.
    Kinds left out are skipped outright rather than built and dropped,
    which is what keeps a Server-tab render from paying for every
    device's status, timetable and firmware lookups."""

    def wanted(kind: str) -> bool:
        return kinds is None or kind in kinds

    store = settings_store()
    sections: list[dict[str, Any]] = []

    app_raw = store.get_section("app") if wanted("app") or wanted("panel") else {}
    if wanted("app"):
        sections.append(
            {
                "id": "app",
                "kind": "app",
                "title": "App",
                "blurb": "Where Tesserae lives on the network.",
                "fields": _app_fields_with_locale_choices(),
                "state": _values_for_core("app", APP_FIELDS, app_raw),
                "endpoint": url_for("auth.settings_update", section_kind="app"),
                "meta": {"Network IP": detect_local_ip()},
            }
        )

    if wanted("broker"):
        broker_raw = store.get_section("broker")
        broker_blurb = "Tesserae publishes frames here; devices subscribe."
        if current_app.config.get("HA_INGRESS_MODE"):
            broker_blurb = (
                "Tesserae publishes frames here; devices subscribe. "
                "Host, port, and credentials are managed in the Tesserae "
                "App's Configuration tab, changes there apply on the "
                "next App restart."
            )
        sections.append(
            {
                "id": "broker",
                "kind": "broker",
                "title": "MQTT broker",
                "blurb": broker_blurb,
                "fields": _broker_fields_with_client_id_hint(),
                "state": _values_for_core("broker", BROKER_FIELDS, broker_raw),
                "endpoint": url_for("auth.settings_update", section_kind="broker"),
                "meta": {"MQTT URL": _broker_mqtt_url(broker_raw)},
            }
        )

    # Virtual panel: the fallback canvas size for pages with no target
    # device (the "(any)" option in the page editor). Registered devices
    # bring their own panel, so this only matters before you've added a
    # device or for deliberately device-agnostic pages, hence it sits
    # below the broker rather than up top.
    if wanted("panel"):
        sections.append(
            {
                "id": "panel",
                "kind": "panel",
                "title": "Virtual panel",
                "blurb": "Fallback canvas size for pages with no target device. Pick a preset or set a custom size; Portrait flips width and height. Devices you register override this with their own panel.",
                "fields": PANEL_FIELDS,
                "state": _values_for_core("app", PANEL_FIELDS, app_raw),
                "endpoint": url_for("auth.settings_update", section_kind="panel"),
            }
        )

    enabled_map = store.get_section("renderers_enabled") if wanted("renderer") else {}
    for renderer in renderers().all() if wanted("renderer") else ():
        # Per-instance clones inherit the base renderer's settings; the
        # cards add no UI value and just create N rows of the same
        # form. Filter them out, clone ids always contain '__'
        # (see renderer_loader.clone_for_instances).
        if "__" in renderer.id:
            continue
        # Renderer-wide fields only. Fields flagged ``device_setting:
        # true`` (e.g. pi_bin's dither/saturation/contrast) live on the
        # device card instead so each panel can be tuned independently.
        all_fields = list(renderer.manifest.get("settings", []))
        fields = [f for f in all_fields if not f.get("device_setting")]
        has_device_fields = len(fields) != len(all_fields)
        sid = f"renderer-{renderer.id}"
        rid = renderer.id
        is_enabled = enabled_map.get(rid)
        if is_enabled is None:
            is_enabled = True
        blurb = renderer.manifest.get("description") or ""
        if has_device_fields:
            blurb = (
                (blurb + " " if blurb else "")
                + "Per-display settings live on each device card under "
                + "Settings → Devices so every panel can be tuned independently."
            ).strip()
        sections.append(
            {
                "id": sid,
                "kind": "renderer",
                "title": f"Renderer: {renderer.name}",
                "blurb": blurb,
                "fields": fields,
                "state": render_for_admin("renderers", renderer.id, fields),
                "endpoint": url_for("auth.settings_update", section_kind=sid),
                "enabled": bool(is_enabled),
                "supports_toggle": True,
                "meta": {
                    "Topic": renderer.topic,
                    "Retain": "yes" if renderer.retain else "no",
                    "Device": renderer.device,
                },
            }
        )

    # v0.69.17: sort device cards by display name (case-insensitive,
    # falling back to id for stability) so the list order stays
    # predictable across renders. ``devices().all()`` returns entries
    # in registry insertion order, which shifts as devices are added,
    # renamed, or re-registered from the Discovered strip; a user
    # scrolling Settings → Devices would otherwise see cards jump
    # around between saves.
    _instances = [d for d in devices().all() if d.kind_of is not None] if wanted("device") else []
    _instances.sort(key=lambda d: ((d.name or d.id).casefold(), d.id))
    for device in _instances:
        section = _build_device_section(store, device)
        if section is not None:
            sections.append(section)

    for plugin in plugins().plugins.values() if wanted("plugin") else ():
        fields = mark_unreadable_secrets(
            localized_option_specs(plugin, "settings"), "plugins", plugin.id
        )
        if not fields:
            continue
        sid = f"plugin-{plugin.id}"
        sections.append(
            {
                "id": sid,
                "kind": "plugin",
                "title": f"Plugin: {plugin.name}",
                "blurb": plugin.manifest.get("description") or "",
                "fields": fields,
                "state": render_for_admin("plugins", plugin.id, fields),
                "endpoint": url_for("auth.settings_update", section_kind=sid),
            }
        )

    return sections


def _mode_observation_view(device_id: str) -> dict[str, str] | None:
    """Show the phone's last confirmation separately from server transport/health."""
    facts = current_app.config["DEVICE_FACTS"].get(device_id) or {}
    observation = facts.get("mode_observation")
    if (
        not isinstance(observation, dict)
        or observation.get("mode") not in ("bluetooth", "wifi")
        or not isinstance(observation.get("source"), str)
        or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", observation["source"])
        or not isinstance(observation.get("observed_at"), str)
    ):
        return None
    try:
        observed = datetime.fromisoformat(observation["observed_at"].replace("Z", "+00:00"))
        if observed.tzinfo is None:
            return None
        observed_label = _stamp_label(observed.astimezone())
    except (ValueError, OverflowError, OSError):
        return None
    return {
        "mode": observation["mode"],
        "label": "Bluetooth" if observation["mode"] == "bluetooth" else "Wi-Fi",
        "observed_at": observation["observed_at"],
        "observed_label": observed_label,
    }


def _stamp_label(moment: datetime) -> str:
    """``2026-10-30 3:04:05 PM PDT`` / ``2026-10-30 15:04:05 PDT``: a dated
    reading in the app's clock style (display only)."""
    return f"{moment:%Y-%m-%d} {clock_of(moment, seconds=True)} {moment:%Z}"


def _repair_request_view(device: Device) -> dict[str, Any] | None:
    from app import mac_claim

    entry = mac_claim.pending_request(current_app, device.id)
    if entry is None:
        return None
    return {
        "relative": format_relative(max(0.0, time.time() - float(entry["at"]))),
        "ip": entry.get("ip") or "",
        "endpoint": url_for("auth.devices_allow_repair", instance_id=device.id),
        "dismiss_endpoint": url_for("auth.devices_dismiss_repair", instance_id=device.id),
    }


def _build_device_section(store: Any, device: Device) -> dict[str, Any] | None:
    """Build the view-model for one device instance: the dict the
    Devices table row, the quick panel, the device page and the
    calibration page all read from. ``None`` for built-in kinds, which
    are templates rather than bindable displays."""
    # Built-in kinds are templates, not bindable devices, they
    # never appear on the Devices tab. Every physical display is
    # represented by an instance (added manually or auto-registered
    # from the Discovered strip).
    if device.kind_of is None:
        return None
    sid = f"device-{device.id}"
    fields = _visible_config_fields(device)
    is_instance = device.kind_of is not None
    buttons = is_instance and has_buttons(device)
    # Picture-quality (dither / saturation / contrast) lives on the
    # clone renderer keyed ``<base_id>__<device_id>``, one clone
    # per renderer the device's kind consumes. Surface each clone's
    # device_setting-flagged fields as a "Picture quality" subsection;
    # the template renders them inside the combined form with the
    # name pattern ``<clone_id>:<field_name>`` so the save handler
    # can route each value back to the right clone's namespace.
    # Contrast + saturation moved to the Calibration tab in v0.67,
    # dither joined them in v0.68 (all three are colour-tuning
    # concerns, not hardware setup). ``calibrated`` was retired in
    # v0.68 too: the palette-profile picker now owns "which palette
    # does this device paint"; storage is preserved for backward
    # compat with older configs but the toggle no longer surfaces
    # in either tab.
    _CALIBRATION_TAB_FIELDS = {"contrast", "saturation", "dither"}
    _HIDDEN_TAB_FIELDS = {"calibrated"}
    picture_quality: list[dict[str, Any]] = []
    calibration_picture_quality: list[dict[str, Any]] = []
    if is_instance and uses_renderer_settings(device):
        for clone in renderers().for_device(device.id):
            all_dev_fields = [
                f for f in clone.manifest.get("settings", []) if f.get("device_setting")
            ]
            if not all_dev_fields:
                continue
            rendering_fields = [
                f
                for f in all_dev_fields
                if f["name"] not in _CALIBRATION_TAB_FIELDS and f["name"] not in _HIDDEN_TAB_FIELDS
            ]
            calibration_fields = [f for f in all_dev_fields if f["name"] in _CALIBRATION_TAB_FIELDS]
            base_id = clone.id.split("__", 1)[0]
            base_name = clone.name.split(" (", 1)[0]
            state = store.get_for_runtime("renderers", clone.id, all_dev_fields)
            if rendering_fields:
                picture_quality.append(
                    {
                        "clone_id": clone.id,
                        "base_id": base_id,
                        "base_name": base_name,
                        "fields": rendering_fields,
                        "state": state,
                    }
                )
            if calibration_fields:
                calibration_picture_quality.append(
                    {
                        "clone_id": clone.id,
                        "base_id": base_id,
                        "base_name": base_name,
                        "fields": calibration_fields,
                        "state": state,
                    }
                )
    section: dict[str, Any] = {
        "id": sid,
        "kind": "device",
        "title": f"Device: {device.name}",
        "icon": device.icon,
        "blurb": device.manifest.get("description") or "",
        "fields": fields,
        # Renderer picker: only present when the device's kind
        # offers more than one renderer (trmnl_client: 1-bit vs
        # 16-grey PNG). None hides the control via a Jinja check.
        "renderer_choice": (_renderer_choice_for(device) if is_instance else None),
        # Mono / 4-level grey boards (``colour_depths`` kinds) get a
        # Colour depth control in place of the renderer picker, and a
        # one-time upgrade prompt once their firmware advertises grey.
        "colour_depth": (_colour_depth_for(device) if is_instance else None),
        # Masked: a secret field (a Visionect frame's Wi-Fi password) never
        # goes back to the browser; saving the mask keeps the stored value.
        "state": (store.get_for_admin("devices", device.id, fields) if fields else {}),
        "endpoint": (url_for("auth.settings_update", section_kind=sid) if fields else None),
        # Single Save for the whole device card, the template
        # wraps the renderer-config + panel + quiet-hours fields
        # in one form posting here, and this handler fans out to
        # the same service helpers the per-subsection endpoints
        # call. Only present on instances (kinds aren't editable
        # in the UI). The per-subsection endpoints above stay
        # available for programmatic callers / direct hits.
        "combined_endpoint": (
            url_for("auth.devices_update_combined", instance_id=device.id) if is_instance else None
        ),
        "meta": _device_meta_block(device, is_instance),
        "connection_details": _device_connection_details(device, is_instance),
        "transport_badge": _transport_badge(device),
        "mode_observation": _mode_observation_view(device.id),
        "status": _status_view(device),
        # The palette choice, for the kinds whose palette is the
        # operator's to pick (see ``_palette_view``); None hides it.
        "palette": _palette_view(device) if is_instance else None,
        "opendisplay_delivery": _opendisplay_delivery(device) if is_instance else None,
        "meural_account": _meural_account_view(device) if is_instance else None,
        "delete_endpoint": (
            url_for("auth.devices_delete", instance_id=device.id) if is_instance else None
        ),
        # A registered device that lost its token and is asking for it
        # by MAC again (#515); None when there is no live request.
        "repair_request": _repair_request_view(device) if is_instance else None,
        # Counts for the delete-confirm modal (v0.69.2, issue
        # #48): what a checked "Also wipe" tickbox would drop.
        # Zero everywhere means the delete is already clean and
        # the UI can skip the checkbox row.
        "orphan_state": _orphan_state_counts_for(device) if is_instance else None,
        # Regenerate token, only present on devices that use
        # access tokens (TRMNL). The template gates the button
        # on this being non-None so a Pi/ESP32 card doesn't
        # grow a meaningless control.
        "regenerate_token_endpoint": (
            url_for("auth.devices_regenerate_token", instance_id=device.id)
            if is_instance and "access_token" in device.manifest
            else None
        ),
        # Reveal-token endpoint (issue #20). The Connection details
        # row shows the masked token; the Reveal button POSTs here
        # with an explicit confirmation and the route logs the
        # reveal to the EventLog for audit. Only present on devices
        # that have a token (REST + TRMNL); MQTT devices skip it.
        "reveal_token_endpoint": (
            url_for("auth.devices_reveal_token", instance_id=device.id)
            if is_instance and "access_token" in device.manifest
            else None
        ),
        # Transport flip (v0.52 Phase 1b). Instance-only; flips
        # between MQTT and REST without losing the device's id /
        # panel / per-clone renderer settings. ``transport`` is
        # the CURRENT transport, the template uses it to decide
        # the button label and the new value to POST. None on
        # kinds (only instances flip).
        # Push devices (OpenDisplay-via-HA) don't flip: there's no
        # broker to switch to and no REST poll to mint a token for,
        # the frame always goes out through the HA service call.
        # A REST-only client (native ESP32 firmware, KOReader, PicPak)
        # gets no "Switch to MQTT" either: the flip only rewrites the
        # manifest and the device would carry on over REST (#341). The
        # switch back to REST stays, so an instance of one left on MQTT
        # can be corrected.
        "set_transport_endpoint": (
            url_for("auth.devices_set_transport", instance_id=device.id)
            if is_instance
            and (
                device.transport == "mqtt"
                or (device.transport == "rest" and _transport_switchable(device))
            )
            else None
        ),
        "transport": device.transport if is_instance else None,
        # OpenDisplay setup helper: detects whether this Tesserae is
        # the HA add-on and points at the integration (HA path) or
        # the bridge (standalone). None for non-OpenDisplay kinds.
        "opendisplay_setup": _opendisplay_setup(device),
        # Visionect status band: listener up or port busy, and what the
        # bound sign is doing. None for other kinds.
        "visionect_setup": visionect_routes.setup_band(device),
        # The Display-name field reads ``device_name`` (raw) for
        # the input's value, separately from ``title`` (which gets
        # a "Device: " prefix for the card heading). Instance-only;
        # built-in kinds aren't editable, and ``None`` hides the
        # field via a Jinja ``is not none`` check.
        "device_name": device.name if is_instance else None,
        # Panel edit (orientation + dims) is only offered on
        # instances, kinds aren't shown here at all.
        "panel": device.panel if is_instance else None,
        "panel_rotation_options": (
            _rotation_options(_panel_with_tag_surface(device)) if is_instance else None
        ),
        "panel_endpoint": (
            url_for("auth.devices_update_panel", instance_id=device.id) if is_instance else None
        ),
        "device_id": device.id,
        "calibrate_endpoint": (
            url_for("auth.devices_calibrate", instance_id=device.id) if is_instance else None
        ),
        "calibrate_apply_endpoint": (
            url_for("auth.devices_calibrate_apply", instance_id=device.id) if is_instance else None
        ),
        # Colour test-pattern picker (Calibration tab). The
        # endpoint POSTs pattern_id + optional color_index and
        # pushes the resulting PNG through the device's real
        # renderer; the preview URL returns the same bytes as
        # an <img> source so the tab can show what will be
        # sent. Both are None on kinds since the push path is
        # instance-only. ``test_pattern_colors`` lists palette
        # entries as (index, label, hex) tuples for the solid-
        # fill picker; snap to the device's declared gamut so
        # the labels match the panel.
        "test_pattern_endpoint": (
            url_for("auth.devices_send_test_pattern", instance_id=device.id)
            if is_instance
            else None
        ),
        "test_pattern_preview_url": (
            url_for("auth.devices_test_pattern_preview", instance_id=device.id)
            if is_instance
            else None
        ),
        "test_patterns": (
            test_patterns.list_patterns(
                has_custom_image=_has_custom_image(device.id),
                gamut=str((device.panel or {}).get("gamut") or ""),
            )
            if is_instance
            else []
        ),
        "custom_image_uploaded": _has_custom_image(device.id) if is_instance else False,
        "custom_image_upload_endpoint": (
            url_for("auth.devices_custom_image_upload", instance_id=device.id)
            if is_instance
            else None
        ),
        "custom_image_delete_endpoint": (
            url_for("auth.devices_custom_image_delete", instance_id=device.id)
            if is_instance
            else None
        ),
        "test_pattern_colors": (_test_pattern_colors_for(device) if is_instance else []),
        # Palette profile picker (Calibration tab, Phase 1 of the
        # v0.67 palette-profile work). ``palette_profile_slug`` is
        # the currently-applied slug (empty when none);
        # ``palette_profile_choices`` is the ordered dropdown
        # scoped to this device's gamut so a Spectra 6 panel doesn't
        # see the Inky 7-colour presets and vice versa. Endpoints
        # are None on kinds (the picker is instance-only), and
        # v0.69.11 also null-gates the whole palette section when
        # the device's gamut has no matching profile family
        # (mono, bwry_4, rgb24, rgb16) so the picker doesn't
        # falsely offer Spectra 6 profiles to a mono panel.
        "palette_profile_slug": (_palette_profile_slug_for(device) if is_instance else ""),
        "palette_profile_choices": (_palette_profile_choices_for(device) if is_instance else []),
        "palette_apply_endpoint": (
            url_for("auth.devices_palette_apply", instance_id=device.id)
            if is_instance and _palette_family_for(device)
            else None
        ),
        "palette_save_endpoint": (
            url_for("auth.devices_palette_save", instance_id=device.id)
            if is_instance and _palette_family_for(device)
            else None
        ),
        "palette_reset_endpoint": (
            url_for("auth.devices_palette_reset", instance_id=device.id)
            if is_instance and _palette_family_for(device)
            else None
        ),
        "palette_import_endpoint": (
            url_for("auth.palette_profile_import")
            if is_instance and _palette_family_for(device)
            else None
        ),
        # Tone / dither editor (v0.67.1). ``palette_profile_tone``
        # carries the active profile's current values so the
        # sliders pre-populate; ``palette_update_tone_endpoint``
        # is the POST target for the editor.
        "palette_profile_tone": (_palette_profile_tone_for(device) if is_instance else {}),
        "palette_update_tone_endpoint": (
            url_for("auth.devices_palette_update_tone", instance_id=device.id)
            if is_instance and _palette_family_for(device)
            else None
        ),
        # Per-colour palette editor (v0.67.3). Endpoint takes 6-7
        # hex values keyed by colour name. ``palette_profile_colors``
        # carries the active profile's current values so the
        # ``<input type="color">`` fields pre-populate on render;
        # None when no profile is applied so the template hides
        # the editor block.
        "palette_update_palette_endpoint": (
            url_for("auth.devices_palette_update_palette", instance_id=device.id)
            if is_instance and _palette_family_for(device)
            else None
        ),
        "palette_profile_colors": (_palette_profile_colors_for(device) if is_instance else None),
        # Contrast + saturation live in the Calibration tab now.
        # Shape mirrors ``picture_quality`` so the same template
        # macros render them; storage is the same per-clone
        # ``renderers.<clone_id>.<field>`` path (the fields are
        # just hidden from the Rendering tab in v0.67+).
        "calibration_picture_quality": calibration_picture_quality,
        "em32dx_photo_tone": device.kind_of == "samsung_em32dx",
        # Per-device quiet-hours override. Read from the
        # manifest so the form can preselect the user's
        # current setting; ``quiet_hours_endpoint`` is None on
        # kinds (only instances can override).
        "picture_quality": picture_quality,
        "quiet_hours": (device.manifest.get("quiet_hours") or {} if is_instance else {}),
        "quiet_hours_endpoint": (
            url_for("auth.devices_update_quiet_hours", instance_id=device.id)
            if is_instance
            else None
        ),
        # The touch-off switch only means something on a kind whose
        # firmware takes touch config (touch_enabled in its schema).
        "quiet_hours_touch": "touch_enabled" in (device.config_schema or {}),
        # Per-device battery-display offset (mV + %). Manifest
        # block is ``battery_offset: {mv, pct}``; both default to
        # 0 and the block drops when both are 0. Like quiet
        # hours, this is an instances-only knob; kinds don't get
        # the form.
        "battery_offset": (device.manifest.get("battery_offset") or {} if is_instance else {}),
        "battery_offset_endpoint": (
            url_for("auth.devices_update_battery_offset", instance_id=device.id)
            if is_instance and (has_battery(device) or marked_no_battery(device))
            else None
        ),
        # "No battery (powered)" (#704): the Power section stays, with the
        # switch alone, so it can be turned off again.
        "no_battery": is_instance and marked_no_battery(device),
        # Per-device locale override (see app.locale_resolve).
        # Instances-only, same reasoning as quiet_hours /
        # battery_offset above: a kind's own manifest isn't
        # editable through this UI. Saved through the combined
        # form (no dedicated AJAX endpoint -- unlike quiet hours
        # / battery offset this isn't a dependent-field group,
        # just one select).
        "locale": (device.manifest.get("locale") or "" if is_instance else ""),
        "locale_editable": is_instance,
        # Same live language list the app-wide picker offers
        # (app.locale_choices): whatever the loaded widgets ship.
        "locale_choices": _locale_choices() if is_instance else [],
        # Per-device button map (physical button wakes). The
        # textarea shows the stored per-device override (empty
        # when nothing is set); the "effective map" fold-out
        # shows the resolved merge of default + global + per-
        # device so an admin can see what buttons actually
        # resolve to right now. Registered action names come
        # from the runtime registry so third-party plugins
        # that call ``button_actions.register`` at import time
        # show up in the help text automatically.
        # A device whose kind declares ``"buttons": false`` gets none of it.
        "button_map_capable": buttons,
        # A map that failed to save comes back as typed, so the error can
        # be fixed in place instead of retyped (#588).
        "button_map_json": (
            (take_button_map_draft(device.id) or _button_map_stored_json(store, device.id))
            if buttons
            else ""
        ),
        "button_map_effective": (_button_map_effective_json(store, device.id) if buttons else ""),
        "button_actions_available": (registered_actions() if buttons else ()),
        # ``page:<id>`` takes the page id, not its name (#379), so list
        # the ids next to the names they belong to.
        "button_page_ids": (_button_page_ids() if buttons else []),
        # Per-device rotation view: every Schedule whose target
        # page binds to this device, sorted by window start.
        # Pure read view, each row deep-links to the Schedules
        # editor where the user can actually change it.
        "timetable_entries": (
            device_timetable.timetable_for_device(
                device.id,
                devices=devices(),
                pages=current_app.config["PAGE_STORE"],
                schedules=current_app.config["SCHEDULE_STORE"],
                unbound_broadcast=bool(
                    settings_store().get_section("app").get("unbound_broadcast", False)
                ),
            )
            if is_instance
            else []
        ),
        # Synchronized wake (wake alignment). REST instances
        # only: the per-cycle next_poll_s that implements the
        # grid rides the /status response, which MQTT / relay /
        # push devices never poll. Values come from the same
        # settings.devices.<id> block the sleep interval lives
        # in; the Schedule tab renders the form and the
        # combined save handler owns validation.
        "wake_align_capable": bool(is_instance and device.transport == "rest"),
        "wake_align": (_wake_align_view(store, device.id) if is_instance else {}),
        # Update delivery (#271). REST instances only: the patch
        # divert this steers never fires for MQTT / relay / push
        # transports. Stored in settings.devices.<id> as
        # refresh_mode; absent reads as "auto".
        "refresh_mode_capable": bool(is_instance and device.transport == "rest"),
        "refresh_mode": (
            str(
                ((store.get_section("devices") or {}).get(device.id) or {}).get("refresh_mode")
                or ""
            )
            if is_instance
            else ""
        ),
        # Read-only diagnostic block: app version, resolved
        # kind + renderer clone ids, panel details, on-disk
        # instance file, raw JSON with secrets masked. Renders
        # under a collapsed <details> at the bottom of the
        # General tab so it stays out of the way until needed.
        "debug_info": _device_debug_info(device, is_instance),
        # Touch-capable panels (digitizer, e.g. reTerminal E1003)
        # get a "Touch monitor" link to the per-device visualiser
        # (issue #49).
        "touch": bool(is_instance and device.manifest.get("touch")),
    }
    # Keys the redesigned Devices tab (table row + quick panel) and the
    # per-device page read on top of the card-era dict above.
    kind = devices().get(str(device.kind_of))
    section["capabilities"] = {
        name: supports_capability(device, name)
        for name in ("calibration", "wake_schedule", "firmware_updates", "device_logs", "heartbeat")
    }
    section["capabilities"]["battery"] = has_battery(device)
    if not section["capabilities"]["calibration"]:
        section["palette"] = None
        section["colour_depth"] = None
        for key in (
            "calibrate_endpoint",
            "calibrate_apply_endpoint",
            "test_pattern_endpoint",
            "test_pattern_preview_url",
            "custom_image_upload_endpoint",
            "custom_image_delete_endpoint",
        ):
            section[key] = None
    if not section["capabilities"]["wake_schedule"]:
        section["status"]["smart_sync"] = None
        section["status"]["smart_sync_header"] = None
    if not section["capabilities"]["firmware_updates"]:
        section["status"]["firmware"] = None
        section["status"]["ota"] = None
        section["status"]["parsed"] = {
            k: v for k, v in section["status"]["parsed"].items() if k != "fw_version"
        }
    if not section["capabilities"]["heartbeat"]:
        section["status"]["relative"] = (
            "Not checked yet"
            if section["status"]["health"] == "unknown"
            else section["status"]["relative"]
        )
    if device.kind_of in ("meural", "samsung_frame"):
        from app.frame_log import exchanges
        from app.tz_resolve import app_timezone

        tz = app_timezone()
        arrows = {"out": "→", "in": "←"}
        section["frame_log"] = [
            f"{datetime.fromtimestamp(at, tz=tz):%b %d %H:%M:%S}  {arrows.get(way, '·')}  {text}"
            for at, way, text in exchanges(current_app, device.id)
        ]

    if device.kind_of == "meural":
        from app.meural_schedule import DAYS, governs, schedule_view

        sleep = schedule_view(current_app, device)
        sleep["refresh_url"] = url_for("auth.meural_sleep_refresh", instance_id=device.id)
        sleep["edit_url"] = url_for("auth.meural_sleep", instance_id=device.id)
        sleep["last_synced"] = _clock_hhmm(sleep.get("synced_at")) or "Not synced yet"
        sleep["day_choices"] = DAYS
        section["meural_sleep"] = sleep
        if governs(sleep):
            section["quiet_hours_endpoint"] = None
    section["kind_name"] = kind.name if kind is not None else str(device.kind_of)
    section["page_url"] = url_for("auth.device_page", instance_id=device.id)
    section["calibration_url"] = (
        url_for("auth.device_calibration", instance_id=device.id)
        if section["capabilities"]["calibration"]
        else None
    )
    section["preview_url"] = url_for("preview_png", device_id=device.id)
    section["mirror_url"] = url_for("mirror", device_id=device.id)
    section["touch_monitor_url"] = (
        url_for("touch_monitor.monitor", device_id=device.id) if section["touch"] else None
    )
    # Experimental: the editor of a touch device's own screen (native_routes).
    from app import native_routes

    section["native_editor_url"] = (
        url_for("native_admin.editor", device_id=device.id)
        if section["touch"] and native_routes.is_on()
        else None
    )
    section["control_panels_url"] = _control_panels_url(device)
    section["has_controls"] = bool(
        section["button_map_capable"]
        or section["touch_monitor_url"]
        or section["control_panels_url"]
    )
    section["push_now_endpoint"] = url_for("auth.devices_push_now", instance_id=device.id)
    section["overview"] = _device_overview(device, section)
    section["battery_card"] = (
        _battery_card_or_none(device.id) if is_instance and has_battery(device) else None
    )
    section["lineup_names"] = _lineup_names_for(device.id, section["timetable_entries"])
    section["now_line"] = _now_line_for(device.id)
    section["lineup_rows"] = _lineup_rows_for(device.id) if is_instance else []
    # A schedule is a timer deck, so one the Lineups list already has (a daily
    # push, say) would show twice; the schedules list keeps the rest.
    listed = {row["id"] for row in section["lineup_rows"]}
    section["schedule_rows"] = [
        e for e in section.get("timetable_entries") or [] if e.schedule_id not in listed
    ]
    return section


def _clock_hhmm(epoch: Any) -> str:
    """``3:48 PM`` / ``15:48`` (``Tue 7 AM`` another day) in the app's time
    zone and clock style, as the push notices and Lineups write it."""
    if not (isinstance(epoch, (int, float)) and epoch > 0):
        return ""
    from app.push_delivery import _clock_cycle, _time_label

    return _time_label(float(epoch), tz=next_update._tz(), now=time.time(), cycle=_clock_cycle())


def _page_name(page_id: str) -> str:
    if not page_id:
        return ""
    page_store = current_app.config.get("PAGE_STORE")
    page = page_store.get(page_id) if page_store is not None else None
    return str(getattr(page, "name", "") or page_id)


def _queued_note(pending: dict[str, Any]) -> dict[str, Any]:
    """The "Queued" line for a display with a newer image waiting: when
    it was queued and when the frame will take it, in the same words the
    Next update tile uses."""
    at = _clock_hhmm(pending.get("queued_at"))
    queued = f"New image queued at {at}" if at else "New image queued"
    when = str(pending.get("expected_when") or "")
    if pending.get("live"):
        text = f"{queued}. Delivering now."
    elif pending.get("mode") == next_update.MODE_CONNECTED:
        text = f"{queued}. The frame picks it up on its next poll."
    elif when and pending.get("mode") == next_update.MODE_SLEEPS:
        text = f"{queued}. The frame picks it up at its next check-in {when}."
    else:
        text = f"{queued}. The frame picks it up when it next checks in."
    return {"title": "Waiting for the frame", "text": text, "live": bool(pending.get("live"))}


def _lineups_view() -> Any:
    """The Lineups page's view-model, built once per request: the Devices
    list asks for it once per display. ``None`` when it can't be built."""
    from flask import g

    from app.deck_routes import build_lineups_view

    if "_lineups_view" not in g:
        try:
            g._lineups_view = build_lineups_view()
        except Exception:
            current_app.logger.debug("devices: no lineups view", exc_info=True)
            g._lineups_view = None
    return g._lineups_view


def _lineup_rows_for(device_id: str) -> list[dict[str, Any]]:
    """The lineups on this display, as the Lineups page lists them (live
    first, then by when they play next), for the device page's Lineups
    section. Each row links to the lineup on the Lineups page."""
    view = _lineups_view()
    display = next((d for d in view.displays if d.id == device_id), None) if view else None
    rows: list[dict[str, Any]] = []
    for lu in display.lineups if display is not None else []:
        window = lu.window
        rows.append(
            {
                "id": lu.id,
                "name": lu.name,
                "status": lu.status,
                "status_label": lu.status_label,
                "enabled": lu.enabled,
                "when": window.label if window is not None else "All day",
                "days": lu.days_text,
                "mode": lu.mode_label,
                "steps": lu.step_count,
                "next": lu.next_run.text if lu.next_run is not None and lu.status != "live" else "",
                "url": url_for("decks.index", hl=lu.id) + f"#display-{device_id}",
                "edit_url": lu.actions.edit_url,
            }
        )
    return rows


def _now_line_for(device_id: str) -> dict[str, Any] | None:
    """The one "what's on now" line the Devices quick panel shows instead
    of every lineup name: the lineup live on this display and until when
    (``Morning · until 9 AM · then Breakfast``), else the next one to run
    (``Nothing running · next Dinner today 5 PM``), else none at all. Read
    from the Lineups page's own view-model so the two pages agree; links to
    this display there. ``None`` when the view can't be built (the card
    falls back to the plain name list)."""
    from app.lineups_view import clock

    view = _lineups_view()
    if view is None:
        return None
    display = next((d for d in view.displays if d.id == device_id), None)
    lineups = list(display.lineups) if display is not None else []
    url = url_for("decks.index") + f"#display-{device_id}"
    if not lineups:
        return {"state": "none", "name": "", "meta": "None yet, add one", "url": url}
    live = next((lu for lu in lineups if lu.status == "live"), None)
    coming = sorted(
        (lu for lu in lineups if lu is not live and lu.enabled and lu.next_run is not None),
        key=lambda lu: lu.next_run.epoch if lu.next_run is not None else 0.0,
    )
    nxt = coming[0] if coming else None
    # The little "next" thumbnail in the rail: the live lineup's next step, else
    # the first step of the next lineup to run.
    next_step = next((s for s in live.steps if s.next), None) if live is not None else None
    next_when = ""
    if next_step is not None and display is not None and display.next_update is not None:
        next_when = display.next_update.at_label
    if next_step is None and nxt is not None and nxt.steps:
        next_step = nxt.steps[0]
        next_when = nxt.next_run.main if nxt.next_run is not None else ""
    # A step on the dashboard already showing has no picture of its own yet: its
    # thumbnail is what is on the frame now, not what comes next (an album draws
    # its next photo only when the step fires).
    showing = display.on_screen.dashboard_id if display and display.on_screen else None
    if next_step is not None and next_step.dashboard_id == showing:
        next_step = None
    upcoming: dict[str, Any] = (
        {
            "next_thumb": next_step.thumb_url,
            "next_name": next_step.name,
            "next_when": next_when,
            "next_url": url,
        }
        if next_step is not None and next_step.thumb_url
        else {}
    )
    if live is not None:
        parts: list[str] = []
        window = live.window
        always_on = bool(live.progress and live.progress.always_on)
        if window is not None and not window.is_point and window.end is not None and not always_on:
            parts.append(f"until {clock(window.end_min, end=True, cycle=view.time_cycle)}")
            # The next lineup takes over where this one ends.
            if nxt is not None and nxt.next_run is not None and nxt.next_run.hhmm == window.end:
                parts.append(f"then {nxt.name}")
        return {
            "state": "running",
            "name": live.name,
            "meta": " · ".join(parts),
            "url": url_for("decks.index", hl=live.id) + f"#display-{device_id}",
            **upcoming,
        }
    meta = f"next {nxt.name} {nxt.next_run.main}" if nxt and nxt.next_run else ""
    return {"state": "idle", "name": "Nothing running", "meta": meta, "url": url, **upcoming}


def _battery_card_or_none(device_id: str) -> dict[str, Any] | None:
    """The Batteries page's chart card for this device (default range), for the
    Power section; ``None`` without history or when it can't be built."""
    from app.device_battery_routes import device_card

    try:
        return device_card(device_id)
    except Exception:
        current_app.logger.debug("devices: no battery card for %s", device_id, exc_info=True)
        return None


def _device_overview(device: Device, section: dict[str, Any]) -> dict[str, Any]:
    """The four headline tiles (showing / battery / firmware / next wake)
    shared by the Devices table's quick panel and the device page's
    Overview section, plus the thumbnail(s) and, for a display that reports
    what it holds, with a newer image waiting, the queued note.

    A pull (REST) frame fetches its picture at its own check-in, and a
    Visionect sign takes it when it wakes, so what the server holds newest
    and what is on the glass differ after a push. The
    thumbnail then shows the glass (the last frame the device fetched) and a
    second, smaller one the queued image; ``showing`` describes the glass."""
    push_mgr = current_app.config.get("PUSH_MANAGER")
    latest: dict[str, Any] | None = None
    live_entry: dict[str, Any] | None = None
    if push_mgr is not None:
        live_entry = push_mgr.latest_render_for(device.id)
        held_fn = getattr(push_mgr, "held_render_for", None)
        latest = held_fn(device.id) if callable(held_fn) else None
        if not latest:
            latest = live_entry
    pending: dict[str, Any] = {"queued": False}
    if latest:
        try:
            pending = next_update.pending_delivery(device)
        except Exception:
            pending = {"queued": False}
    queued = bool(pending.get("queued"))
    # Digest-versioned URLs: the bytes behind /preview/<id>.png change with
    # every push, so the URL carries the digest and a cached copy of an older
    # frame can never be shown for a newer one.
    newest_ver = str((latest or {}).get("composition_digest") or (latest or {}).get("digest") or "")
    newest_url = url_for("preview_png", device_id=device.id, v=newest_ver) if newest_ver else None
    # The frame the device last fetched, as a composition still on disk.
    glass_url: str | None = None
    served_digest = str((live_entry or {}).get("last_served_digest") or "")
    if queued and served_digest and push_mgr is not None:
        comp = str((live_entry or {}).get("last_served_composition_digest") or "")
        if not comp:
            comp = push_mgr.composition_for_digest(device.id, served_digest) or ""
        if comp:
            glass_url = url_for("renders", filename=f"{comp}.png", w=480)
    # The card shows a thumbnail, not the composition itself: a 4K display's
    # PNG is ~10 MB. The full image stays one click away (preview_url).
    newest_comp = str((latest or {}).get("composition_digest") or "")
    newest_thumb = (
        url_for("renders", filename=f"{newest_comp}.png", w=800) if newest_comp else newest_url
    )
    thumb_url = glass_url or newest_thumb
    newest_is_artifact = bool(latest and not latest.get("composition_digest"))
    # What the frame does to take a picture: a pull display fetches it, a
    # Visionect sign is shown it (and ACKs).
    taken_verb = "fetched" if device.transport == "rest" else "shown"
    showing: dict[str, Any] = {"value": "Nothing yet", "sub": "no frame pushed", "muted": True}
    if latest and queued:
        served_at = (live_entry or {}).get("last_served_at")
        if served_digest:
            name = _page_name(str((live_entry or {}).get("last_served_page_id") or ""))
            sub = f"{taken_verb} {_clock_hhmm(served_at)}" if _clock_hhmm(served_at) else ""
            showing = {"value": name or "Last image", "sub": sub, "muted": False}
        else:
            showing = {"value": "Nothing yet", "sub": "frame has not fetched one", "muted": True}
    elif latest:
        name = _page_name(str(latest.get("page_id") or ""))
        served_at = latest.get("last_served_at")
        stamp = served_at if isinstance(served_at, (int, float)) else latest.get("timestamp")
        sub = ""
        if isinstance(stamp, (int, float)) and stamp > 0:
            verb = taken_verb if isinstance(served_at, (int, float)) else "rendered"
            sub = f"{verb} {_clock_hhmm(stamp)}"
        showing = {"value": name or "Latest render", "sub": sub, "muted": False}
    # What a refresh script compares to know the thumbnail is out of date.
    sync_sig = render_sync_sig(device.id)
    status = section["status"]
    power = status["tiles"]["power"]
    pct = status["parsed"].get("battery_pct")
    battery_low = isinstance(pct, (int, float)) and 0 < pct < 20
    fw = status["firmware"] or {}
    fw_current = fw.get("current")
    # Only a bare version number gets the "v" (1.32.2 -> v1.32.2). Clients
    # report free text here too -- "CP client: 0.1.0 / app API: 0.4.0" must
    # not come back as "vCP client: ..." (#325).
    fw_value = str(fw_current) if fw_current else "Unknown"
    if fw_value[:1].isdigit():
        fw_value = f"v{fw_value}"
    # A Visionect sign's firmware comes from Visionect's own repository, not
    # Tesserae's: its "update available" is the newest build for its hardware.
    vs_fw = ((section.get("visionect_setup") or {}).get("firmware")) or {}
    fw_update = bool(vs_fw.get("update_available"))
    if vs_fw.get("installed") and not fw_current:
        fw_value = f"v{vs_fw['installed']}"
        fw_current = vs_fw["installed"]
    if fw_update:
        fw_sub = f"v{vs_fw['latest']} available"
    elif fw.get("state") == "outdated" and fw.get("latest"):
        fw_sub = f"v{fw['latest']} available"
    elif fw.get("state") == "current":
        fw_sub = "up to date"
    else:
        fw_sub = ""
    ss = status["smart_sync"] or {}
    nu = ss.get("next_update")
    if nu:
        # One number that already weighs the server's next push against when
        # the frame can take it (connected now, or its next check-in).
        next_wake = {
            "value": nu["when_display"] or "None scheduled",
            "sub": nu["detail_display"],
            "muted": not nu["when"],
        }
    else:
        interval_s = ss.get("interval_s") or section["state"].get("sleep_interval_s")
        next_sub = ""
        if isinstance(interval_s, (int, float)) and interval_s > 0:
            next_sub = f"sleeps {_format_duration(float(interval_s))}"
        predicted = ss.get("predicted_rel")
        next_wake = {"value": predicted or "-", "sub": next_sub, "muted": not predicted}
    return {
        "has_render": bool(latest),
        "thumb_url": thumb_url,
        # The queued image next to the glass, only while the two differ and
        # the glass is known; otherwise the lone thumbnail IS the queued one.
        "queued_thumb_url": newest_url if (queued and glass_url) else None,
        "queued": _queued_note(pending) if queued else None,
        "queued_is_only_thumb": bool(queued and not glass_url),
        "taken_verb": taken_verb,
        "sync_sig": sync_sig,
        # /preview serves composition PNGs, except legacy entries without one:
        # those fall back to the renderer artifact and must not be quantised
        # again. The glass thumbnail is always a composition PNG.
        "preview_is_artifact": bool(not glass_url and newest_is_artifact),
        "queued_is_artifact": newest_is_artifact,
        "showing": showing,
        "battery": {
            "value": power.get("label") or "-",
            "sub": power.get("sub") or "",
            "low": battery_low,
            "muted": bool(power.get("muted", power.get("label") == "Mains")),
            # A display that reports its screen (a TV) has no battery to show.
            "title": power.get("title") or "Battery",
        },
        "firmware": {
            "value": fw_value,
            "sub": fw_sub,
            "muted": not fw_current,
            "has_update": fw_update,
        },
        "next_wake": next_wake,
    }


def _lineup_names_for(device_id: str, timetable_entries: list[Any]) -> list[str]:
    """Names of the lineups (decks) and schedules that target this
    display, in the order the Lineups page lists them."""
    names: list[str] = []
    deck_store = current_app.config.get("DECK_STORE")
    if deck_store is not None:
        try:
            decks = deck_store.all()
        except Exception:  # pragma: no cover - store unreadable
            decks = []
        for deck in decks:
            if device_id in (getattr(deck, "device_ids", None) or []):
                names.append(str(deck.name))
    for entry in timetable_entries:
        label = str(getattr(entry, "schedule_name", "") or "")
        if label and label not in names:
            names.append(label)
    return names


def _device_section_or_none(instance_id: str) -> dict[str, Any] | None:
    device = devices().get(instance_id)
    if device is None or device.kind_of is None:
        return None
    return _build_device_section(settings_store(), device)


@bp.get("/settings/devices/<instance_id>", endpoint="device_page")
def device_page(instance_id: str) -> str | Response:
    """One display's settings: every knob the old expandable card
    carried, laid out as anchored sections with a sub-nav."""
    section = _device_section_or_none(instance_id)
    if section is None:
        flash(f"Unknown device {instance_id!r}.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    # Built here rather than in the shared section builder: it lists the
    # device's stored uploads, which only this page shows.
    section["logs"] = (
        _logs_view(str(section["device_id"]), request.args.get("log") or "")
        if section["capabilities"]["device_logs"]
        else None
    )
    return render_template(
        "device_page.html",
        section=section,
        active_area="devices",
        # ?calibrating=<id> shows the "which number is top-left?" answer
        # form inside the Display section's orientation band.
        calibrating=request.args.get("calibrating") or "",
        # One-shot token reveal after regenerate / reveal / transport flip
        # lands here now rather than on the Devices tab.
        trmnl_token_reveal=session.pop("_trmnl_token_reveal", None),
    )


@bp.get("/settings/devices/<instance_id>/calibration", endpoint="device_calibration")
def device_calibration(instance_id: str) -> str | Response:
    """Colour calibration for one display: test patterns, palette
    recalibration, tone curves and the per-renderer tone fields."""
    section = _device_section_or_none(instance_id)
    if section is None:
        flash(f"Unknown device {instance_id!r}.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    if not section["capabilities"]["calibration"]:
        abort(404)
    from app.chroma import COMPILER_HELP, encoder_available, picpak

    chroma = None
    if picpak.supported(devices().get(instance_id), device_status().get(instance_id) or {}):
        chroma = picpak.options(settings_store(), instance_id)
        reported = picpak.display(device_status()[instance_id].get("parsed") or {})
        if reported is not None:
            saved = picpak.saved_display(settings_store(), instance_id) or reported
            chroma["speed"] = picpak.SPEEDS[saved[0]]
        chroma["available"] = encoder_available()
        chroma["compiler_help"] = COMPILER_HELP
        chroma["defaults"] = picpak.DEFAULTS
        chroma["swatches"] = {key: picpak.swatches(key) for key in picpak.WIRE_PANEL}
    return render_template(
        "device_calibration.html",
        chroma=chroma,
        section=section,
        active_area="devices",
        calibrating="",
        trmnl_token_reveal=None,
    )


def _format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    return f"{n / 1024:.1f} KB"


def _logs_view(device_id: str, selected: str) -> dict[str, Any] | None:
    """The device page's Logs section (device log upload): collection
    controls, the wakes left, the stored uploads, the OTA logs, the last
    detected failure, the last restart from the screen with the memory the
    board noted before it, and the upload picked with ``?log=<name>`` for the
    inline viewer. None when the device never advertised ``logs.schema`` and
    has sent no OTA log either; a client that only sends OTA logs gets the
    section without the collection controls."""
    from app import device_logs
    from app.state.device_logs import KIND_OTA

    store = current_app.config.get("DEVICE_LOGS")
    if store is None:
        return None
    capable = device_logs.logs_capable(
        device_id, device_status(), current_app.config.get("DEVICE_FACTS")
    )
    stored = store.list_uploads(device_id)
    if not capable and not any(u.kind == KIND_OTA for u in stored):
        return None
    now = time.time()
    rows = [
        {
            "name": u.name,
            "received_at": u.received_at,
            "relative": format_relative(max(0.0, now - u.received_at)),
            "size": _format_bytes(u.bytes),
            "lines": u.lines,
            "view_url": url_for("auth.device_page", instance_id=device_id, log=u.name) + "#logs",
            "download_url": url_for(
                "auth.devices_log_download", instance_id=device_id, name=u.name
            ),
            "kind": u.kind,
        }
        for u in stored
    ]
    uploads = [r for r in rows if r["kind"] != KIND_OTA]
    ota_uploads = [r for r in rows if r["kind"] == KIND_OTA]
    viewing = None
    picked = next((u for u in rows if u["name"] == selected), None) if selected else None
    if picked is not None:
        text = store.read_upload(device_id, selected)
        if text is not None:
            viewing = {
                "name": selected,
                "received_at": picked["received_at"],
                "text": text,
                "kind": picked["kind"],
            }

    def _when(report: dict[str, Any]) -> dict[str, Any]:
        received = report.get("received_at")
        if not isinstance(received, (int, float)):
            return {"received_at": None, "relative": ""}
        return {
            "received_at": received,
            "relative": format_relative(max(0.0, now - float(received))),
        }

    live = device_status().get(device_id) or {}
    failure = None
    cached = live.get("diag")
    diag = cached if isinstance(cached, dict) else store.last_diag(device_id)
    if isinstance(diag, dict):
        failure = {"text": device_logs.describe_diag(diag), **_when(diag)}
    # The last restart from the screen, with the memory the board noted just
    # before it. An ordinary event, shown plainly rather than as a warning.
    restart = None
    cached = live.get("restart")
    note = cached if isinstance(cached, dict) else store.last_restart(device_id)
    if isinstance(note, dict):
        asked = note.get("asked")
        if asked == "sheet":
            title = "Last restart from the screen"
        elif isinstance(asked, str) and asked:
            title = f"Last restart, asked by {asked}"
        else:
            title = "Last restart"
        restart = {"title": title, "memory": device_logs.restart_memory(note), **_when(note)}
    return {
        "capable": capable,
        "remaining": store.remaining(device_id),
        "uploads": uploads,
        "ota_uploads": ota_uploads,
        "viewing": viewing,
        "failure": failure,
        "restart": restart,
        "collect_endpoint": url_for("auth.devices_logs_collect", instance_id=device_id),
        "auto_on_error": bool(
            (settings_store().get_section("app") or {}).get("device_logs_auto_on_error", True)
        ),
    }


# Config fields that only make sense on a panel the firmware says can hold
# a connection open. Offering "Stay awake" on a battery display is an
# invitation to flatten it overnight, and nothing about the model name
# answers the question: a reTerminal on USB and the same board on its
# battery are the same kind. So the switch follows the advertised
# ``can_stay_awake`` capability, which the firmware decides.
_ALWAYS_ON_FIELDS = frozenset({"always_on", "awake_poll_s"})


def _can_stay_awake(device_id: str) -> bool:
    """Whether this device has told us it can stay powered and awake.

    Live status cache first, then the persisted facts, so a server
    restart doesn't hide the switch from an already-configured panel
    until its next heartbeat.
    """
    status = (current_app.config.get("DEVICE_STATUS") or {}).get(device_id)
    if isinstance(status, dict) and status.get("can_stay_awake") is not None:
        return bool(status.get("can_stay_awake"))
    facts = current_app.config.get("DEVICE_FACTS")
    entry = facts.get(device_id) if facts is not None else None
    return bool(entry.get("can_stay_awake")) if isinstance(entry, dict) else False


def _visible_config_fields(device: Any) -> list[dict[str, Any]]:
    """The device kind's config fields, minus any this particular panel
    can't act on.

    Hiding is presentation only: the save handlers still walk the full
    schema, so a device that stops advertising the capability has
    ``always_on`` written back to its default on the next save rather
    than holding a setting its firmware no longer honours.
    """
    fields = note_refresh_floor(config_fields_from_schema(device.config_schema), device)
    if any(f.get("retired") is True for f in fields):
        stored = (settings_store().get_section("devices") or {}).get(device.id)
        stored = stored if isinstance(stored, dict) else {}
        fields = [f for f in fields if not _retired_and_unset(f, stored)]
    if _can_stay_awake(device.id):
        return fields
    return [f for f in fields if f.get("name") not in _ALWAYS_ON_FIELDS]


def _retired_and_unset(field: dict[str, Any], stored: dict[str, Any]) -> bool:
    """A ``"retired": true`` field the device no longer holds a value for.

    Such a field belongs to behaviour that has since been replaced. It shows
    only while a device still carries a non-default value, so that value can
    be seen and cleared; a new device never sees it."""
    if field.get("retired") is not True:
        return False
    default = field.get("default")
    value = stored.get(str(field.get("name") or ""), default)
    return str("" if value is None else value) == str("" if default is None else default)


# Operator-facing names for the panel gamuts a kind may offer under
# ``palettes``. Keyed by canonical gamut (see ``canonicalise_gamut``).
_PALETTE_LABELS: dict[str, str] = {
    "mono": "Black and white",
    "bwr_3": "Black, white and red",
    "bwy_3": "Black, white and yellow",
    "bwry_4": "Black, white, red and yellow",
    "waveshare_e6": "Six colours (Spectra 6)",
    "inky_7colour": "Seven colours (adds orange)",
    "gray_4": "4 greys",
    "gray_8": "8 greys",
    "gray_16": "16 greys",
    "rgb16": "Full colour",
    "rgb24": "Full colour",
    "kaleido3": "Kaleido 3 colour",
}


def palette_label(gamut: str) -> str:
    """Operator-facing name for a panel gamut."""
    return _PALETTE_LABELS.get(gamut, gamut)


def _opendisplay_add_view() -> dict[str, Any]:
    """What the add form's OpenDisplay branch offers: the palettes and the
    named models the Home Assistant kind lists."""
    from app.quantizer import canonicalise_gamut

    kind = devices().get("opendisplay_ha")
    manifest = kind.manifest if kind is not None else {}
    palettes: list[dict[str, str]] = []
    for item in manifest.get("palettes") or []:
        gamut = canonicalise_gamut(str(item))
        if all(p["value"] != gamut for p in palettes):
            palettes.append({"value": gamut, "label": palette_label(gamut)})
    default = canonicalise_gamut(str((manifest.get("panel") or {}).get("gamut") or ""))
    models = [
        {
            "label": str(m["label"]),
            "w": int(m["w"]),
            "h": int(m["h"]),
            "gamut": canonicalise_gamut(str(m.get("gamut") or default)),
        }
        for m in manifest.get("models") or []
        if isinstance(m, dict) and m.get("label") and m.get("w") and m.get("h")
    ]
    return {"palettes": palettes, "default_palette": default, "models": models}


def _opendisplay_delivery(device: Device) -> dict[str, Any] | None:
    """The tag's last delivery, worded for its page. None for other kinds
    and before anything has been tried."""
    if (device.kind_of or device.id) != "opendisplay_ha":
        return None
    publisher = current_app.config.get("OPENDISPLAY_HA_PUBLISHER")
    status = publisher.delivery_status(device.id) if publisher is not None else None
    view: dict[str, Any] = {
        "resend_endpoint": url_for("auth.devices_opendisplay_resend", instance_id=device.id),
        "state": "",
    }
    if not status:
        return view
    view["state"] = str(status.get("state") or "")
    at = status.get("at")
    if isinstance(at, int | float):
        when = datetime.fromtimestamp(at)
        view["at"] = f"{when.day} {when:%b %H:%M}"
    if view["state"] == "failed":
        view["error"] = str(status.get("error") or "The picture did not reach the tag.")
        view["attempts"] = int(status.get("attempts") or 1)
        retry_at = status.get("retry_at")
        if isinstance(retry_at, int | float):
            view["retry_in_min"] = max(1, math.ceil((retry_at - time.time()) / 60))
    return view


# The .bin Pi path packs server-side to one of two fixed palettes.
_PI_BIN_PALETTE_VIEW: dict[str, Any] = {
    "label": "Colour gamut",
    "help": (
        "Match the physical panel. The .bin frame is packed to this palette on the "
        "server; pick 7-colour for the older ACeP Inky Impression so orange renders."
    ),
    "choices": [
        {"value": "waveshare_e6", "label": "Waveshare E6 / Spectra 6 (6-colour)"},
        {"value": "inky_7colour", "label": "Inky Impression 7-colour (adds orange)"},
    ],
}


def _palette_view(device: Device) -> dict[str, Any] | None:
    """The Panel section's palette choice for a device, or None when its
    palette is not the operator's to pick.

    Two cases offer one. A kind that lists ``palettes`` is hardware sold in
    several colour sets that cannot say which it has (an OpenDisplay tag).
    The .bin Pi path packs server-side to a fixed palette. Everything else
    either reports its gamut or has only one."""
    from app.quantizer import canonicalise_gamut

    kind = devices().get(str(device.kind_of)) if device.kind_of else None
    raw = (kind.manifest if kind is not None else device.manifest).get("palettes")
    offered: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            gamut = canonicalise_gamut(str(item))
            if gamut not in offered:
                offered.append(gamut)
    if len(offered) >= 2:
        current = canonicalise_gamut(str((device.panel or {}).get("gamut") or offered[0]))
        if current not in offered:
            offered.append(current)
        return {
            "value": current,
            "label": "Colour palette",
            "help": (
                "The colours this panel can show. The display does not report it, so "
                "pick the one that matches the hardware; previews are drawn in these "
                "colours."
            ),
            "choices": [{"value": g, "label": _PALETTE_LABELS.get(g, g)} for g in offered],
        }
    if any(rid.split("__", 1)[0] == "pi_bin" for rid in device.renderer_ids):
        stored = str((device.panel or {}).get("gamut") or "waveshare_e6")
        return {**_PI_BIN_PALETTE_VIEW, "value": canonicalise_gamut(stored)}
    return None


def _wake_align_view(store: Any, device_id: str) -> dict[str, str]:
    """Stored wake-alignment values shaped for the Schedule-tab form.

    ``mode`` is ``''`` (off), ``'interval'`` or ``'times'``; junk in a
    hand-edited settings file reads as off rather than erroring the
    page. ``times_csv`` flattens the stored list back to the comma form
    the single text input ships."""
    from app import wake_alignment

    stored = (store.get_section("devices") or {}).get(device_id)
    if not isinstance(stored, dict):
        stored = {}
    mode = str(stored.get("wake_align_mode") or "").strip().lower()
    if mode not in (wake_alignment.MODE_INTERVAL, wake_alignment.MODE_TIMES):
        mode = ""
    anchor = stored.get("wake_align_anchor")
    hm = wake_alignment.parse_hhmm(anchor)
    times = wake_alignment.parse_times_list(stored.get("wake_align_times"))
    return {
        "mode": mode,
        "anchor": f"{hm[0]:02d}:{hm[1]:02d}" if hm is not None else "00:00",
        "times_csv": ", ".join(times),
    }


def _button_map_stored_json(store: Any, device_id: str) -> str:
    """Serialise the per-device ``button_map`` (as stored in
    ``settings.devices.<id>.button_map``) for the textarea. Empty
    string when nothing is stored so the textarea shows its
    placeholder default map."""
    try:
        section = store.get_section("devices") or {}
        raw = section.get(device_id, {}).get("button_map")
    except Exception:
        raw = None
    if not isinstance(raw, dict) or not raw:
        return ""
    return json.dumps(raw, indent=2, sort_keys=True)


def _button_page_ids() -> list[tuple[str, str]]:
    """(name, id) for every dashboard, name-sorted, for the button map help."""
    page_store = current_app.config.get("PAGE_STORE")
    if page_store is None:
        return []
    try:
        pages = page_store.list()
    except Exception:
        return []
    return sorted(((p.name or p.id, p.id) for p in pages), key=lambda t: t[0].lower())


def _button_map_effective_json(store: Any, device_id: str) -> str:
    """Serialise the resolved effective button map: hardcoded default,
    merged with the global ``settings.app.button_map``, merged with the
    per-device override. The fold-out under the textarea shows this so
    an admin can see what each button actually resolves to right now
    without opening a shell."""
    try:
        devices_section = store.get_section("devices") or {}
        per_device = devices_section.get(device_id, {}).get("button_map")
    except Exception:
        per_device = None
    try:
        global_map = store.get_section("app").get("button_map")
    except Exception:
        global_map = None
    result: dict[str, str] = dict(DEFAULT_BUTTON_MAP)
    if isinstance(global_map, dict):
        for k, v in global_map.items():
            if isinstance(k, str) and isinstance(v, str) and v:
                result[k] = v
    if isinstance(per_device, dict):
        for k, v in per_device.items():
            if isinstance(k, str) and isinstance(v, str) and v:
                result[k] = v
    return json.dumps(result, indent=2, sort_keys=True)


def _device_debug_info(device: Device, is_instance: bool) -> dict[str, Any] | None:
    """Compose the read-only diagnostic block shown under the device
    card's Debug section. Instances only; kinds don't get one because
    the raw kind manifest is already visible on the compatibility
    matrix page.

    Surfaces the exact runtime state so "wrong renderer" / "wrong
    panel" / "wrong kind" bugs are one glance away: the resolved
    kind id, the renderer clone ids the push pipeline will use, the
    panel block (dims + gamut + orientation), transport + topics,
    the on-disk instance file path, and the raw JSON with secret-
    suffixed keys masked. The app version is stamped too so a user
    reporting "colour renderer not working" can eyeball whether the
    server is actually on the version that ships the fix."""
    if not is_instance:
        return None

    import json as _json

    from flask import current_app as _app

    app_version = str(_app.config.get("APP_VERSION") or "unknown")
    instance_path = str(device.path)
    raw_manifest: dict[str, Any] = {}
    try:
        raw_manifest = _json.loads(device.path.read_text(encoding="utf-8"))
    except (OSError, _json.JSONDecodeError):
        raw_manifest = {}
    if not isinstance(raw_manifest, dict):
        raw_manifest = {}
    masked_manifest = _mask_secrets(raw_manifest)
    try:
        raw_pretty = _json.dumps(masked_manifest, indent=2, sort_keys=False)
    except (TypeError, ValueError):
        raw_pretty = "<unserialisable>"

    return {
        "app_version": app_version,
        "kind_of": device.kind_of,
        "device_id": device.id,
        "renderer_ids": list(device.renderer_ids),
        "transport": device.transport,
        "status_topic": device.status_topic,
        "config_topic": device.config_topic,
        "panel": device.panel,
        "instance_file": instance_path,
        "raw_manifest_json": raw_pretty,
    }


def _mask_secrets(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of ``manifest`` with obviously-sensitive
    values redacted. Applies to the tesserae convention of a
    ``_secret``-suffixed key (secretbox-encrypted at rest, still
    shouldn't ship in a debug pane screenshot) and to the well-known
    ``access_token`` field on TRMNL / REST devices. Nested dicts
    (e.g. ``protocol_config``) are recursed once so a nested
    ``access_token`` under ``protocol_config`` is still masked."""
    out: dict[str, Any] = {}
    for k, v in manifest.items():
        if isinstance(k, str) and (k.endswith("_secret") or k == "access_token"):
            out[k] = "***"
            continue
        if isinstance(v, dict):
            out[k] = _mask_secrets(v)
            continue
        out[k] = v
    return out


def _device_meta_block(device: Device, is_instance: bool) -> dict[str, Any]:
    """Compose the meta key/value block shown at the top of each
    device card. Branches on transport:

    * REST devices (``Device.transport == "rest"``, set by the pairing
      flow): surface the per-device access token + the server URL the
      firmware should point at. Skip MQTT topics; they're not used.
    * MQTT instances declaring an access_token (TRMNL clients):
      backward-compat shape, HTTP polling + token + server URL.
    * Other MQTT devices: status / config topic pair.
    """
    meta: dict[str, Any] = {"Renderers": ", ".join(device.renderer_ids)}
    access_token = device.manifest.get("access_token")
    if device.transport == "rest":
        # v0.52 REST device. Mask the token (first 4 + "...") so a
        # screenshot of the Devices page doesn't leak it; the user can
        # still copy the full thing via the soon-to-land "show token"
        # action on the device card.
        masked = f"{access_token[:4]}…" if isinstance(access_token, str) and access_token else "-"
        meta["Transport"] = "REST"
        meta["Access token"] = masked
        meta["Server URL"] = f"http://{request.host}"
    elif isinstance(access_token, str) and access_token:
        # Pre-v0.52 HTTP-polled device (TRMNL). Same shape as before,
        # except the transport label is more specific.
        meta["Transport"] = "HTTP polling"
        meta["Access token"] = access_token
        meta["Server URL"] = f"http://{request.host}"
    else:
        # MQTT device, keep the topic-pair display.
        meta["Transport"] = "MQTT"
        meta["Status topic"] = device.status_topic or "-"
        meta["Config topic"] = device.config_topic or "-"
    if is_instance:
        meta["Instance of"] = str(device.kind_of)
    return meta


# Short transport label used by the device card's header badge.
_TRANSPORT_BADGE = {"rest": "REST", "mqtt": "MQTT", "push": "HA"}


def _meural_pending_view() -> dict[str, Any]:
    from app.meural_pending import pending_state

    return {
        **pending_state(),
        "login_url": url_for("auth.meural_login"),
        "state_url": url_for("auth.meural_account"),
        "frame_url": url_for("auth.meural_pending_frame"),
        "logout_url": url_for("auth.meural_pending_logout"),
    }


def _meural_account_view(device: Device) -> dict[str, Any] | None:
    if device.kind_of != "meural":
        return None
    cfg = (settings_store().get_section("devices") or {}).get(device.id) or {}
    return {
        "signed_in": bool(cfg.get("meural_refresh_token_secret"))
        and not cfg.get("meural_auth_failed"),
        "expired": bool(cfg.get("meural_auth_failed")),
        "has_session": bool(cfg.get("meural_refresh_token_secret")),
        "email": cfg.get("meural_email", ""),
        "frames": cfg.get("meural_devices", []),
        "selected": str(cfg.get("cloud_device_id") or ""),
        "login_url": url_for("auth.meural_login", instance_id=device.id),
        "logout_url": url_for("auth.meural_logout", instance_id=device.id),
        "frame_url": url_for("auth.meural_select_frame", instance_id=device.id),
        "state_url": url_for("auth.meural_account", instance_id=device.id),
        "manage_url": url_for("auth.meural_manage", instance_id=device.id),
        "paused": bool(cfg.get("meural_management_paused")),
        "notice": meural_pending.PLAYBACK_NOTICE if cfg.get("meural_playback_unrestored") else "",
    }


def _transport_switchable(device: Device) -> bool:
    """Whether the instance's kind has a client that could follow a
    switch to MQTT (see ``device_service.transport_switchable``)."""
    kind = devices().get(str(device.kind_of)) if device.kind_of else None
    return kind is not None and device_service.transport_switchable(kind)


def _transport_badge(device: Device) -> str:
    """One-word transport label for the device card header badge.
    Returns "HTTP" for legacy TRMNL devices (access-token + MQTT)
    so the header still reads cleanly when the card is collapsed, and
    "HA" for push devices (OpenDisplay-via-HA) delivered through a Home
    Assistant service call rather than a broker. Visionect signs are push
    devices too, over their own TCP protocol rather than through HA, so
    they read "TCP" (the kind column names them). Samsung Frame TVs and
    Fraimic canvases are reached directly on the local network, "LAN"."""
    if device.transport == "rest":
        return "REST"
    if device.transport == "push":
        if device.kind_of == "meural":
            cfg = (settings_store().get_section("devices") or {}).get(device.id) or {}
            return "LAN" if meural.delivery_method(cfg) == "local" else "Cloud"
        if samsung_frame.is_samsung_frame_device(device) or fraimic.is_fraimic_device(device):
            return "LAN"
        return "TCP" if visionect_routes.is_visionect_device(device) else "HA"
    if device.transport == "relay":
        # Before the access-token branch: relay devices carry a device token
        # too, but it authenticates against the relay, not this server.
        return "Relay"
    if isinstance(device.manifest.get("access_token"), str) and device.manifest.get("access_token"):
        return "HTTP"
    return _TRANSPORT_BADGE.get(device.transport or "mqtt", "MQTT")


_OPENDISPLAY_BRIDGE = {
    "label": "tesserae-opendisplay bridge",
    "url": "https://github.com/dmellok/tesserae-opendisplay",
}
_OPENDISPLAY_INTEGRATION = {
    "label": "OpenDisplay integration for Home Assistant",
    "url": "https://opendisplay.org/",
}


def _panel_with_tag_surface(device: Device) -> dict[str, Any] | None:
    """The device's panel block, with an OpenDisplay tag's surface (as Home
    Assistant reports it) standing in for the native size it does not
    declare. Only the rotation labels read it: a tag that is taller than
    wide then shows 0 degrees when it is hung the way it was built."""
    panel = device.panel
    if panel is None or (device.kind_of or device.id) != "opendisplay_ha":
        return panel
    if "native_w" in panel and "native_h" in panel:
        return panel
    stored = (settings_store().get_section("devices") or {}).get(device.id)
    if not isinstance(stored, dict) or not stored.get("tag_w") or not stored.get("tag_h"):
        return panel
    return {**panel, "native_w": stored["tag_w"], "native_h": stored["tag_h"]}


def _rotation_options(panel: dict[str, Any] | None) -> list[dict[str, str]]:
    """Rotation choices for a device card: orientation value + degrees label.

    The degrees are the turn from the panel's own framebuffer, not from
    landscape. Those agree for the landscape-native panels that make up
    most of the hardware list, so this changes nothing for them.

    They part company on a portrait-native panel. A client reporting
    720x1280 with ``rotation: 0`` is saying "compose at my buffer, no
    turn", which is stored as the portrait orientation; labelling that
    90 degrees told the operator their client had asked for something it
    hadn't, and correcting it to 0 then transposed the dimensions. The
    label now matches what the client declared (issue #200)."""
    portrait_native = False
    if panel:
        try:
            portrait_native = int(panel["native_h"]) > int(panel["native_w"])
        except (KeyError, TypeError, ValueError):
            portrait_native = False
    # Index i is the orientation reached by turning i quarter-turns from
    # the framebuffer: 90 and 270 transpose it, 180 and 270 flip it.
    order = (
        ("portrait", "landscape", "portrait_flipped", "landscape_flipped")
        if portrait_native
        else ("landscape", "portrait", "landscape_flipped", "portrait_flipped")
    )
    return [
        {"value": value, "label": f"{degrees}°"}
        for value, degrees in zip(order, (0, 90, 180, 270), strict=True)
    ]


def _ha_core_configured() -> bool:
    """True when the Home Assistant Core plugin has a URL and a token, so
    this Tesserae can call HA's API wherever it runs."""
    registry = current_app.config.get("PLUGIN_REGISTRY")
    plugin = registry.get("ha_core") if registry is not None else None
    mod = getattr(plugin, "server_module", None) if plugin is not None else None
    if mod is None or not hasattr(mod, "is_configured"):
        return False
    try:
        return bool(mod.is_configured())
    except Exception:
        return False


def _opendisplay_setup(device: Device) -> dict[str, Any] | None:
    """Setup guidance for OpenDisplay device cards. Detects how this
    Tesserae can reach Home Assistant and points the user at the right
    delivery path: HA's OpenDisplay integration (the HA kind) or the
    standalone bridge (the REST kind). Returns None for every other kind
    so the card only grows the section for OpenDisplay devices."""
    kind = device.kind_of or device.id
    if kind not in ("opendisplay", "opendisplay_ha"):
        return None
    in_ha = is_ha_addon()
    if kind == "opendisplay_ha":
        if in_ha:
            return {
                "title": "OpenDisplay via Home Assistant",
                "in_ha": True,
                "ok": True,
                "body": (
                    "Running as the Home Assistant add-on. Install the OpenDisplay "
                    "integration in HA and pair your tag, then set its HA device id "
                    "above. On each render Tesserae writes the frame to /media and "
                    "calls opendisplay.upload_image; HA pushes it to the tag over "
                    "Bluetooth LE."
                ),
                "link": _OPENDISPLAY_INTEGRATION,
            }
        if _ha_core_configured():
            return {
                "title": "OpenDisplay via Home Assistant",
                "in_ha": False,
                "ok": True,
                "body": (
                    "Connected to Home Assistant through the Home Assistant Core "
                    "plugin. Install the OpenDisplay integration in HA and pair your "
                    "tag, then set its HA device id above. On each render Tesserae "
                    "uploads the frame to HA's media folder and calls "
                    "opendisplay.upload_image; HA pushes it to the tag over Bluetooth "
                    "LE. The plugin's token must belong to an HA administrator."
                ),
                "link": _OPENDISPLAY_INTEGRATION,
            }
        return {
            "title": "OpenDisplay via Home Assistant",
            "in_ha": False,
            "ok": False,
            "body": (
                "This kind delivers frames through Home Assistant's "
                "opendisplay.upload_image action, but this Tesserae has no Home "
                "Assistant connection. Set the URL and an administrator's "
                "long-lived token in Settings, Plugins, Home Assistant Core, or use "
                "the OpenDisplay tag (bridge) kind with the standalone bridge "
                "instead."
            ),
            "link": _OPENDISPLAY_BRIDGE,
        }
    return {
        "title": "OpenDisplay bridge",
        "in_ha": in_ha,
        "ok": True,
        "body": (
            "Driven by the standalone bridge over Bluetooth LE. Install it on a "
            "machine near your tags (pip install tesserae-opendisplay), then pair "
            "it with a code from Settings then Devices. One bridge drives many tags."
        ),
        "link": _OPENDISPLAY_BRIDGE,
    }


def _device_connection_details(device: Device, is_instance: bool) -> list[dict[str, Any]]:
    """Structured rows for the Connection details disclosure on the
    device card. Each row is {label, value, monospace, action}; the
    template renders ``action == 'reveal'`` rows with a Reveal button
    next to the masked value (issue #20). Branches by transport so
    REST devices don't show dormant MQTT topic rows (issue #21)."""
    rows: list[dict[str, Any]] = [
        {"label": "Device id", "value": device.id, "monospace": True},
        {"label": "Renderer", "value": ", ".join(device.renderer_ids), "monospace": True},
    ]
    if is_instance:
        rows.append({"label": "Instance of", "value": str(device.kind_of), "monospace": True})
    # MAC is what /discover matches on to hand a firmware its token back,
    # so surfacing it (and its absence) makes a stuck pairing or a pair of
    # devices sharing a MAC diagnosable from the card (issue #226).
    stored_mac = device.manifest.get("mac")
    if isinstance(stored_mac, str) and stored_mac.strip():
        rows.append({"label": "MAC", "value": stored_mac.strip(), "monospace": True})
    elif device.transport == "rest":
        rows.append(
            {
                "label": "MAC",
                "value": "not recorded (this device can't auto-claim via /discover)",
                "monospace": False,
            }
        )
    access_token = device.manifest.get("access_token")
    if device.transport == "relay":
        # Remote panel: it never reaches this server directly, so a local
        # Server URL / broker topic row would be misleading. The token
        # authenticates the panel against the relay mailbox.
        rows.append(
            {"label": "Delivery", "value": "Cloud relay (sealed frames)", "monospace": False}
        )
        from app.relay_config import base_url as _relay_base_url
        from app.relay_config import relay_config

        relay_url = _relay_base_url(relay_config(settings_store()))
        if relay_url:
            rows.append({"label": "Relay", "value": relay_url, "monospace": True})
        if isinstance(access_token, str) and access_token:
            rows.append(
                {
                    "label": "Device token (relay)",
                    "value": f"{access_token[:4]}··············",
                    "monospace": True,
                    "action": "reveal",
                }
            )
        paired = bool(device.manifest.get("relay_frame_key"))
        rows.append({"label": "Pairing", "value": "Paired" if paired else "Waiting for panel"})
    elif device.transport == "rest":
        rows.append({"label": "Server URL", "value": f"http://{request.host}", "monospace": True})
        if isinstance(access_token, str) and access_token:
            rows.append(
                {
                    "label": "Access token",
                    "value": f"{access_token[:4]}··············",
                    "monospace": True,
                    "action": "reveal",
                }
            )
    elif isinstance(access_token, str) and access_token:
        rows.append({"label": "Server URL", "value": f"http://{request.host}", "monospace": True})
        rows.append({"label": "Access token", "value": access_token, "monospace": True})
    else:
        if device.status_topic:
            rows.append({"label": "Status topic", "value": device.status_topic, "monospace": True})
        if device.config_topic:
            rows.append({"label": "Config topic", "value": device.config_topic, "monospace": True})
    return rows


def _humanize_signal(rssi: object) -> dict[str, Any] | None:
    """Map raw RSSI (negative dBm) to a {bars, label, sub} tile. Returns
    None when no value is reported so the template can fall back to a
    'no heartbeat' tile instead of a misleading 0-bar reading."""
    if not isinstance(rssi, (int, float, str)):
        return None
    try:
        value = int(rssi)
    except (TypeError, ValueError):
        return None
    if value >= -55:
        bars, label = 4, "Excellent"
    elif value >= -65:
        bars, label = 3, "Good"
    elif value >= -75:
        bars, label = 2, "Fair"
    else:
        bars, label = 1, "Poor"
    return {"bars": bars, "label": label, "sub": f"{value} dBm"}


_SCREEN_LABELS = {"art": "Art Mode", "on": "On", "starting": "Starting", "off": "Off"}


def _humanize_power(parsed: dict[str, Any]) -> dict[str, Any]:
    """Map battery_mv / battery_pct to a {label, sub} tile. Treats both
    fields being absent or zero as a mains device so a Pi or ESP32 dev
    board doesn't read as a dead battery (regression #/the-pico).

    ``power_plugged`` (a UPS such as a PiSugar on a Pi reports it) words
    the sub-line: a battery sitting at 100 % plugged in and one running
    down read the same without it."""
    screen = parsed.get("screen")
    if isinstance(screen, str) and screen in _SCREEN_LABELS:
        # A mains display that reports what its screen is doing (a TV).
        why = parsed.get("screen_why")
        return {
            "label": _SCREEN_LABELS[screen],
            "sub": str(why) if why else "Mains",
            "title": "Screen",
            "muted": screen == "off",
        }
    pct = parsed.get("battery_pct")
    mv = parsed.get("battery_mv")
    plugged = parsed.get("power_plugged")
    plugged_word = "plugged in" if plugged is True else "on battery" if plugged is False else None
    if pct is None and mv is None:
        return {"label": "Mains", "sub": "No battery"}
    if isinstance(pct, (int, float)) and pct <= 0 and isinstance(mv, (int, float)) and mv <= 0:
        return {"label": "Mains", "sub": "No battery"}
    if isinstance(pct, (int, float)):
        parts = [f"{int(mv)} mV"] if isinstance(mv, (int, float)) else []
        if plugged_word:
            parts.append(plugged_word)
        return {"label": f"{int(pct)}%", "sub": " · ".join(parts) or None}
    if isinstance(mv, (int, float)):
        return {"label": f"{int(mv)} mV", "sub": plugged_word}
    return {"label": "Unknown", "sub": None}


def _humanize_firmware(parsed: dict[str, Any]) -> dict[str, Any] | None:
    """Map parsed fw_version + ip into a {value, sub} tile. Returns None
    when neither field was reported so the template can collapse the
    tile rather than render an empty box."""
    fw = parsed.get("fw_version") or parsed.get("firmware") or parsed.get("version")
    ip = parsed.get("ip") or parsed.get("ip_addr") or parsed.get("address")
    if fw is None and ip is None:
        return None
    return {"value": str(fw) if fw is not None else "Unknown", "sub": str(ip) if ip else None}


def _humanize_environment(parsed: dict[str, Any]) -> dict[str, str | None] | None:
    """Format optional environmental telemetry for one compact status tile."""

    def finite_float(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    temperature = finite_float(parsed.get("temperature_c"))
    humidity = finite_float(parsed.get("humidity_pct"))
    if temperature is None and humidity is None:
        return None
    if temperature is not None:
        return {
            "value": f"{temperature:.1f} °C",
            "sub": f"{humidity:.0f}% RH" if humidity is not None else None,
        }
    return {"value": f"{humidity:.0f}% RH", "sub": None}


def _status_tiles(parsed: dict[str, Any]) -> dict[str, Any]:
    """Humanized summary used on the Status tab of the device card."""
    return {
        "signal": _humanize_signal(parsed.get("rssi")),
        "power": _humanize_power(parsed),
        "firmware": _humanize_firmware(parsed),
        "environment": _humanize_environment(parsed),
    }


def _add_next_update(device: Device, ss: dict[str, Any]) -> None:
    """Attach the one "next update" estimate (push time and check-in
    together, see :mod:`app.next_update`) to the smart-sync block, and say
    "connected" instead of counting down a wake for a frame that holds a live
    connection. Best effort: the block renders without it."""
    if ss.get("state") == "off":
        return
    try:
        timing = next_update.DeviceTiming(device)
        ss["next_update"] = timing.view()
    except Exception:
        return
    if timing.reach.live:
        ss["predicted_rel"] = "connected"


def _smart_sync_header(ss: dict[str, Any]) -> dict[str, Any]:
    """Build the inline header pill + meter fields for the Smart Sync
    panel: a short tag ("Trusted" / "Warming up · 2 of 3 wakes" /
    "Waiting") and a 0-10 confidence meter percent."""
    state = ss.get("state")
    confidence = ss.get("confidence") or 0
    confidence_pct = min(100, max(0, int(confidence) * 10))
    if state == "active":
        return {
            "tag": "Trusted",
            "tone": "ok",
            "confidence_pct": confidence_pct,
            "explainer": "This device's wakes land within ±60 s; the scheduler is JIT-rendering for it.",
        }
    if state == "warming":
        wakes = int(confidence)
        return {
            "tag": f"Warming up · {wakes} of 3 wakes",
            "tone": "warn",
            "confidence_pct": confidence_pct,
            "explainer": "One more on-time wake will flip this device to Trusted and widen its sync window.",
        }
    if state == "waiting":
        return {
            "tag": "Waiting for heartbeat",
            "tone": "muted",
            "confidence_pct": 0,
            "explainer": "Once the device wakes and publishes its heartbeat you'll see a prediction here.",
        }
    return {
        "tag": "Unavailable",
        "tone": "muted",
        "confidence_pct": 0,
        "explainer": ss.get("reason") or "",
    }


def _reported_panel_hint(device: Device, parsed: dict[str, Any]) -> str | None:
    """Reconcile the panel's reported width/height with the editable
    panel.w/h so the user understands why the numbers don't match when
    they're rotated. Returns a sentence like "Device reports 1600 × 1200
    — values are swapped here because rotation is 90°." or None when
    nothing's been reported yet."""
    reported_w = parsed.get("panel_w") or parsed.get("reported_w") or parsed.get("width")
    reported_h = parsed.get("panel_h") or parsed.get("reported_h") or parsed.get("height")
    if reported_w is None or reported_h is None:
        return None
    try:
        rw, rh = int(reported_w), int(reported_h)
    except (TypeError, ValueError):
        return None
    panel = device.panel or {}
    cur_w, cur_h = int(panel.get("w") or 0), int(panel.get("h") or 0)
    orientation = panel.get("orientation", "landscape")
    rotated = orientation in ("portrait", "portrait_flipped")
    if rotated and (cur_w, cur_h) == (rh, rw):
        suffix = " — values are swapped here because rotation is 90° / 270°."
    else:
        suffix = ""
    return f"Device reports {rw} × {rh}{suffix}"


def _status_view(device: Device) -> dict[str, Any]:
    """Build the status-block dict the template renders above the config
    form: freshness class (ok / warn / stale / unknown), relative time,
    the parsed key/value pairs, humanized status tiles, the smart-sync
    telemetry summary, and a reconcile hint for the panel dims."""
    cache = device_status().get(device.id)
    parsed, phone_readings = _phone_status_readings(device.id, cache)
    smart_sync = _smart_sync_view(device.id)
    _add_next_update(device, smart_sync)
    base: dict[str, Any] = {
        "health": "unknown",
        "relative": "no heartbeat received yet",
        # Epoch seconds of the last heartbeat, for sorting lists by it.
        "seen_at": None,
        "parsed": parsed,
        "phone_readings": phone_readings,
        "tiles": _status_tiles(parsed),
        "smart_sync": smart_sync,
        "smart_sync_header": _smart_sync_header(smart_sync),
        "reported_panel_hint": None,
        "firmware": _firmware_view(device, parsed),
        "ota": None,
        # Bound albums show even with no heartbeat on record: a binding that
        # has never reported is when you most need to see it, and the line
        # carries the Resync control (#247).
        "collection": _collection_view(device, {}),
    }
    if cache is None:
        return base
    age = max(0.0, time.time() - float(cache.get("received_at", 0)))
    health = health_for_age(device.id, age)
    base.update(
        {
            "health": health,
            "relative": format_relative(age),
            "seen_at": float(cache.get("received_at", 0)) or None,
            "parsed": parsed,
            "tiles": _status_tiles(parsed),
            "reported_panel_hint": _reported_panel_hint(device, parsed),
            "firmware": _firmware_view(device, parsed),
            "ota": _ota_view(cache.get("ota")),
            "collection": _collection_view(device, cache),
        }
    )
    return base


def _phone_status_readings(
    device_id: str, cache: dict[str, Any] | None
) -> tuple[dict[str, Any], dict[str, str]]:
    """Presentation only: phone readings never update heartbeat time or push gates."""
    cache = cache or {}
    parsed = dict(cache.get("parsed") or {})
    observation = (current_app.config["DEVICE_FACTS"].get(device_id) or {}).get("mode_observation")
    labels: dict[str, str] = {}
    if (
        not isinstance(observation, dict)
        or not isinstance(observation.get("source"), str)
        or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", observation["source"])
    ):
        return parsed, labels
    heartbeat_at = float(cache.get("received_at") or 0)
    for field, key, parsed_key in (
        ("battery", "percent", "battery_pct"),
        ("firmware", "version", "fw_version"),
    ):
        reading = observation.get(field)
        if not isinstance(reading, dict) or not isinstance(reading.get("observed_at"), str):
            continue
        value = reading.get(key)
        if field == "battery":
            if type(value) is not int or not 0 <= value <= 100:
                continue
        elif not isinstance(value, str) or not value.strip():
            continue
        try:
            stamp = datetime.fromisoformat(reading["observed_at"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                continue
            if parsed.get(parsed_key) is not None and stamp.timestamp() <= heartbeat_at:
                continue
        except (ValueError, OverflowError, OSError):
            continue
        parsed[parsed_key] = value
        # Avoid showing an older Wi-Fi voltage alongside a newer BLE percentage.
        if field == "battery":
            parsed.pop("battery_mv", None)
            parsed.pop("power_plugged", None)
        labels[field] = "Bluetooth · " + _stamp_label(stamp.astimezone())
    return parsed, labels


# Reported playback state → pill colour for the Devices-card album line.
_COLLECTION_PILL_CLASS = {
    "playing": "is-ok",
    "syncing": "is-warn",
    "paused": "is-neutral",
    "error": "is-danger",
}


def _collection_view(device: Device, cache: dict[str, Any]) -> dict[str, Any] | None:
    """Shape the offline-album playback line for the Devices card, or None.

    Shown while an enabled album is bound to this device. The *reported* half
    (state pill, counts, age) is filled only when the device's last report
    describes that album, so a leftover report from an unbound album doesn't
    linger; the line itself stays either way, because a binding that has never
    produced a report is exactly when you want to see it, and it carries the
    Resync control (#247). Deliberately never names a current frame: once
    playback is local the report is an observation, not a live "current
    screen" (frame-cache contract, "Reporting and truthful state")."""
    store = current_app.config.get("ALBUM_STORE")
    if store is None:
        return None
    from app.collection_sync import bound_album_for

    album = bound_album_for(store, device.id)
    if album is None:
        return None
    report = cache.get("collection_report")
    if not isinstance(report, dict) or report.get("id") != f"album:{album.id}":
        return {
            "album_name": album.name,
            "state": "",
            "pill_class": None,
            "counts": None,
            "relative": None,
        }
    cached = report.get("cached")
    total = report.get("total")
    counts = None
    if isinstance(cached, int) and isinstance(total, int):
        counts = f"{cached} of {total} frames cached"
    received = report.get("received_at")
    relative = None
    if isinstance(received, (int, float)):
        relative = format_relative(max(0.0, time.time() - float(received)))
    state = str(report.get("state") or "")
    return {
        "album_name": album.name,
        "state": state,
        "pill_class": _COLLECTION_PILL_CLASS.get(state, "is-neutral"),
        "counts": counts,
        "relative": relative,
    }


# Phase → pill colour for the Devices-card OTA chip. In-progress phases fall
# through to the neutral accent pill.
_OTA_PILL_CLASS = {
    "confirmed": "is-ok",
    "failed": "is-danger",
    "rolled_back": "is-danger",
    "rejected": "is-warn",
}


def _ota_view(report: Any) -> dict[str, Any] | None:
    """Shape the OTA-report chip for the Devices card, or None when the device
    has reported no OTA lifecycle state (contract: "State reporting")."""
    if not isinstance(report, dict) or not report.get("phase"):
        return None
    phase = str(report["phase"])
    return {
        "phase": phase,
        "reason": report.get("reason"),
        "target_fw": report.get("target_fw"),
        "detail": report.get("detail"),
        "pill_class": _OTA_PILL_CLASS.get(phase, "is-accent"),
    }


def _firmware_view(device: Device, parsed: dict[str, Any]) -> dict[str, Any]:
    """Compose the firmware-version chip data for the Devices card.

    Combines the ``fw_version`` value the client reported in its most
    recent heartbeat with the latest known version for its kind from the
    firmware-check module (which polls api.tesserae.ink lazily with a
    60-minute cache). The lookup never waits on the network: a cold or
    expired cache starts a background fetch and this render shows the
    chip without a "latest", the next one has it.

    The api.tesserae.ink lookup is off by default and only runs when
    ``settings.app.check_firmware_updates`` is enabled; when it's off,
    the chip shows the reported ``fw_version`` with ``state="no_data"``
    so the "update available" pill never fires. Keeps the app's default
    posture "no outbound calls" honest.

    Returns a dict with:
      * ``current``: the reported fw_version, or None.
      * ``latest``: the latest known version, or None.
      * ``state``: one of "current", "outdated", "unknown", "no_data",
        matching :func:`app.firmware_check.compare_versions`.
      * ``release_url``: URL to the release notes for ``latest``.
      * ``notes_headline``: short release summary for ``latest``.
    """
    kind_id = device.kind_of or device.id
    current = parsed.get("fw_version")
    current_str = str(current) if isinstance(current, (str, int, float)) else None
    latest = None
    if _firmware_check_enabled():
        latest = firmware_check_module.latest_for_kind(
            kind_id, current=current_str or "", wait=False
        )
    state = firmware_check_module.compare_versions(current_str, latest)
    return {
        "current": current_str,
        "latest": latest.version if latest else None,
        "state": state,
        "release_url": latest.url if latest else None,
        "notes_headline": latest.notes_headline if latest else None,
    }


def _firmware_check_enabled() -> bool:
    """Whether outbound api.tesserae.ink calls are allowed.

    Reads the master ``settings.app.online_features`` switch (off by default;
    see :func:`app.online.online_enabled`). Firmware lookups, the app update
    check, and the marketplace install count all ride this one switch."""
    from app import online

    return online.online_enabled(current_app.config.get("SETTINGS_STORE"))


def _format_duration(seconds: float) -> str:
    """Tense-neutral duration formatter for smart-sync display, so the
    caller can prefix with 'in' / 'ago' without doubling-up the
    helper's existing 'ago' suffix."""
    if seconds < 5:
        return "a moment"
    if seconds < 60:
        return f"{int(seconds)} s"
    if seconds < 3600:
        return f"{int(seconds / 60)} min"
    if seconds < 86400:
        return f"{int(seconds / 3600)} h"
    return f"{int(seconds / 86400)} d"


def _smart_sync_view(device_id: str) -> dict[str, Any]:
    """Build the smart-sync sub-block for a device card. Always
    returns a dict; the ``reason`` field explains in plain English
    why the device is in its current state so the user can diagnose
    why their schedule's smart-sync dot isn't green yet.

    Pulls from the TelemetryStore (issue #10). The smart-sync
    section is always rendered on the device card so the user can
    see the diagnostic state even before any heartbeat has been
    recorded."""
    telemetry = current_app.config.get("DEVICE_TELEMETRY")
    if telemetry is None:
        return {
            "state": "off",
            "reason": "Smart-sync telemetry store isn't wired (this should not happen in production).",
        }
    entry = telemetry.get(device_id)
    if entry is None or entry.last_heartbeat_at is None:
        return {
            "state": "waiting",
            "reason": (
                "No heartbeat with telemetry recorded yet. Once the device wakes and "
                "publishes its heartbeat, you'll see the prediction and confidence here."
            ),
        }

    now_ts = time.time()
    predicted_rel: str | None = None
    if entry.predicted_next_wake_at is not None:
        delta = entry.predicted_next_wake_at - now_ts
        if delta > 0:
            # format_relative is past-only ("32 s ago"); build the
            # future-tense ourselves so we don't end up with the
            # broken "in 30 s ago" sandwich.
            predicted_rel = f"in {_format_duration(delta)}"
        else:
            predicted_rel = f"{_format_duration(-delta)} ago (overdue)"
    offset_text: str | None = None
    if entry.last_wake_offset_s is not None:
        signed = entry.last_wake_offset_s
        offset_text = f"{'+' if signed >= 0 else ''}{signed}s"

    # Reason text by current state. Goal: tell the user exactly what
    # to do next when they see the dot stuck on warming. The most
    # common failure mode is that the firmware doesn't publish
    # sleep_until / next_sleep_s AND the configured sleep_interval_s
    # doesn't match the firmware's actual cycle, so every wake
    # arrives way off the prediction and confidence never accrues.
    if entry.always_on:
        # Nothing to time a render against: the panel is reachable
        # continuously, so smart sync stops holding fires for it rather
        # than aiming at a wake that never comes.
        reason = (
            "This device stays awake, so there's no wake to sync to. Smart sync "
            "fires immediately for pages bound to it and the frame is waiting on "
            "the device's next poll."
        )
    elif entry.predicted_next_wake_at is None:
        reason = (
            "No prediction possible. The firmware isn't publishing "
            "'sleep_until' or 'next_sleep_s' AND no sleep cycle is configured "
            "for this device. Either update the firmware (handover prompt in "
            "the smart-sync issue), or set a sleep cycle in this device's "
            "settings to match the firmware's actual deep-sleep duration."
        )
    elif entry.is_trusted:
        reason = (
            f"Trusted. The scheduler will JIT-render for this device when a "
            f"bound schedule has smart sync on. Last {entry.consecutive_on_time_wakes} "
            f"consecutive wake(s) landed within ±60s of prediction."
        )
    elif entry.consecutive_on_time_wakes > 0:
        reason = (
            f"Warming up: {entry.consecutive_on_time_wakes}/3 consecutive on-time "
            "wakes. One more on-time wake will flip this device to trusted."
        )
    elif entry.last_wake_offset_s is not None:
        # We made predictions, but none landed within ±60s of the
        # actual wake. Almost always: configured sleep interval !=
        # actual firmware cycle.
        reason = (
            f"Last wake missed the prediction by {entry.last_wake_offset_s}s "
            "(tolerance is ±60s). The configured sleep cycle probably doesn't "
            "match the firmware's actual deep-sleep duration. Adjust the "
            "device's 'sleep interval' setting to match, or have the firmware "
            "publish 'sleep_until' / 'next_sleep_s' for a perfect match."
        )
    else:
        # Edge case: prediction exists but no previous prediction to
        # compare against (this is the very first heartbeat after the
        # store learned of the device). Next wake will start the
        # confidence ramp.
        reason = (
            "Prediction recorded. The next wake will start the confidence "
            "counter; 3 consecutive on-time wakes flip this device to trusted."
        )

    return {
        # An always-on device needs no confidence ramp to be useful to
        # smart sync, so it reads as active rather than sitting on
        # "warming" forever.
        "state": "active" if (entry.always_on or entry.is_trusted) else "warming",
        "is_trusted": entry.is_trusted,
        "confidence": entry.consecutive_on_time_wakes,
        "last_heartbeat_rel": format_relative(max(0.0, now_ts - entry.last_heartbeat_at)),
        "predicted_rel": predicted_rel,
        "predicted_at": entry.predicted_next_wake_at,
        "interval_s": entry.last_sleep_interval_s,
        "offset_text": offset_text,
        "reason": reason,
    }


def _values_for_core(
    section_name: str, fields: list[dict[str, Any]], raw: dict[str, Any]
) -> dict[str, Any]:
    """Translate raw disk values for a core section (app / broker) into
    UI-facing values, applying defaults + masking secrets."""
    out: dict[str, Any] = {}
    for field in fields:
        name = str(field["name"])
        is_secret = bool(field.get("secret"))
        disk = f"{name}_secret" if is_secret else name
        if disk in raw:
            out[name] = SECRET_MASK if is_secret else raw[disk]
        else:
            out[name] = field.get("default", "")
    return out


def _truthy_setting(value: object) -> bool:
    """Loose truthiness for stored switch values (bool, ``"true"``/``"on"``, 1)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _broker_mqtt_url(raw: dict[str, Any]) -> str:
    """The ``mqtt://host:port`` clients should point at, from the saved
    broker config. For the built-in broker a 0.0.0.0 bind resolves to the
    host's LAN IP (what other machines actually connect to) and a loopback
    bind stays 127.0.0.1; for an external broker it's the configured
    host:port. Returns ``-`` when no external host is set.

    Suffixes a hint when the resolved address is a Docker bridge, that
    means we're running inside the official Docker image, the user hasn't
    set ``TESSERAE_HOST_IP``, and the URL would be useless to clients on
    the LAN. Surfaces the same warning the onboarding wizard shows."""
    if _truthy_setting(raw.get("embedded_enabled")):
        bind = str(raw.get("embedded_bind") or "127.0.0.1").strip() or "127.0.0.1"
        port = raw.get("embedded_port") or 1883
        if bind in ("0.0.0.0", "::"):
            host = detect_local_ip()
        elif bind in ("127.0.0.1", "localhost", "::1"):
            host = "127.0.0.1"
        else:
            host = bind
    else:
        host = str(raw.get("host") or "").strip()
        port = raw.get("port") or 1883
        if not host:
            return "-"
    url = f"mqtt://{url_host(host)}:{port}"
    if docker_bridge_ip_warning() and is_docker_bridge_ip(host):
        url += ", set TESSERAE_HOST_IP"
    return url


_EMBEDDED_BROKER_FIELD_NAMES = frozenset(
    {
        "embedded_enabled",
        "embedded_port",
        "embedded_bind",
        "embedded_username",
        "embedded_password",
    }
)

# Connection fields HA's Configuration tab owns, see ``app.ha_options``.
# Hidden from the Settings card so the user has one place to manage
# them; the card's ``MQTT URL`` meta line still shows the effective
# host:port so they can verify what's resolved.
_HA_MANAGED_BROKER_FIELD_NAMES = frozenset({"host", "port", "username", "password"})


def _locale_choices() -> list[dict[str, str]]:
    """Language rows for the locale pickers: every tag a loaded widget
    ships ``strings/<tag>.json`` for, plus English. See
    ``app.locale_choices`` for why this isn't a static list."""
    from app.locale_choices import available_locales

    return available_locales(current_app.config.get("PLUGIN_REGISTRY"))


def _app_fields_with_locale_choices() -> list[dict[str, Any]]:
    """APP_FIELDS with the ``locale`` select's choices expanded from the
    bare ``system`` sentinel to ``system`` + the live language list, so
    a widget adding a translation surfaces in Settings without a code
    change here (issue #279)."""
    return [
        {**f, "choices": [*f.get("choices", []), *_locale_choices()]}
        if f.get("name") == "locale"
        else f
        for f in APP_FIELDS
    ]


def _broker_fields_with_client_id_hint() -> list[dict[str, Any]]:
    """BROKER_FIELDS with the client_id field's placeholder set to the live
    (auto) client id, so a blank field shows what it actually connects as
    (e.g. ``tesserae-<hostname>`` / ``…-dev``) rather than looking unset.

    Under HA Ingress two groups of fields are stripped:
      * embedded broker fields (the bundled Mosquitto add-on already owns
        1883, see ``transport_wiring._rebuild_transport``).
      * host / port / username / password, managed by HA's Configuration
        tab and applied at every container start by ``app.ha_options``.
    """
    fields = BROKER_FIELDS
    if current_app.config.get("HA_INGRESS_MODE"):
        hidden = _EMBEDDED_BROKER_FIELD_NAMES | _HA_MANAGED_BROKER_FIELD_NAMES
        fields = [f for f in fields if f.get("name") not in hidden]
    transport_obj = current_app.config.get("MQTT_TRANSPORT")
    auto = getattr(transport_obj, "client_id", "") or ""
    if not auto:
        return list(fields)
    return [
        {**f, "placeholder": f"{auto} (auto)"} if f.get("name") == "client_id" else f
        for f in fields
    ]
