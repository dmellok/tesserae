"""Palette-profile routes for the Calibration tab.

Each device stores its active profile as
``settings.devices.<instance_id>.palette_profile_slug``. Bundled
profiles ship in :mod:`app.palette_profiles.bundled`; user profiles
live under ``data/palette_profiles/<slug>.json``. All routes redirect
back to the device's Calibration tab with a flash message; JSON
callers can peek at the flash but the primary caller is the
Calibration tab form.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flask import Response as FlaskResponse
from flask import current_app, flash, redirect, request, url_for
from werkzeug.wrappers import Response

from app.device_loader import Device
from app.palette_profiles import (
    BUNDLED_PROFILES,
    PaletteProfile,
    PaletteProfileStore,
    bundled_profile,
    profile_from_dict,
    slugify,
)

from ._shared import bp, device_status, devices, push_manager, settings_store


def _profile_store() -> PaletteProfileStore:
    """Cheap builder off ``DATA_ROOT``; the store is stateless apart
    from the on-disk dir so there's no benefit to caching it in
    ``app.config``."""
    return PaletteProfileStore(Path(current_app.config["DATA_ROOT"]))


def _write_device_slug(instance_id: str, slug: str) -> None:
    """Set the device's active palette profile slug via the same
    single-field patch pattern the rest of the devices routes use."""
    field = [{"name": "palette_profile_slug", "type": "string", "default": ""}]
    settings_store().update_for_namespace(
        "devices", instance_id, {"palette_profile_slug": slug}, field
    )


def _redirect_to_calibration(instance_id: str) -> Response:
    """Every action lands the user back on the calibration page of the
    device they were editing."""
    return redirect(url_for("auth.device_calibration", instance_id=instance_id))


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _picpak_test(device: Device, updated: dict[str, Any], pattern: str, send: bool) -> Response:
    from app.chroma.picpak import swatch_chart
    from app.panel import device_panel
    from app.panel_preview import render_panel_preview

    from ._shared import renderers

    target = device_panel(device)
    renderer = renderers().get("esp32_bin")
    if target is None or renderer is None:
        return FlaskResponse("PicPak renderer unavailable", status=404)
    fit = None
    if pattern == "swatches":
        updated = dict(updated, swatches=True)
        source = swatch_chart(updated["panel"], target.w, target.h, target.underscan)
    elif pattern == "latest":
        previous = push_manager().picpak_source(device.id)
        if previous is None:
            return FlaskResponse("Send an image first or choose Palette swatches.", status=404)
        digest, fit = previous
        path = Path(current_app.config["DATA_ROOT"]) / "core" / "renders" / f"{digest}.png"
        try:
            source = path.read_bytes()
        except FileNotFoundError:
            return FlaskResponse("Image unavailable. Try Palette swatches.", status=404)
    else:
        return FlaskResponse("Unknown preview source.", status=400)
    if send:
        result = push_manager().push_image(
            source,
            source_label=f"test-pattern:chroma-{pattern}:{device.id}",
            device_id=device.id,
            fit=fit,
            picpak_test=updated,
        )
        if result.status != "sent":
            return FlaskResponse(
                "Could not send the pattern. Check the device settings.", status=503
            )
        return FlaskResponse("Sent to panel. Wake the PicPak to fetch it.", mimetype="text/plain")
    png = render_panel_preview(
        source,
        renderer=renderer,
        panel=target,
        settings={"_picpak_chroma": updated, "image_fit": fit},
    )
    return FlaskResponse(png, mimetype="image/png", headers={"Cache-Control": "no-store"})


@bp.post("/settings/devices/<instance_id>/picpak-chroma")
def picpak_chroma_save(instance_id: str) -> Response:
    from app.chroma import LIMITS, check_encoder, picpak

    device = devices().get(instance_id)
    if device is None or not picpak.supported(device, device_status().get(instance_id) or {}):
        return FlaskResponse("PicPak photo mode unavailable", status=404)
    values = picpak.options(settings_store(), instance_id)
    updated = dict(values)
    mode = request.form.get("mode")
    reported = picpak.display(device_status()[instance_id].get("parsed") or {})
    speed = None
    if reported is not None and mode in picpak.SPEEDS:
        speed = picpak.SPEEDS.index(mode)
        mode = "photo" if speed == 3 else "standard"
    elif reported is not None and mode == "standard":
        speed = 2
    panel = request.form.get("panel")
    if mode not in ("standard", "photo") or panel not in picpak.WIRE_PANEL:
        return FlaskResponse("Invalid PicPak mode or panel", status=400)
    preview = request.form.get("preview") == "1"
    send = request.form.get("send") == "1"
    if send and (preview or values["mode"] != "photo"):
        return FlaskResponse("Save Chroma 16 before sending to the panel.", status=409)
    if mode == "standard":
        if preview or send:
            return FlaskResponse("Select Photo mode to preview", status=400)
        updated["mode"] = mode
    else:
        updated.update(mode=mode, panel=panel)
    for name, (low, high) in LIMITS.items():
        if mode == "photo" and name in request.form:
            number = request.form.get(name, type=int)
            if number is None or not low <= number <= high:
                return FlaskResponse("Invalid photo adjustment", status=400)
            updated[name] = number
    test = preview or send
    pattern = request.form.get("source", "swatches")
    if mode == "photo" and not (test and pattern == "swatches"):
        try:
            check_encoder()
        except RuntimeError as exc:
            current_app.logger.warning("PicPak encoder unavailable", exc_info=True)
            if test:
                return FlaskResponse(str(exc), status=503)
            flash(str(exc), "error")
            return _redirect_to_calibration(instance_id)
    if test:
        return _picpak_test(device, updated, pattern, send)
    from app.device_service import CONFIG_SAVE_LOCK

    with CONFIG_SAVE_LOCK:
        changes: dict[str, Any] = {}
        values = picpak.options(settings_store(), instance_id)
        if mode == "standard":
            updated = dict(values, mode="standard")
        if updated != values:
            changes["picpak_chroma"] = updated
        display = picpak.saved_display(settings_store(), instance_id) or reported
        if display is not None:
            old, rev = display
            if speed is None:
                speed = picpak.speed_for_mode(mode, old)
            if speed != old:
                if rev >= picpak.MAX_REVISION:
                    return FlaskResponse("Display revision exhausted", status=409)
                changes.update(picpak_mode=speed, picpak_rev=rev + 1)
        if changes:
            settings_store().update_item("devices", instance_id, changes)
    if "picpak_chroma" in changes:
        push_manager().invalidate_picpak(instance_id, format_changed=mode != values["mode"])
    if "picpak_mode" in changes:
        picpak.publish_display(current_app, device)
    flash("PicPak display settings saved.", "ok")
    return _redirect_to_calibration(instance_id)


@bp.post("/settings/devices/<instance_id>/palette/apply")
def devices_palette_apply(instance_id: str) -> Response:
    """Apply a bundled or user profile to the device. Empty slug
    clears the override (device falls back to nominal / built-in
    calibrated palette)."""
    device = devices().get(instance_id)
    if device is None:
        flash(f"Unknown device {instance_id!r}.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    slug = (request.form.get("slug") or "").strip()
    if slug:
        found = bundled_profile(slug) or _profile_store().load(slug)
        if found is None:
            flash(f"Unknown palette profile {slug!r}.", "error")
            return _redirect_to_calibration(instance_id)
    _write_device_slug(instance_id, slug)
    label = "cleared" if not slug else f"applied {slug!r}"
    flash(f"Palette profile {label} for {device.name!r}.", "ok")
    return _redirect_to_calibration(instance_id)


@bp.post("/settings/devices/<instance_id>/palette/save")
def devices_palette_save(instance_id: str) -> Response:
    """Save the currently-picked bundled profile as a new user
    profile (with a new name), then apply it to the device so the
    user is editing "their" copy."""
    device = devices().get(instance_id)
    if device is None:
        flash(f"Unknown device {instance_id!r}.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    name = (request.form.get("name") or "").strip()
    if not name:
        flash("Give the profile a name before saving.", "error")
        return _redirect_to_calibration(instance_id)
    base_slug = (request.form.get("base_slug") or "").strip()
    base = bundled_profile(base_slug) or _profile_store().load(base_slug)
    if base is None:
        flash(f"Unknown base profile {base_slug!r}.", "error")
        return _redirect_to_calibration(instance_id)
    store = _profile_store()
    new_slug = slugify(name)
    suffix = 2
    original = new_slug
    while not store.slug_available(new_slug):
        new_slug = f"{original}-{suffix}"
        suffix += 1
    new_profile = PaletteProfile(
        slug=new_slug,
        name=name,
        family=base.family,
        palette=base.palette,
        gray=base.gray,
        tone=base.tone,
        dither=base.dither,
        edges=base.edges,
        bundled=False,
        based_on=base.based_on or base.slug,
        attribution=base.attribution,
        notes=base.notes,
        saved_at=_now_iso(),
    )
    store.save(new_profile)
    _write_device_slug(instance_id, new_slug)
    flash(f"Saved palette profile {name!r} and applied it to {device.name!r}.", "ok")
    return _redirect_to_calibration(instance_id)


@bp.post("/settings/devices/<instance_id>/palette/update-tone")
def devices_palette_update_tone(instance_id: str) -> Response:
    """Update the tone / dither knobs on the device's active profile.

    Bundled profiles fork into a user profile named "<Base name> (edited)"
    on first tweak; subsequent tweaks update the fork in place. User
    profiles are edited directly. The renderer picks up the new values
    on the next push (no restart needed)."""
    from app.palette_profiles.schema import (
        MAX_NATIVE_TOLERANCE,
        DitherSettings,
        EdgeSettings,
        ToneSettings,
    )

    device = devices().get(instance_id)
    if device is None:
        flash(f"Unknown device {instance_id!r}.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    slug_field = [{"name": "palette_profile_slug", "type": "string", "default": ""}]
    raw = settings_store().get_for_runtime("devices", instance_id, slug_field)
    slug = str(raw.get("palette_profile_slug") or "").strip()
    if not slug:
        flash("Pick a palette profile before editing tone.", "error")
        return _redirect_to_calibration(instance_id)
    base = bundled_profile(slug) or _profile_store().load(slug)
    if base is None:
        flash(f"Unknown palette profile {slug!r}.", "error")
        return _redirect_to_calibration(instance_id)

    def _as_int(key: str, default: int) -> int:
        try:
            return int(request.form.get(key, default) or default)
        except (TypeError, ValueError):
            return default

    new_tone = ToneSettings(
        exposure=max(-100, min(100, _as_int("exposure", base.tone.exposure))),
        contrast=base.tone.contrast,
        saturation=base.tone.saturation,
        s_curve=max(-100, min(100, _as_int("s_curve", base.tone.s_curve))),
        lab_compress_min=max(0, min(100, _as_int("lab_compress_min", base.tone.lab_compress_min))),
        lab_compress_max=max(0, min(100, _as_int("lab_compress_max", base.tone.lab_compress_max))),
    )
    color_match_raw = (request.form.get("color_match") or base.dither.color_match).strip()
    if color_match_raw not in ("rgb", "lab", "chroma-aware"):
        color_match_raw = base.dither.color_match
    new_dither = DitherSettings(
        algorithm=base.dither.algorithm,
        serpentine=bool(request.form.get("serpentine")),
        color_match=color_match_raw,
        diffusion_strength=max(0, min(200, _as_int("diffusion_strength", 100))),
    )
    new_edges = EdgeSettings(
        preserve_line_art=bool(request.form.get("preserve_line_art")),
        smoothing_radius=max(0, min(3, _as_int("smoothing_radius", 0))),
        protect_native_colours=max(
            0, min(MAX_NATIVE_TOLERANCE, _as_int("protect_native_colours", 0))
        ),
    )
    store = _profile_store()
    if base.bundled:
        # Fork the bundled preset. Naming skips a suffix on the first
        # fork; subsequent forks tack on ``-2``, ``-3``... same suffix
        # loop the Save-as-new flow uses.
        forked_slug = f"{base.slug}-edited"
        suffix = 2
        original = forked_slug
        while not store.slug_available(forked_slug):
            forked_slug = f"{original}-{suffix}"
            suffix += 1
        forked = PaletteProfile(
            slug=forked_slug,
            name=f"{base.name} (edited)",
            family=base.family,
            palette=base.palette,
            gray=base.gray,
            tone=new_tone,
            dither=new_dither,
            edges=new_edges,
            bundled=False,
            based_on=base.based_on or base.slug,
            attribution=base.attribution,
            notes=base.notes,
            saved_at=_now_iso(),
        )
        store.save(forked)
        _write_device_slug(instance_id, forked_slug)
        flash(f"Forked {base.name!r} into an editable copy and applied it.", "ok")
        return _redirect_to_calibration(instance_id)
    # Non-bundled: edit in place. Every group the tone form submits is
    # written here, edges included; carrying ``base.edges`` through took the
    # first value a bundled preset was forked with and then ignored every
    # later one, so an edge slider could only be changed by resetting the
    # device back to the preset and forking again (discussion #227).
    updated = PaletteProfile(
        slug=base.slug,
        name=base.name,
        family=base.family,
        palette=base.palette,
        gray=base.gray,
        tone=new_tone,
        dither=new_dither,
        edges=new_edges,
        bundled=False,
        based_on=base.based_on,
        attribution=base.attribution,
        notes=base.notes,
        saved_at=_now_iso(),
    )
    store.save(updated)
    flash(f"Updated tone for profile {base.name!r}.", "ok")
    return _redirect_to_calibration(instance_id)


def _gray_level_count_for(family: str) -> int:
    """Levels in a grayscale profile family, or 0 when it's a colour one."""
    if family == "gray_4":
        return 4
    if family == "gray_8":
        return 8
    if family == "gray_16":
        return 16
    return 0


def _unique_slug(store: Any, wanted: str) -> str:
    """First free slug at or after ``wanted``, suffixing ``-2``, ``-3``..."""
    slug = wanted
    suffix = 2
    while not store.slug_available(slug):
        slug = f"{wanted}-{suffix}"
        suffix += 1
    return slug


@bp.post("/settings/devices/<instance_id>/palette/update-palette")
def devices_palette_update_palette(instance_id: str) -> Response:
    """Update the RGB values on the device's active profile.

    Accepts six (Spectra 6) or seven (Inky 7-colour) ``#rrggbb`` hex
    values keyed ``black`` / ``white`` / ``yellow`` / ``red`` / ``blue``
    / ``green`` (+ optional ``orange`` for Inky). Bundled profiles fork
    on first edit, mirroring the tone-editor flow; user profiles are
    edited in place. The renderer picks up the new palette on the next
    push."""
    from dataclasses import replace

    from app.palette_profiles.schema import GrayRamp, PaletteColors

    device = devices().get(instance_id)
    if device is None:
        flash(f"Unknown device {instance_id!r}.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    slug_field = [{"name": "palette_profile_slug", "type": "string", "default": ""}]
    raw = settings_store().get_for_runtime("devices", instance_id, slug_field)
    slug = str(raw.get("palette_profile_slug") or "").strip()
    if not slug:
        flash("Pick a palette profile before editing colours.", "error")
        return _redirect_to_calibration(instance_id)
    base = bundled_profile(slug) or _profile_store().load(slug)
    if base is None:
        flash(f"Unknown palette profile {slug!r}.", "error")
        return _redirect_to_calibration(instance_id)

    def _hex(key: str, default: str) -> str:
        val = (request.form.get(key) or "").strip()
        # ``<input type="color">`` always submits ``#rrggbb``. Reject
        # anything that doesn't match the shape so a broken submit
        # can't put garbage in the profile.
        if len(val) == 7 and val.startswith("#"):
            try:
                int(val[1:], 16)
                return val
            except ValueError:
                return default
        return default

    # Grayscale panels post one ``level<i>`` per level instead of named
    # inks, and the result lands on the profile's ramp rather than its
    # colours. Reading the colour names here would have discarded every
    # edit a grey panel's editor submitted.
    gray_levels = _gray_level_count_for(base.family)
    if gray_levels:
        current = base.gray.as_tuples(gray_levels) or ()
        anchors: list[str] = []
        for i in range(gray_levels):
            fallback = (
                f"#{current[i][0]:02x}{current[i][1]:02x}{current[i][2]:02x}"
                if i < len(current)
                else "#000000"
            )
            anchors.append(_hex(f"level{i}", fallback))
        new_gray = GrayRamp(levels=tuple(anchors))
        updated_profile = replace(base, gray=new_gray, bundled=False, saved_at=_now_iso())
        store = _profile_store()
        if base.bundled:
            forked_slug = _unique_slug(store, f"{base.slug}-edited")
            forked = replace(
                updated_profile,
                slug=forked_slug,
                name=f"{base.name} (edited)",
                based_on=base.based_on or base.slug,
            )
            store.save(forked)
            _write_device_slug(instance_id, forked_slug)
            flash(f"Forked {base.name!r} into an editable copy with your grey levels.", "ok")
        else:
            store.save(updated_profile)
            flash(f"Updated grey levels for profile {base.name!r}.", "ok")
        return _redirect_to_calibration(instance_id)

    new_palette = PaletteColors(
        black=_hex("black", base.palette.black),
        white=_hex("white", base.palette.white),
        yellow=_hex("yellow", base.palette.yellow),
        red=_hex("red", base.palette.red),
        blue=_hex("blue", base.palette.blue),
        green=_hex("green", base.palette.green),
        orange=(
            _hex("orange", base.palette.orange or "#ff8c00")
            if base.palette.orange is not None
            else None
        ),
    )
    store = _profile_store()
    if base.bundled:
        forked_slug = f"{base.slug}-edited"
        suffix = 2
        original = forked_slug
        while not store.slug_available(forked_slug):
            forked_slug = f"{original}-{suffix}"
            suffix += 1
        forked = PaletteProfile(
            slug=forked_slug,
            name=f"{base.name} (edited)",
            family=base.family,
            palette=new_palette,
            tone=base.tone,
            dither=base.dither,
            edges=base.edges,
            bundled=False,
            based_on=base.based_on or base.slug,
            attribution=base.attribution,
            notes=base.notes,
            saved_at=_now_iso(),
        )
        store.save(forked)
        _write_device_slug(instance_id, forked_slug)
        flash(f"Forked {base.name!r} into an editable copy with your palette.", "ok")
        return _redirect_to_calibration(instance_id)
    updated = PaletteProfile(
        slug=base.slug,
        name=base.name,
        family=base.family,
        palette=new_palette,
        tone=base.tone,
        dither=base.dither,
        edges=base.edges,
        bundled=False,
        based_on=base.based_on,
        attribution=base.attribution,
        notes=base.notes,
        saved_at=_now_iso(),
    )
    store.save(updated)
    flash(f"Updated palette for profile {base.name!r}.", "ok")
    return _redirect_to_calibration(instance_id)


@bp.post("/settings/devices/<instance_id>/palette/reset")
def devices_palette_reset(instance_id: str) -> Response:
    """Clear the device's palette profile override so the built-in
    calibrated / nominal palette wins again."""
    device = devices().get(instance_id)
    if device is None:
        flash(f"Unknown device {instance_id!r}.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    _write_device_slug(instance_id, "")
    flash(f"Reset {device.name!r} to the built-in palette.", "ok")
    return _redirect_to_calibration(instance_id)


@bp.get("/settings/palette-profiles/<slug>/export.json")
def palette_profile_export(slug: str) -> Response:
    """Download a profile as JSON. Bundled + user profiles both
    exportable so users can share them or move between installs."""
    found = bundled_profile(slug) or _profile_store().load(slug)
    if found is None:
        return FlaskResponse("unknown profile", status=404, mimetype="text/plain")
    body = json.dumps(found.to_dict(), indent=2, sort_keys=True) + "\n"
    return FlaskResponse(
        body,
        mimetype="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{slug}.json"',
            "Cache-Control": "no-store",
        },
    )


@bp.post("/settings/palette-profiles/import")
def palette_profile_import() -> Response:
    """Upload a profile JSON. Rejects payloads that don't match the
    schema; on success, redirects to the calibration tab of the
    device supplied in ``instance_id`` (so imports flow naturally
    from the device the user was already editing)."""
    instance_id = (request.form.get("instance_id") or "").strip()
    upload = request.files.get("profile")
    if upload is None or not upload.filename:
        flash("Pick a JSON file to import.", "error")
        return (
            _redirect_to_calibration(instance_id)
            if instance_id
            else redirect(url_for("auth.settings_area", area="devices"))
        )
    try:
        raw: Any = json.loads(upload.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        flash(f"Import failed: {err}", "error")
        return (
            _redirect_to_calibration(instance_id)
            if instance_id
            else redirect(url_for("auth.settings_area", area="devices"))
        )
    if not isinstance(raw, dict):
        flash("Import failed: JSON root must be an object.", "error")
        return (
            _redirect_to_calibration(instance_id)
            if instance_id
            else redirect(url_for("auth.settings_area", area="devices"))
        )
    profile = profile_from_dict(raw)
    store = _profile_store()
    slug = profile.slug or slugify(profile.name or "imported")
    suffix = 2
    original = slug
    while not store.slug_available(slug):
        slug = f"{original}-{suffix}"
        suffix += 1
    profile = PaletteProfile(
        slug=slug,
        name=profile.name or slug,
        family=profile.family,
        palette=profile.palette,
        gray=profile.gray,
        tone=profile.tone,
        dither=profile.dither,
        edges=profile.edges,
        bundled=False,
        based_on=profile.based_on,
        attribution=profile.attribution,
        notes=profile.notes,
        saved_at=_now_iso(),
    )
    store.save(profile)
    if instance_id and devices().get(instance_id) is not None:
        _write_device_slug(instance_id, slug)
        flash(f"Imported profile {profile.name!r} and applied it.", "ok")
        return _redirect_to_calibration(instance_id)
    flash(f"Imported profile {profile.name!r}.", "ok")
    return redirect(url_for("auth.settings_area", area="devices"))


@bp.post("/settings/palette-profiles/<slug>/delete")
def palette_profile_delete(slug: str) -> Response:
    """Remove a user profile. Bundled profiles are refused. Devices
    still pointing at the deleted slug fall back to the built-in
    palette until the user re-applies something."""
    if bundled_profile(slug) is not None:
        flash("Bundled profiles can't be deleted.", "error")
        return redirect(url_for("auth.settings_area", area="devices"))
    store = _profile_store()
    if store.delete(slug):
        flash(f"Deleted profile {slug!r}.", "ok")
    else:
        flash(f"Unknown profile {slug!r}.", "error")
    return redirect(url_for("auth.settings_area", area="devices"))


def profile_choices_for(family: str) -> list[dict[str, Any]]:
    """The picker's dropdown for a device gamut. Bundled entries in
    canonical order first, then user profiles sorted newest-first (via
    ``PaletteProfileStore.list_all``). Consumed by
    :func:`app.settings.index_routes._build_sections`."""
    out: list[dict[str, Any]] = []
    for p in BUNDLED_PROFILES:
        if p.family == family:
            out.append(_choice_row(p))
    for p in _profile_store().list_all():
        if p.family == family:
            out.append(_choice_row(p))
    return out


def _choice_row(p: PaletteProfile) -> dict[str, Any]:
    return {
        "slug": p.slug,
        "name": p.name,
        "family": p.family,
        "bundled": p.bundled,
        "based_on": p.based_on,
        "attribution": p.attribution,
        "notes": p.notes,
    }
