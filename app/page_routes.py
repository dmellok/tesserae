"""Dashboard editor, single-page form-driven editor with auto-save.

The /pages/<id> endpoint serves the whole editor: page metadata, layout
picker, every cell's options, and the live preview iframe. The client
auto-saves any form change via fetch POST to the same endpoints used
for full-page submits, then asks the preview iframe to reload.

Cells whose ``plugin`` is None are valid, they're slots a layout
template created that the user hasn't filled in yet. The composer
renders them as a placeholder; the editor shows a plugin dropdown.

URLs:

  GET  /pages                          page list
  GET  /pages/new                      new-page form
  POST /pages/new                      create page (optionally seeds
                                       cells from a layout template)
  GET  /pages/<id>                     editor (single page)
  POST /pages/<id>                     update page metadata (autosave)
  POST /pages/<id>/delete              delete the page
  POST /pages/<id>/layout              apply a layout template
  POST /pages/<id>/cells               add an empty cell at the end
  POST /pages/<id>/cells/<cid>         update one cell (autosave)
  POST /pages/<id>/cells/<cid>/delete  remove one cell
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Flask,
    abort,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from pydantic import ValidationError
from werkzeug.wrappers import Response

from app import cell_tiling
from app.composer import _hydrate_page
from app.layouts import LAYOUTS, LAYOUTS_BY_SLUG, detect_layout, to_panel_pixels
from app.lineup_cascade import (
    CascadeResult,
    deck_without_page,
    emptied_by,
    remove_page_from_lineups,
)
from app.location_time import is_iana_zone
from app.option_conditions import canonical_value, carried_value
from app.panel import (
    DESIGN_SIZES,
    device_panel,
    fit_cells_to_panel,
    parse_design_size,
    preview_groups_for_page,
    resolve_panel_for_page,
    resolve_settings_panel,
    resolve_test_display,
    strip_overlay_from_options,
    strip_side,
)
from app.plugin_loader import Plugin, PluginRegistry
from app.redirects import local_return_path
from app.state.deck_model import Deck, DeckPage
from app.state.legacy_projections import is_timed_view_deck
from app.state.page_store import Cell, Page, PageStore, Panel, clean_custom_css
from app.state.settings_store import SettingsStore
from app.widget_choices import wants_options
from app.widget_look import editor_look_context
from app.widget_picker import CATEGORIES as WIDGET_CATEGORIES
from app.widget_picker import display_name as widget_display_name
from app.widget_picker import picker_entries as widget_picker_entries

logger = logging.getLogger(__name__)


bp = Blueprint("pages", __name__, url_prefix="/pages")


def _store() -> PageStore:
    return current_app.config["PAGE_STORE"]  # type: ignore[no-any-return]


def _plugins() -> PluginRegistry:
    return current_app.config["PLUGIN_REGISTRY"]  # type: ignore[no-any-return]


def _settings_store() -> SettingsStore:
    return current_app.config["SETTINGS_STORE"]  # type: ignore[no-any-return]


def _devices() -> Any:
    """Device registry (or None if no devices/ dir was loaded). Used by
    resolve_panel_for_page so a page can inherit its device's panel."""
    return current_app.config.get("DEVICE_REGISTRY")


# -- touch Interaction picker data (issue #49) ---------------------------
# The grid editor's per-cell Interaction controls need the same picker
# data the canvas editor uses (all dashboards for "go to page", HA
# services + entities). The canvas editor's equivalents live on the
# composer-gated panels blueprint; these twins are ungated so the grid
# editor works with the canvas editor switched off.


@bp.get("/dashboards.json")
def dashboards_json() -> Response:
    """All saved dashboards as ``{id, name, kind}`` for the "go to page"
    touch-action picker."""
    rows = [
        {"id": p.id, "name": p.name or p.id, "kind": p.layout_kind or "grid"}
        for p in _store().list_active()
    ]
    rows.sort(key=lambda r: str(r["name"]).lower())
    return jsonify({"pages": rows})


@bp.get("/ha-actions.json")
def ha_actions_json() -> Response:
    """Home Assistant services + entities for the HA touch-action form.
    ``{"configured": false}`` when HA isn't set up."""
    from app.ha_actions import fetch_ha_actions

    return jsonify(fetch_ha_actions())


def _clean_device_ids(raw: list[str]) -> list[str]:
    """Keep only known registered-instance ids from the form, deduped in
    order. Drops unknown ids and built-in kinds so a page can't bind to
    something unbindable."""
    registry = _devices()
    if registry is None:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for did in raw:
        device = registry.devices.get(did)
        if device is None or device.kind_of is None or did in seen:
            continue
        seen.add(did)
        out.append(did)
    return out


def _random_page_id(taken: set[str]) -> str:
    """An opaque random id for a new page. Decoupled from the name on
    purpose, the id is a stable storage key + URL + schedule target, so
    it must never change when the user renames. It's hidden from the UI,
    so there's nothing to gain from a readable slug (and a name-derived
    slug just goes stale, e.g. 'untitled_dashboard_2')."""
    while True:
        pid = uuid.uuid4().hex[:12]
        if pid not in taken:
            return pid


_COPY_SUFFIX_RE = re.compile(r"\s+copy(?:\s+\d+)?$")


def _duplicate_name(original: str, taken: set[str]) -> str:
    """Compute the name for a duplicated page: ``"<original> copy"`` when
    the slot's free, else ``"<original> copy 2"``, ``"<original> copy 3"``,
    etc. on collision.

    A trailing ``" copy"`` or ``" copy N"`` is stripped off the source name
    first, so duplicating ``"Home copy"`` lands on ``"Home copy 2"`` rather
    than stacking to ``"Home copy copy"``. Matches the Finder / Google Docs
    convention. Falls back to a random suffix only after a hundred
    collisions (effectively never)."""
    stripped = _COPY_SUFFIX_RE.sub("", original).rstrip()
    base = f"{stripped} copy"
    if base not in taken:
        return base
    for n in range(2, 100):
        candidate = f"{base} {n}"
        if candidate not in taken:
            return candidate
    return f"{base} {uuid.uuid4().hex[:6]}"


def _coerce_float(
    raw: str | None, default: float, *, lo: float | None = None, hi: float | None = None
) -> float:
    if raw is None or raw == "":
        value = default
    else:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def _coerce_int(
    raw: str | None, default: int, *, lo: int | None = None, hi: int | None = None
) -> int:
    if raw is None or raw == "":
        value = default
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def _coerce_cell_option(field: dict[str, Any], raw: str | None, all_form: Any) -> Any:
    ftype = field.get("type", "string")
    if ftype == "boolean":
        return f"opt_{field['name']}" in all_form
    if ftype == "number" or ftype == "slider":
        if raw is None or raw == "":
            return field.get("default")
        try:
            return int(raw)
        except ValueError:
            try:
                return float(raw)
            except ValueError:
                return field.get("default")
    if ftype == "select":
        if raw is None:
            return field.get("default")
        for choice in field.get("choices", []):
            if str(choice.get("value")) == raw:
                return choice["value"]
        # a value an earlier manifest used for one of the choices (its
        # ``aliases``) is written as that choice, so the cell heals on save
        return canonical_value(field, raw)
    if ftype == "multiselect":
        # Persist path: ``all_form`` is a Werkzeug MultiDict (getlist gives
        # every checked box). Preview path: ``all_form`` is a plain dict
        # where the demux already promoted >1 values to a list, but a
        # single check stays a scalar and zero checks is absent. Normalise
        # all three to a clean list of non-empty strings.
        key = f"opt_{field['name']}"
        if hasattr(all_form, "getlist"):
            values: Any = all_form.getlist(key)
        elif isinstance(raw, list):
            values = raw
        elif raw in (None, ""):
            values = []
        else:
            values = [raw]
        return [str(v) for v in values if str(v).strip()]
    if ftype == "color":
        if raw and raw.startswith("#"):
            return raw
        return field.get("default", "")
    if ftype == "location_search":
        # Stored as a JSON-encoded dict in the hidden input. The shape
        # mirrors Open-Meteo's geocoding response:
        #   {name, country, admin1, latitude, longitude, timezone?}
        # Empty / malformed strings fall back to {}, not the manifest
        # default (which is "" by convention; we want a real dict so
        # downstream code can do ``loc.get("latitude")`` without a
        # type check).
        if raw is None or raw == "":
            return {}
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        if not isinstance(parsed, dict):
            return {}
        # Extract just the fields we care about and coerce types, so a
        # malicious / drifted payload can't slide unexpected keys
        # through to the renderer.
        out_loc: dict[str, Any] = {}
        for key in ("name", "country", "admin1"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                out_loc[key] = val.strip()
        # Optional IANA zone from the geocoder (#351). Dropped unless
        # zoneinfo can load it, so junk never reaches the widgets.
        tz_val = parsed.get("timezone")
        if is_iana_zone(tz_val):
            out_loc["timezone"] = str(tz_val).strip()
        import contextlib

        for key in ("latitude", "longitude"):
            val = parsed.get(key)
            if val is None:
                continue
            # missing or malformed coord, just omit it; ``_resolved_options``
            # then falls back to the global location or constants.
            with contextlib.suppress(TypeError, ValueError):
                out_loc[key] = float(val)
        return out_loc
    return raw if raw is not None else ""


def _cell_options_from_form(plugin: Plugin, form: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for opt in plugin.manifest.get("cell_options", []):
        name = str(opt["name"])
        raw = form.get(f"opt_{name}")
        out[name] = _coerce_cell_option(opt, raw, form)
    return out


def _flash_save(ok: bool, message: str) -> Response:
    """Return value for autosave endpoints: JSON for fetch callers, a
    redirect for native form submits (e.g. the status bar toggle, which
    posts natively because it restructures the layout).

    Every caller is a ``/<page_id>/...`` route, so the redirect goes to
    that page's editor rather than wherever ``Referer`` happens to point.
    A missing Referer sent the browser to the dashboard LIST, which is
    what a reverse proxy that strips the header (Home Assistant ingress)
    produces: the toggle saved correctly and then threw the editor away.
    """
    is_xhr = (request.headers.get("X-Requested-With") or "").lower() == "fetch"
    if is_xhr:
        return jsonify({"ok": ok, "message": message})
    flash(message, "ok" if ok else "error")
    page_id = (request.view_args or {}).get("page_id")
    # The dashboards list posts its cadence forms with ``return_to=list``:
    # changing a wake interval there must not throw the user into the editor.
    if request.form.get("return_to") == "list":
        return redirect(url_for("pages.index"))
    if page_id:
        return redirect(url_for("pages.edit", page_id=page_id))
    return redirect(request.referrer or url_for("pages.index"))


# -- helpers for the editor view -----------------------------------


def _new_cell(*, x: int, y: int, w: int, h: int) -> Cell:
    return Cell(id=uuid.uuid4().hex[:8], plugin=None, x=x, y=y, w=w, h=h, options={})


def _status_bar_cell_index(page: Page) -> int | None:
    """Return the index of the auto-managed status bar cell within
    ``page.cells``, or None when the bar is off / the id doesn't
    resolve. Used to tell ``fit_cells_to_panel`` which cell is the
    orientation-fixed top strip (v0.71.1: without this, a page bound
    to a portrait panel rotates the top strip onto the right edge)."""
    if not page.status_bar_enabled or not page.status_bar_cell_id:
        return None
    for i, cell in enumerate(page.cells):
        if cell.id == page.status_bar_cell_id:
            return i
    return None


# v0.71.0: bar height used when auto-inserting the status_bar cell.
# Matches the design handoff's "bar mode: 48 px tall" absolute
# measure; e-ink panels vary in resolution but 48 px reads well on
# every tier-1 panel we support (200 dpi Spectra 6, mono Inky4,
# TRMNL).
STATUS_BAR_HEIGHT_PX = 48
# #639: 48 px is a lot of a small panel (a MagTag or a Badger 2040 W is
# 128 px tall), so the widget's ``bar_height`` option offers shorter
# bars. Tallest first; plugins/tesserae_status/client.js draws from the
# same table, keep the two in step.
STATUS_BAR_HEIGHTS: Final = {"normal": STATUS_BAR_HEIGHT_PX, "compact": 36, "slim": 24}
# #639: a vertical bar, a column down one side, for wide panels. The
# widget's ``bar_width`` option picks from these; widest first, and
# client.js holds the same table. Wide enough for an icon over a short
# value ("14:32", "82%") at each size.
STATUS_BAR_WIDTHS: Final = {"normal": 72, "compact": 56, "slim": 40}
# The bar must leave at least this much for the rest of the cells, down
# the panel for a bar across the top and across it for one down a side.
# The toggle picks the tallest bar that does and refuses when none does;
# a 128 px panel takes the slim bar.
STATUS_BAR_MIN_REMAINING_PX = 100


def _status_bar_height_px(options: Mapping[str, Any] | None) -> int:
    """Content height, in px, of a status bar with these cell options."""
    name = str((options or {}).get("bar_height") or "normal")
    return STATUS_BAR_HEIGHTS.get(name, STATUS_BAR_HEIGHT_PX)


def _status_bar_width_px(options: Mapping[str, Any] | None) -> int:
    """Content width, in px, of a vertical status bar with these options."""
    name = str((options or {}).get("bar_width") or "normal")
    return STATUS_BAR_WIDTHS.get(name, STATUS_BAR_WIDTHS["normal"])


def _status_bar_side(options: Mapping[str, Any] | None) -> str:
    """The edge these cell options ask the bar to sit on: ``"top"`` for
    the horizontal bar, ``"left"`` or ``"right"`` for a vertical one."""
    opts = options or {}
    if str(opts.get("orientation") or "horizontal") != "vertical":
        return "top"
    return "right" if str(opts.get("bar_side") or "left") == "right" else "left"


def _status_bar_thickness_px(options: Mapping[str, Any] | None, side: str) -> int:
    """Content thickness of the bar on ``side``: its height across the
    top, its width down a side."""
    return _status_bar_height_px(options) if side == "top" else _status_bar_width_px(options)


def _status_bar_padding(gap: int) -> int:
    """What the bar cell is grown by so the composer's gap-derived
    padding does not eat into the bar: ``gap // 2`` on the edge at the
    panel wall plus ``gap // 4`` on the edge facing the other cells."""
    return max(0, gap) // 2 + max(0, gap) // 4


def _status_bar_height_for_panel(panel_h: int) -> str | None:
    """The tallest ``bar_height`` choice that leaves the panel
    STATUS_BAR_MIN_REMAINING_PX for its other cells, or None."""
    for name, px in STATUS_BAR_HEIGHTS.items():
        if panel_h >= px + STATUS_BAR_MIN_REMAINING_PX:
            return name
    return None


def _status_bar_width_for_panel(panel_w: int) -> str | None:
    """The ``bar_width`` choice for a panel too short for any bar across
    the top: the slim column, when it leaves the panel
    STATUS_BAR_MIN_REMAINING_PX across for its other cells, or None. A
    panel that short is a small one, so it is not given a wider column
    just because one would fit."""
    if panel_w >= STATUS_BAR_WIDTHS["slim"] + STATUS_BAR_MIN_REMAINING_PX:
        return "slim"
    return None


def _place_status_bar(
    cells: list[Cell], bar_id: str, side: str, thickness: int
) -> list[Cell] | None:
    """Put the auto-managed status bar cell on ``side`` (``"top"``,
    ``"left"`` or ``"right"``) at ``thickness`` px and refit the other
    cells into the band that is left, so the bar's Height, Width,
    Orientation and Side options change the layout and not only the
    drawing (#639).

    ``thickness`` is the stored size, gap-derived padding included. Cell
    edges are scaled, not sizes, so two cells that met on a line still
    meet on one. Returns None when the bar would leave the other cells
    less than STATUS_BAR_MIN_REMAINING_PX; the caller refuses the change.
    """
    bar = next((c for c in cells if c.id == bar_id), None)
    if bar is None:
        return cells
    old_side = strip_side((bar.x, bar.y, bar.w, bar.h))
    old_thickness = bar.h if old_side == "top" else bar.w
    if old_side == side and old_thickness == thickness:
        return cells
    if thickness < 1:
        return None
    others = [c for c in cells if c.id != bar_id]
    design_w = max(c.x + c.w for c in cells)
    design_h = max(c.y + c.h for c in cells)

    def _band(where: str, size: int) -> tuple[int, int, int, int]:
        """(x0, y0, x1, y1) left to the other cells by a bar on ``where``."""
        if where == "top":
            return (0, size, design_w, design_h)
        if where == "left":
            return (size, 0, design_w, design_h)
        return (0, 0, design_w - size, design_h)

    ox0, oy0, ox1, oy1 = _band(old_side, old_thickness)
    nx0, ny0, nx1, ny1 = _band(side, thickness)
    scale_x = scale_y = 1.0
    if others:
        if ox1 <= ox0 or oy1 <= oy0 or nx1 <= nx0 or ny1 <= ny0:
            return None
        takes_more = side != old_side or thickness > old_thickness
        room = (ny1 - ny0) if side == "top" else (nx1 - nx0)
        if takes_more and room < STATUS_BAR_MIN_REMAINING_PX:
            return None
        scale_x = (nx1 - nx0) / (ox1 - ox0)
        scale_y = (ny1 - ny0) / (oy1 - oy0)

    def _edge_x(x: int) -> int:
        return nx0 + round(max(0, x - ox0) * scale_x)

    def _edge_y(y: int) -> int:
        return ny0 + round(max(0, y - oy0) * scale_y)

    out: list[Cell] = []
    for cell in cells:
        if cell.id == bar_id:
            if side == old_side == "top":
                # Height only: the bar keeps the width it was stored with.
                out.append(cell.model_copy(update={"h": thickness}))
            elif side == "top":
                out.append(cell.model_copy(update={"x": 0, "y": 0, "w": design_w, "h": thickness}))
            else:
                left = 0 if side == "left" else design_w - thickness
                out.append(
                    cell.model_copy(update={"x": left, "y": 0, "w": thickness, "h": design_h})
                )
            continue
        left, top = _edge_x(cell.x), _edge_y(cell.y)
        out.append(
            cell.model_copy(
                update={
                    "x": left,
                    "y": top,
                    "w": max(1, _edge_x(cell.x + cell.w) - left),
                    "h": max(1, _edge_y(cell.y + cell.h) - top),
                }
            )
        )
    return out


def _status_bar_resized_for_options(
    page: Page, old_cell: Cell, new_cells: list[Cell]
) -> list[Cell] | None:
    """``new_cells`` with the status bar re-placed when ``old_cell`` is the
    page's auto-managed bar and an option that sizes or places it (Height,
    Width, Orientation, Side) just changed; ``new_cells`` untouched
    otherwise. None when the bar asked for does not fit (see
    ``_place_status_bar``).

    Where the bar is now comes from its stored shape, so a bar whose
    options were changed somewhere that does not re-lay the cells out is
    put right the next time its options are saved here."""
    if not page.status_bar_enabled or old_cell.id != page.status_bar_cell_id:
        return new_cells
    new_cell = next((c for c in new_cells if c.id == old_cell.id), None)
    if new_cell is None or new_cell.plugin != old_cell.plugin:
        return new_cells
    side = _status_bar_side(new_cell.options)
    stored_side = strip_side((old_cell.x, old_cell.y, old_cell.w, old_cell.h))
    if side == stored_side:
        delta = _status_bar_thickness_px(new_cell.options, side) - _status_bar_thickness_px(
            old_cell.options, side
        )
        if delta == 0:
            return new_cells
        # On the stored size, so the gap-derived padding is kept.
        thickness = (old_cell.h if side == "top" else old_cell.w) + delta
    else:
        thickness = _status_bar_thickness_px(new_cell.options, side) + _status_bar_padding(page.gap)
    return _place_status_bar(new_cells, old_cell.id, side, thickness)


def _rescale_cells_below_bar(
    cells: list[Cell], panel_h: int, bar_h: int, direction: str
) -> list[Cell]:
    """Rescale existing cells to make room for (``direction="down"``)
    or reclaim room from (``direction="up"``) the status bar.

    ``direction="down"`` (toggling on): existing cells originally span
    (0, panel_h); after inserting the bar they need to fit in
    (bar_h, panel_h). y_new = bar_h + y_old * scale, h_new = h_old *
    scale, where scale = (panel_h - bar_h) / panel_h.

    ``direction="up"`` (toggling off): reverse. y_new = (y_old - bar_h)
    / scale, h_new = h_old / scale.
    """
    if direction not in ("down", "up"):
        raise ValueError(f"bad direction {direction!r}")
    if panel_h <= 0:
        return cells
    scale = (panel_h - bar_h) / panel_h
    if scale <= 0:
        return cells
    out: list[Cell] = []
    for cell in cells:
        if direction == "down":
            new_y = bar_h + round(cell.y * scale)
            new_h = max(1, round(cell.h * scale))
        else:
            new_y = max(0, round((cell.y - bar_h) / scale))
            new_h = max(1, round(cell.h / scale))
        out.append(cell.model_copy(update={"y": new_y, "h": new_h}))
    return out


def _rescale_cells_beside_bar(cells: list[Cell], panel_w: int, bar_w: int) -> list[Cell]:
    """Squeeze existing cells to the right of a new ``bar_w`` px column on
    the left edge: they span (0, panel_w) and need to fit in (bar_w,
    panel_w). Edges are scaled, so cells that met on a line still do."""
    if panel_w <= 0 or panel_w <= bar_w:
        return cells
    scale = (panel_w - bar_w) / panel_w

    def _edge(x: int) -> int:
        return bar_w + round(x * scale)

    return [
        cell.model_copy(
            update={"x": _edge(cell.x), "w": max(1, _edge(cell.x + cell.w) - _edge(cell.x))}
        )
        for cell in cells
    ]


def _refit_after_status_bar_removal(
    cells: list[Cell], *, panel_w: int, panel_h: int, side: str = "top"
) -> list[Cell]:
    """After removing the auto-managed status bar cell, project the
    remaining cells onto the full panel via ``fit_cells_to_panel`` so
    they absorb the vacated band: the top one, or for a vertical bar
    (``side`` ``"left"`` / ``"right"``) the one down that side.

    Two-step: shift cells up so their min-y sits at 0 (removes the
    top gap left by the bar), then fit-to-panel scales the rest to
    fill the height. Simple reverse-rescale doesn't do this when the
    layout has been edited since enabling (cells resized, moved).
    """
    if not cells:
        return []
    coords = [(c.x, c.y, c.w, c.h) for c in cells]
    if side == "top":
        min_y = min(y for _, y, _, _ in coords)
        shifted = [(x, y - min_y, w, h) for (x, y, w, h) in coords]
    else:
        # A column on the right leaves nothing to shift: the fit below
        # stretches the cells over the band it held.
        min_x = min(x for x, _, _, _ in coords)
        shifted = [(x - min_x, y, w, h) for (x, y, w, h) in coords]
    fitted = fit_cells_to_panel(shifted, panel_w, panel_h)
    return [
        cell.model_copy(update={"x": nx, "y": ny, "w": nw, "h": nh})
        for cell, (nx, ny, nw, nh) in zip(cells, fitted, strict=True)
    ]


def _default_status_bar_options(page_name: str) -> dict[str, Any]:
    """Sensible defaults for the auto-inserted status_bar cell. Match
    the widget's plugin.json default values so the first paint looks
    the same as the design handoff (dark panelBg, bar mode, icon+text
    chips, common ambient stats on).

    v0.72.0: ``check_for_updates`` flipped on by default. Enabling the
    status bar is an implicit opt-in to the update-indicator chip; the
    fetch is rate-limited to once per hour and only paints when the
    latest release is strictly newer than the running build."""
    return {
        "mode": "bar",
        "bar_height": "normal",
        "orientation": "horizontal",
        "bar_side": "left",
        "bar_width": "normal",
        "overlay": False,
        "chipMode": "icon-text",
        "show_identity": True,
        "dashboardName": "",
        "leadingIcon": True,
        "panelBg": "#1B1A16",
        "show_time": True,
        "time_format": "24h",
        "show_temperature": True,
        "show_humidity": True,
        "units": "metric",
        "show_battery": True,
        "show_wifi": True,
        "show_broker": True,
        "broker_label": "HA",
        "check_for_updates": True,
        "show_firmware_updates": True,
    }


def _apply_layout_to_cells(layout_slug: str, page: Page) -> list[Cell]:
    """Build a new cells list by reusing existing cells (plugin + options)
    in order and repositioning them to match the layout's slots. Extra
    slots get unassigned cells; surplus existing cells are dropped.

    When ``page.status_bar_enabled`` is true, the auto-managed status
    bar cell keeps its stored height at the top left, at full panel width
    (or its stored width down its side, at full panel height), and the
    preset's cells are rescaled to fit into the space beside it so
    switching layouts doesn't drop the status bar or shove it into a
    random slot."""
    layout = LAYOUTS_BY_SLUG.get(layout_slug)
    if layout is None:
        raise ValueError(f"unknown layout {layout_slug!r}")
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    bar_cell = None
    reusable = list(page.cells)
    if page.status_bar_enabled and page.status_bar_cell_id:
        bar_cell = next((c for c in page.cells if c.id == page.status_bar_cell_id), None)
        if bar_cell is not None:
            reusable = [c for c in reusable if c.id != bar_cell.id]
    positions = to_panel_pixels(layout, panel.w, panel.h)
    bar_side = "top"
    if bar_cell is not None:
        bar_side = strip_side((bar_cell.x, bar_cell.y, bar_cell.w, bar_cell.h))
    if bar_cell is not None and bar_side == "top":
        # Use the actual strip height, including its gap-derived padding.
        bar_h = bar_cell.h
        remaining = max(1, panel.h - bar_h)
        scale = remaining / panel.h
        positions = [
            (x, bar_h + round(y * scale), w, max(1, round(h * scale))) for (x, y, w, h) in positions
        ]
    elif bar_cell is not None:
        # A vertical bar (#639): the preset fills the band beside it.
        bar_w = min(bar_cell.w, max(1, panel.w - 1))
        scale = max(1, panel.w - bar_w) / panel.w
        x0 = bar_w if bar_side == "left" else 0

        def _edge(x: int) -> int:
            return x0 + round(x * scale)

        positions = [
            (_edge(x), y, max(1, _edge(x + w) - _edge(x)), h) for (x, y, w, h) in positions
        ]
    out: list[Cell] = []
    for i, (x, y, w, h) in enumerate(positions):
        if i < len(reusable):
            existing = reusable[i]
            out.append(existing.model_copy(update={"x": x, "y": y, "w": w, "h": h}))
        else:
            out.append(_new_cell(x=x, y=y, w=w, h=h))
    if bar_cell is not None:
        # Re-anchor the bar to full width if the panel changed, preserving
        # the gap-derived padding in its stored height.
        if bar_side == "top":
            anchored = bar_cell.model_copy(update={"x": 0, "y": 0, "w": panel.w})
        else:
            bar_w = min(bar_cell.w, max(1, panel.w - 1))
            anchored = bar_cell.model_copy(
                update={
                    "x": 0 if bar_side == "left" else panel.w - bar_w,
                    "y": 0,
                    "w": bar_w,
                    "h": panel.h,
                }
            )
        out.insert(0, anchored)
    return out


def _materialize_cell_choices(
    page: Any, plugins: list[Any], shared: dict[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    """Per-cell option specs for the cells whose widget's ``choices`` reads
    the cell's options; every other cell uses its widget's shared specs."""
    by_id = {p.id: p for p in plugins}
    out: dict[str, list[dict[str, Any]]] = {}
    for cell in getattr(page, "cells", None) or []:
        plugin = by_id.get(cell.plugin) if cell.plugin else None
        if plugin is None or plugin.id not in shared or not wants_options(plugin):
            continue
        out[cell.id] = _materialize_cell_options([plugin], cell.options or {}).get(plugin.id, [])
    return out


def _materialize_cell_options(
    plugins: list[Any], options: Mapping[str, Any] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """For each widget plugin, return its cell_options spec with any
    ``choices_from`` fields swapped to concrete ``choices`` lists by
    calling the plugin's ``choices(name)`` function.

    ``options`` is one cell's option values, handed to a provider whose
    ``choices`` takes an ``options`` keyword (``choices(name, options=...)``),
    so its rows can depend on the cell (a choice that can't work for the
    printer picked above it, say). Choices are computed when fields render.

    Plugins that don't expose ``choices`` (or that raise) get an empty
    list, the editor will render an empty dropdown rather than break.

    Exception: ``SecretBoxError`` (the plugin's settings include a
    secret-marked field that can't be decrypted with the current
    SecretBox key) gets a single sentinel choice with a label
    explaining the user needs to re-enter the secret. The bare
    empty-list fallback silently rendered an empty picker which was
    impossible to diagnose from the UI, see issue #29."""
    from app.secret_box import SecretBoxError
    from app.widget_choices import choice_rows, guidance_note
    from app.widget_options import localized_option_specs

    out: dict[str, list[dict[str, Any]]] = {}
    for plugin in plugins:
        specs = localized_option_specs(plugin, "cell_options")
        resolver = getattr(plugin.server_module, "choices", None) if plugin.server_module else None
        materialized: list[dict[str, Any]] = []
        plugin_label = str(plugin.manifest.get("name") or plugin.id)
        for opt in specs:
            spec = dict(opt)
            source = spec.pop("choices_from", None)
            if source and callable(resolver):
                try:
                    spec["choices"] = choice_rows(plugin, opt, options)
                except SecretBoxError:
                    logger.warning(
                        "plugin %s: choices(%r) hit SecretBoxError, the stored "
                        "secret can't be decrypted with the current key; "
                        "surfacing a re-enter sentinel",
                        plugin.id,
                        source,
                    )
                    spec["choices"] = [
                        {
                            "value": "",
                            "label": (
                                f"Stored secret for {plugin_label} can't be "
                                "decrypted, re-enter it under Settings → "
                                f"Widgets → {plugin_label}"
                            ),
                        }
                    ]
                except Exception:
                    logger.exception(
                        "plugin %s: choices(%r) raised; rendering as empty", plugin.id, source
                    )
                    spec["choices"] = []
            # One blank row with a label is the provider saying why it can't
            # list anything (Home Assistant not set up, a secret to re-enter).
            # The v2 editor shows that once above the options.
            note = guidance_note(spec.get("choices")) if source else None
            if note:
                spec["choices_note"] = note
            materialized.append(spec)
        out[plugin.id] = materialized
    return out


def _ensure_cells_fit_panel(page: Page, panel: Any) -> Page:
    """If the saved cell coords genuinely don't fit the current panel,
    auto-rotate and rescale them to the new panel, persist, and return
    the updated page.

    "Don't fit" means:

    * Orientation flip — the design was laid out in landscape but the
      current panel is portrait (or vice-versa). A 90° rotation is
      required for the coords to make geometric sense.
    * Any cell overflows the panel — ``x + w > panel.w`` or
      ``y + h > panel.h``. Without a rescale those cells would render
      with clipped edges.

    Just changing panel dimensions (e.g. binding a second device with
    a different aspect ratio in the same orientation) used to
    non-uniformly rescale every cell here, and the round-trip through
    that scaling destroys edge alignment — adjacent cells gain gaps
    or overlap, the layout editor's edge-detection loses the handles,
    and the layout has to be rebuilt by hand. With this branch the
    canonical saved coords stay intact; render-time scaling via
    ``fit_cells_to_panel`` still runs on push, and the user can
    manually call POST /<page>/refit if they actually want the saved
    coords rescaled to a new panel.
    """
    if not page.cells:
        return page
    coords = [(c.x, c.y, c.w, c.h) for c in page.cells]
    design_w = max(x + w for x, y, w, h in coords)
    design_h = max(y + h for x, y, w, h in coords)
    in_bounds = all(x + w <= panel.w and y + h <= panel.h for x, y, w, h in coords)
    orientation_changed = (design_w >= design_h) != (panel.w >= panel.h)
    if in_bounds and not orientation_changed:
        return page
    top_strip_index = _status_bar_cell_index(page)
    fitted = fit_cells_to_panel(coords, panel.w, panel.h, top_strip_index=top_strip_index)
    if fitted == coords:
        return page
    new_cells = [
        cell.model_copy(update={"x": nx, "y": ny, "w": nw, "h": nh})
        for cell, (nx, ny, nw, nh) in zip(page.cells, fitted, strict=True)
    ]
    updated = page.model_copy(update={"cells": new_cells})
    _store().save(updated)
    return updated


def _editor_context(page: Page) -> dict[str, Any]:
    """Shared context for the editor."""
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    page = _ensure_cells_fit_panel(page, panel)
    bar_index = _status_bar_cell_index(page)
    # The preset is matched against the band the status bar leaves: under
    # a bar across the top, beside one down a side (#639).
    strip_dx = strip_dy = 0
    band_w, band_h = panel.w, panel.h
    status_bar_overlay = False
    if bar_index is not None:
        bar = page.cells[bar_index]
        status_bar_overlay = strip_overlay_from_options(bar.options)
        bar_side = strip_side((bar.x, bar.y, bar.w, bar.h))
        if bar_side == "top":
            strip_dy = bar.h
            band_h = panel.h - bar.h
        else:
            strip_dx = bar.w if bar_side == "left" else 0
            band_w = panel.w - bar.w
    panel_cells = [
        (c.x - strip_dx, c.y - strip_dy, c.w, c.h)
        for i, c in enumerate(page.cells)
        if i != bar_index
    ]
    active_layout = (
        detect_layout(panel_cells, band_w, band_h) if band_w > 0 and band_h > 0 else None
    )
    widgets = sorted(_plugins().widgets(), key=lambda p: p.name.lower())
    picker_widgets = widget_picker_entries(widgets)
    test_display = resolve_test_display(page, _settings_store())
    plugins = _plugins()

    # Cells in a JSON-safe shape for the interactive layout editor JS.
    layout_editor_cells = [
        {"id": c.id, "x": c.x, "y": c.y, "w": c.w, "h": c.h, "plugin": c.plugin} for c in page.cells
    ]

    # Device picker options. Only user-registered instances qualify -
    # binding a page to a built-in kind is ambiguous (the kind is a
    # template, not a physical display) and instances are also the
    # only thing the user explicitly created in Settings → Devices.
    # Anything without a panel block is skipped (the editor wouldn't
    # know what size to render at).
    device_registry = _devices()
    selected = set(page.device_ids)
    device_options: list[dict[str, Any]] = []
    if device_registry is not None:
        for dev in sorted(device_registry.devices.values(), key=lambda d: d.name.lower()):
            if dev.kind_of is None:
                continue  # built-in kind, not a bindable target
            if dev.panel is None:
                continue
            device_options.append(
                {
                    "id": dev.id,
                    "name": dev.name,
                    "icon": dev.icon,
                    # display_name collapses the auto "Kind (id)" default
                    # to just the id; dims stay so same-panel instances
                    # remain tellable apart.
                    "label": dev.display_name,
                    "dims": f"{dev.panel['w']}×{dev.panel['h']}",
                    "w": int(dev.panel["w"]),
                    "h": int(dev.panel["h"]),
                    "checked": dev.id in selected,
                }
            )

    # One preview per distinct aspect ratio among the selected devices
    # (or a single virtual-panel preview when none are selected). Each
    # carries its own dims so the preview iframe renders at that aspect
    # and the layout grid scales correctly.
    preview_groups = [
        {**g, "scale": _preview_scale(g["w"], g["h"])}
        for g in preview_groups_for_page(page, device_registry, _settings_store())
    ]

    # Theme picker options come from the central registry so the page
    # editor's "Theme" dropdown stays in lockstep with what's actually
    # available (bundled + later, user-saved). Previously hardcoded
    # twice in the template, once for the page-level picker and once
    # for the per-cell override, which drifted on every theme add.
    from app.state.theme_registry import build_registry, picker_options

    # Pull user-saved themes (data/themes/user.json) and any community
    # themes installed via the marketplace into the registry so the
    # editor's picker lists them alongside the bundled themes. Without
    # this the picker silently drops every non-bundled theme even
    # though the cascade is loading their CSS.
    user_themes_store = current_app.config.get("USER_THEMES_STORE")
    user_themes = (
        [t.to_registry_theme() for t in user_themes_store.list_all()]
        if user_themes_store is not None
        else None
    )
    community_themes_store = current_app.config.get("COMMUNITY_THEMES_STORE")
    community_themes = (
        [t.to_registry_theme() for t in community_themes_store.list_all()]
        if community_themes_store is not None
        else None
    )
    # Honour the per-user "hide this theme from the picker" list
    # (settings.app.disabled_theme_ids). Themes the user opted out of
    # disappear from BOTH the page-level select and the per-cell
    # override picker. The cascade still loads every CSS block, so
    # pages already bound to a disabled theme keep rendering — only
    # the pickers narrow.
    disabled_ids_raw = _settings_store().get_section("app").get("disabled_theme_ids") or []
    disabled_ids = (
        {str(x) for x in disabled_ids_raw if isinstance(x, str)}
        if isinstance(disabled_ids_raw, list)
        else set()
    )
    theme_options = picker_options(
        build_registry(user_themes=user_themes, community_themes=community_themes),
        disabled_ids=disabled_ids,
    )

    # Schedules pinned to this page. The editor renders them in a card
    # under the live preview so you can see (and create) what fires
    # this dashboard without leaving the composer. The full schedules
    # page stays the canonical edit / day-mask / smart-sync surface.
    schedule_store = current_app.config.get("SCHEDULE_STORE")
    schedules_for_page = (
        [s for s in schedule_store.all() if s.page_id == page.id]
        if schedule_store is not None
        else []
    )

    # The schedule dialog (#280) hosts the same form as the Lineups page,
    # so it needs every dashboard for the picker and the bindable display
    # instances for the display picker.
    schedule_pages = sorted(_store().list_active(), key=lambda p: p.name.lower())
    schedule_devices = (
        [d for d in device_registry.all() if d.kind_of is not None]
        if device_registry is not None
        else []
    )

    is_new = request.args.get("new") == "1"
    real_ids = {d["id"] for d in device_options}
    first_display = next((did for did in page.device_ids if did in real_ids), None)
    lineup_return = url_for(
        "pages.edit",
        page_id=page.id,
        new="1" if is_new else None,
        _anchor="lineup" if is_new else "schedules",
    )
    lineup_args: dict[str, Any] = {"return": lineup_return}
    cell_options = _materialize_cell_options(widgets)

    from app.settings.index_routes import palette_label

    return {
        "page": page,
        **editor_look_context(page, widgets),
        "editor_version": _editor_version(),
        "is_new": is_new,
        "lineups_return_url": lineup_return,
        "new_lineup_url": url_for(
            "decks.editor", display=first_display, page_id=page.id, **lineup_args
        ),
        "test_display": {"w": test_display.w, "h": test_display.h},
        "test_display_gamut": page.test_display_gamut or "",
        "test_display_types": [
            {"value": g, "label": palette_label(g)}
            for g in (
                "rgb24",
                "waveshare_e6",
                "inky_7colour",
                "bwry_4",
                "bwr_3",
                "bwy_3",
                "gray_4",
                "gray_8",
                "gray_16",
                "mono",
                "kaleido3",
            )
        ],
        "panel_preview_groups": preview_groups_for_page(
            page, device_registry, _settings_store(), per_device=True
        ),
        "test_display_presets": [[800, 480], [480, 800], [1200, 825], [1920, 1080]],
        "lineups": _editor_lineups(page),
        # The delete button names the lineups it would leave, in one confirm.
        "page_lineups": lineups_using(page.id),
        "page_emptied_lineups": would_delete_lineups([page.id]),
        "panel": panel,
        "plugins": widgets,
        "widget_picker": {
            "categories": [{"id": c, "label": label} for c, label in WIDGET_CATEGORIES],
            "widgets": picker_widgets,
        },
        "widget_catalog": {
            "categories": [
                {
                    "key": c,
                    "label": label,
                    "count": sum(w["category"] == c for w in picker_widgets),
                }
                for c, label in WIDGET_CATEGORIES
            ],
            "widgets": [
                {
                    "key": w["id"],
                    "name": w["item"],
                    "family": w["family"],
                    "icon": w["icon"],
                    "description": w["desc"],
                    "category": w["category"],
                }
                for w in picker_widgets
            ],
        },
        "widget_names": {w.id: widget_display_name(w.name, w.id) for w in widgets},
        "plugin_cell_options": cell_options,
        "cell_option_specs": _materialize_cell_choices(page, widgets, cell_options),
        "fonts": sorted(plugins.fonts.values(), key=lambda f: f.name.lower()),
        "layouts": LAYOUTS,
        "active_layout": active_layout.slug if active_layout else None,
        "preview_scale": _preview_scale(panel.w, panel.h),
        "preview_groups": preview_groups,
        "layout_editor_cells": layout_editor_cells,
        "status_bar_overlay": status_bar_overlay,
        "device_options": device_options,
        "theme_options": theme_options,
        "schedules_for_page": schedules_for_page,
        "schedule_pages": schedule_pages,
        "schedule_devices": schedule_devices,
        # The side panel's Rules tab, once static/pages/editor_v2/rules.js ships.
        "ev2_rules_js": bool(current_app.static_folder)
        and Path(str(current_app.static_folder), "pages", "editor_v2", "rules.js").is_file(),
    }


def _preview_scale(panel_w: int, panel_h: int = 0) -> float:
    """Pick a scale that fits both axes inside a roughly 720x720 box so
    portrait panels don't blow the editor column out vertically."""
    target = 720.0
    sw = target / panel_w if panel_w > target else 1.0
    sh = target / panel_h if panel_h and panel_h > target else 1.0
    return min(sw, sh)


def _lineup_displays(deck: Deck) -> list[str]:
    from app.deck_routes import _deck_displays

    return _deck_displays(deck, {p.id: list(p.device_ids) for p in _store().list()})


def _editor_lineups(page: Page) -> list[dict[str, Any]]:
    """Joined and available lineups, including this dashboard's schedules."""
    from app.deck_routes import _lineup_input, _time_cycle
    from app.lineup_binding import display_label
    from app.lineups_view import days_label, dur_short, using_time_cycle, window_label

    store = current_app.config.get("DECK_STORE")
    if store is None:
        return []
    rows = []
    for deck in store.all():
        device_ids = _lineup_displays(deck)
        schedule = is_timed_view_deck(deck) and len(deck.pages) == 1
        try:
            with using_time_cycle(_time_cycle()):
                when = window_label(_lineup_input(deck, with_urls=False))
                if deck.advance != "manual":
                    cadence = (
                        f"every {dur_short(deck.advance_interval_minutes)} · "
                        if deck.advance_trigger == "interval"
                        else ""
                    )
                    when = f"{days_label(deck.advance_days_of_week)} {cadence}{when}"
        except Exception:
            # This list is in both editors' context: one lineup whose times
            # can't be worded must not take the dashboard's editor down.
            logger.exception("editor: could not describe lineup %s", deck.id)
            when = ""
        rows.append(
            {
                "id": deck.id,
                "name": deck.name,
                "device_ids": device_ids,
                "device_names": [display_label(did) for did in device_ids],
                "same_display": set(device_ids) <= set(page.device_ids),
                "joined": page.id in deck.page_ids,
                "is_schedule": schedule,
                "when": when,
                "enabled": deck.enabled,
                "edit_url": url_for("decks.editor", deck_id=deck.id),
                "schedule_dialog": (
                    f"schedule-dialog-{deck.id}" if schedule and page.id in deck.page_ids else ""
                ),
                "deletes_on_leave": set(deck.page_ids) == {page.id},
            }
        )
    return rows


# -- page-level routes --------------------------------------------


def _group_pages_for_index(pages: list[Page], devices: Any) -> list[tuple[Any, list[Page]]]:
    """Bucket pages under every bound (still-existing) device for the
    Dashboards list. A page bound to N live devices appears in N groups,
    once under each device's section head. Returns ordered ``(device_or_None,
    pages)`` tuples: bound device groups sorted by ``display_name``
    (case-insensitive), then an "Unbound" group at the end when there
    are unbound pages. Pages within each group are alphabetical by name
    (case-insensitive, tie-break on id for stability). Empty groups are
    dropped, so a device with zero bound pages never renders a section
    head.

    Pre-v0.69.6 (issue #52 item 1): a page went to its FIRST live device
    only, so a dashboard bound to "living-room" + "kitchen" appeared
    once under whichever sorted first and never surfaced from the other
    device's section. The current shape mirrors the behaviour the user
    expects: each device's section head owns every dashboard pushed to
    it, with no hidden "primary" concept.

    Half-deleted bindings (``device_ids=["gone", "kitchen"]``) still
    resolve down to the live subset; a page with no live bindings at
    all goes to Unbound.

    Pulled out of ``index()`` so unit tests can hit the grouping logic
    without standing up a full Flask app + Page store."""
    bound: dict[str, tuple[Any, list[Page]]] = {}
    unbound: list[Page] = []
    for page in pages:
        matched: list[Any] = []
        if devices is not None:
            # Deduped: a binding is a set of devices even though it's
            # stored as a list, and a repeated id listed the dashboard
            # twice under the same section head (#229). The Page model
            # collapses repeats on load, so this only catches a binding
            # assigned in-process since.
            for did in dict.fromkeys(page.device_ids):
                candidate = devices.devices.get(did)
                if candidate is not None:
                    matched.append(candidate)
        if not matched:
            unbound.append(page)
            continue
        for device in matched:
            slot = bound.setdefault(device.id, (device, []))
            slot[1].append(page)

    def page_sort_key(p: Page) -> tuple[str, str]:
        return (p.name.casefold(), p.id)

    out: list[tuple[Any, list[Page]]] = []
    for _device_id, (device, pages_in_group) in sorted(
        bound.items(), key=lambda kv: (kv[1][0].display_name.casefold(), kv[0])
    ):
        pages_in_group.sort(key=page_sort_key)
        out.append((device, pages_in_group))
    if unbound:
        unbound.sort(key=page_sort_key)
        out.append((None, unbound))
    return out


def _flat_pages_for_index(pages: list[Page]) -> list[Page]:
    """Every dashboard exactly once, alphabetical by name (case-insensitive,
    tie-break on id), for the Dashboards list's "All" view. Where
    ``_group_pages_for_index`` repeats a dashboard under each display it is
    bound to, this ignores bindings altogether; the row's chips name them."""
    return sorted(pages, key=lambda p: (p.name.casefold(), p.id))


# The Dashboards list's grouping choice outlives the page: ?view= picks it and
# is remembered in this cookie, so a plain /pages comes back the way it was
# left, with no flash since the server renders it.
_DASH_VIEW_COOKIE = "tesserae_dashboards_view"
_DASH_VIEWS = ("groups", "all")


def _dashboards_view() -> tuple[str, bool]:
    """``(view, from_query)``: "groups" (one section per display, today's
    layout and the default) or "all" (one flat list). An explicit ``?view=``
    wins over the remembered cookie; anything unrecognised is ignored."""
    asked = request.args.get("view")
    if asked in _DASH_VIEWS:
        return asked, True
    remembered = request.cookies.get(_DASH_VIEW_COOKIE)
    return (remembered if remembered in _DASH_VIEWS else "groups"), False


def _humanise_age(seconds: float) -> str:
    """Compact relative-time formatter for the dashboards list. Same
    flavour as the device-card freshness text: "2 min ago",
    "yesterday", "3 days ago"."""
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds / 60)} min ago"
    if seconds < 86400:
        hrs = int(seconds / 3600)
        return f"{hrs} hour{'' if hrs == 1 else 's'} ago"
    if seconds < 172_800:
        return "yesterday"
    if seconds < 30 * 86400:
        return f"{int(seconds / 86400)} days ago"
    if seconds < 365 * 86400:
        return f"{int(seconds / (30 * 86400))} months ago"
    return f"{int(seconds / (365 * 86400))} years ago"


def _lineups_by_page() -> dict[str, list[str]]:
    """Lineup names keyed by every page id they reference: members and the
    advance fallback. Timer lineups (the migrated schedules and rotations)
    count too, since they push their pages just the same. An archived
    dashboard would be a member a lineup can no longer offer, so Archive is
    refused for anything listed here; Delete warns first and, once approved,
    takes the page out of these lineups."""
    deck_store = current_app.config.get("DECK_STORE")
    if deck_store is None:
        return {}
    try:
        decks = deck_store.all()
    except Exception:
        current_app.logger.exception("deck store: listing lineups for the archive guard failed")
        return {}
    out: dict[str, list[str]] = {}
    for deck in decks:
        referenced = list(deck.page_ids)
        fallback = getattr(deck, "advance_fallback_page_id", None)
        if fallback:
            referenced.append(fallback)
        for pid in dict.fromkeys(referenced):
            names = out.setdefault(pid, [])
            if deck.name not in names:
                names.append(deck.name)
    return out


def _shown_by_device() -> dict[str, str]:
    """The dashboard each display is showing right now, keyed by device id.
    Same resolution as the Lineups screen (nav record, then the last served
    render). Empty when it cannot be worked out; the list then reads idle."""
    try:
        from app.deck_routes import _live_map

        live = _live_map()
    except Exception:
        current_app.logger.exception("dashboards list: resolving what each panel shows failed")
        return {}
    return {device_id: page_id for device_id, (_deck_id, page_id) in live.items() if page_id}


def _pages_on_glass(devices: Any, shown: dict[str, str] | None = None) -> dict[str, list[str]]:
    """Display names keyed by the dashboard each display is showing right
    now, for the Dashboards list's live dot and "On the panel" state."""
    if shown is None:
        shown = _shown_by_device()
    out: dict[str, list[str]] = {}
    for device_id, page_id in shown.items():
        device = devices.devices.get(device_id) if devices is not None else None
        name = device.display_name if device is not None else device_id
        out.setdefault(page_id, []).append(name)
    return out


def _device_health(device_id: str) -> str:
    """ok / warn / stale / unknown from the last heartbeat, the same
    freshness bands as the Devices table's status dot."""
    try:
        from app.settings._shared import device_status, health_for_age

        cache = device_status().get(device_id)
    except Exception:
        return "unknown"
    if not cache:
        return "unknown"
    age = max(0.0, time.time() - float(cache.get("received_at", 0) or 0))
    return health_for_age(device_id, age)


def _display_shots(
    device: Any, panel: Any, group: list[Page], devices: Any
) -> dict[str, dict[str, Any]]:
    """The dashboards in ``device``'s group that are shared by displays of
    different shapes, as this display shows them: its own ratio and the picture
    last sent to it (else a preview drawn at its panel size). Lineups use the
    same per-display pictures (``lineup_thumbs.display_thumbs``)."""
    if panel is None or panel.w <= 0 or panel.h <= 0:
        return {}
    from app.composer import clamp_screenshot_dim
    from app.lineup_thumbs import display_thumbs, shapes_differ

    mine = [p for p in group if shapes_differ(p, devices)]
    if not mine:
        return {}
    thumbs = display_thumbs(
        device.id, (clamp_screenshot_dim(panel.w), clamp_screenshot_dim(panel.h)), mine
    )
    return {pid: {"url": url, "w": panel.w, "h": panel.h} for pid, (url, _digest) in thumbs.items()}


@bp.get("")
def index() -> Response:
    tab = "archived" if request.args.get("tab") == "archived" else "active"
    view, remember_view = _dashboards_view()
    all_pages = _store().list()
    archived_count = sum(1 for p in all_pages if p.archived)
    active_count = len(all_pages) - archived_count
    pages = [p for p in all_pages if p.archived == (tab == "archived")]
    devices = _devices()
    settings = _settings_store()
    # Resolve each page's panel so the list can show its size (a page
    # bound to a device inherits that device's panel; otherwise the
    # virtual panel from settings).
    page_dims = {p.id: resolve_panel_for_page(p, devices, settings) for p in pages}

    def _device_names(page: Page) -> list[str]:
        """Friendly display names of the devices a page targets (skipping
        any that no longer exist). Empty = unbound / virtual panel."""
        if devices is None:
            return []
        names: list[str] = []
        for did in dict.fromkeys(page.device_ids):
            device = devices.devices.get(did)
            if device is not None:
                names.append(device.display_name)
        return names

    page_devices = {p.id: _device_names(p) for p in pages}
    page_groups = _group_pages_for_index(pages, devices)
    # The list is one table now: each dashboard once, in the order the
    # per-display groups used to give (first display's group first, then
    # alphabetical, unbound last). The groups still feed the Panel filter.
    rows: list[Page] = []
    seen_rows: set[str] = set()
    for _device, group in page_groups:
        for page in group:
            if page.id not in seen_rows:
                seen_rows.add(page.id)
                rows.append(page)
    if view == "all":
        rows = _flat_pages_for_index(pages)
    panel_filters = [(d.id, d.display_name) for d, _group in page_groups if d is not None]
    page_device_ids: dict[str, list[str]] = {}
    for page in pages:
        page_device_ids[page.id] = [
            did
            for did in dict.fromkeys(page.device_ids)
            if devices is not None and devices.devices.get(did) is not None
        ]
    shown = _shown_by_device()
    page_live = _pages_on_glass(devices, shown)
    page_live_ids: dict[str, list[str]] = {}
    for device_id, page_id in shown.items():
        page_live_ids.setdefault(page_id, []).append(device_id)
    names_by_id = {p.id: p.name for p in all_pages}
    # Control panels (native screens, an experiment): the screens one can be
    # made for, offered on the create form, and the ones that have one, listed
    # under their display.
    from app import native_routes

    native_devices: list[dict[str, str]] = []
    native_panels: dict[str, list[dict[str, Any]]] = {}
    if tab == "active" and devices is not None and native_routes.is_on():
        for d in sorted(devices.all(), key=lambda d: d.display_name.lower()):
            if d.kind_of is None:
                continue
            if native_routes.can_draw(d):
                native_devices.append({"id": d.id, "name": d.display_name})
            panel_rows = native_routes.panels_of(d)
            if panel_rows:
                native_panels[d.id] = panel_rows
    # One group per display the list's dashboards are bound to (a dashboard
    # bound to several shows under each), then "Not on a panel".
    dash_groups: list[dict[str, Any]] = []
    if view == "all":
        # One headless group: every dashboard once, its displays shown as chips.
        dash_groups.append(
            {"key": "all", "device": None, "name": "All dashboards", "flat": True, "pages": rows}
        )
    # A display with a control panel has a group even with no dashboard on it.
    grouped = {d.id for d, _group in page_groups if d is not None}
    panel_only: list[tuple[Any, list[Page]]] = [
        (d, [])
        for d in (sorted(devices.all(), key=lambda d: d.display_name.lower()) if devices else [])
        if d.id in native_panels and d.id not in grouped
    ]
    bound_groups = [g for g in page_groups if g[0] is not None] + panel_only
    bound_groups.sort(key=lambda g: g[0].display_name.lower())
    unbound_groups = [g for g in page_groups if g[0] is None]
    for device, group in [] if view == "all" else bound_groups + unbound_groups:
        if device is None:
            dash_groups.append(
                {"key": "-", "device": None, "name": "Not on a panel", "pages": group}
            )
            continue
        try:
            panel = device_panel(device)
        except (KeyError, TypeError, ValueError):
            panel = None
        showing = shown.get(device.id)
        dash_groups.append(
            {
                "key": device.id,
                "device": device,
                "name": device.display_name,
                "health": _device_health(device.id),
                "size": f"{panel.w}×{panel.h}" if panel is not None else "",
                "panel_w": panel.w if panel is not None else 0,
                "panel_h": panel.h if panel is not None else 0,
                "shots": _display_shots(device, panel, group, devices),
                "showing": names_by_id.get(showing, showing) if showing else "",
                "url": url_for("auth.device_page", instance_id=device.id),
                "pages": group,
                "natives": native_panels.get(device.id) or [],
                "timetable": native_routes.timetable_of(device)
                if device.id in native_panels
                else [],
            }
        )
    # "Last pushed" per page for the redesigned Dashboards list. One
    # SQL roundtrip aggregates MAX(timestamp) per target across every
    # successful push row; targets with no row are absent (and
    # surface as "never" in the template).
    event_log = current_app.config.get("EVENT_LOG")
    page_last_pushed: dict[str, float] = {}
    if event_log is not None:
        try:
            page_last_pushed = event_log.last_event_by_target(
                type="push", targets=[p.id for p in pages]
            )
        except Exception:
            current_app.logger.exception(
                "event_log: last_event_by_target failed; rendering without last_pushed"
            )
    page_last_pushed_rel = {
        pid: _humanise_age(time.time() - ts) for pid, ts in page_last_pushed.items()
    }
    from app import experiments
    from app.composer import page_preview_token, preview_dims

    # Content token per page, so the hover preview's <img> URL changes only
    # when the dashboard changes (and otherwise reuses the cached render).
    page_preview_tokens = {
        p.id: page_preview_token(p, preview_dims(p, devices, settings)) for p in pages
    }

    lineup_members = _lineup_members() if tab == "active" else []
    from app import dashboard_wake, wake_interval_migration

    page_displays = dashboard_wake.bound_displays(pages, devices)
    html = render_template(
        "pages_list.html",
        page_displays=page_displays,
        page_wake={pid: dashboard_wake.wake_summary(rows_) for pid, rows_ in page_displays.items()},
        wake_interval_notice=wake_interval_migration.notice(current_app),
        view=view,
        pages=pages,
        tab=tab,
        active_count=active_count,
        archived_count=archived_count,
        page_lineups=_lineups_by_page() if tab == "active" else {},
        lineup_members=lineup_members,
        page_emptied={
            pid: [m["name"] for m in lineup_members if m["pages"] and set(m["pages"]) == {pid}]
            for pid in {p for m in lineup_members for p in m["pages"]}
        },
        page_dims=page_dims,
        page_devices=page_devices,
        page_groups=page_groups,
        rows=rows,
        panel_filters=panel_filters,
        page_device_ids=page_device_ids,
        page_live=page_live,
        page_last_pushed_rel=page_last_pushed_rel,
        page_last_pushed=page_last_pushed,
        page_live_ids=page_live_ids,
        dash_groups=dash_groups,
        native_devices=native_devices,
        # With no dashboard at all, a control panel still gives the list a row.
        control_panels_listed=bool(native_panels) and view != "all",
        page_preview_tokens=page_preview_tokens,
        composer_enabled=experiments.is_enabled("composer"),
        # No panel registered yet: the create form asks what the dashboard is for.
        has_panels=any(d.kind_of is not None for d in devices.all()) if devices else False,
        design_sizes=DESIGN_SIZES,
    )
    response = current_app.response_class(html)
    if remember_view:
        response.set_cookie(_DASH_VIEW_COOKIE, view, max_age=365 * 86400, samesite="Lax")
    return response


@bp.get("/new")
def new() -> Response:
    """Open the creation form; a navigation must never create a dashboard."""
    return redirect(url_for("pages.index", create=1))


@bp.post("/new")
def create() -> Response:
    """Create a saved dashboard and drop the user into the editor.

    The id is auto-generated from the name (slug + numeric suffix on
    collision); the user never sees it as a form input. The form is
    optional, if no fields are POSTed (e.g. the "New dashboard" button
    in the nav) we seed an "Untitled" 1-cell dashboard so the editor is
    the only place the user has to think.

    Panel dims come from app settings, pages aren't panel-specific."""
    form = request.form
    # A control panel (native screen, an experiment) is not a dashboard: it
    # belongs to one screen, which draws it itself. A screen can have several;
    # choosing it here makes another, under the name typed, and opens it.
    if (form.get("layout_kind") or "").strip() == "native":
        from app import native_routes

        registry = _devices()
        device = registry.get(form.get("native_device") or "") if registry is not None else None
        if native_routes.is_on() and device is not None and native_routes.can_draw(device):
            panel_id = native_routes.add_panel(device, form.get("name"))
            return redirect(url_for("native_admin.editor", device_id=device.id, panel=panel_id))
        flash("Pick a screen that can draw a control panel.", "error")
        return redirect(url_for("pages.index", create=1))
    name = (form.get("name") or "").strip() or "Untitled dashboard"
    # Chosen on the create form when the install has no panel yet: the size to
    # design at until the dashboard is bound to a device.
    design = parse_design_size(form.get("design_size"))

    taken = {p.id for p in _store().list()}
    page_id = _random_page_id(taken)

    # Freeform (canvas) dashboards skip the grid layout entirely and drop the
    # user into the canvas editor. Gated by the composer switch so an install
    # that turned the canvas editor off can't create one.
    from app import experiments

    if (form.get("layout_kind") or "grid").strip() == "canvas" and experiments.is_enabled(
        "composer"
    ):
        from app.state.panel_store import CanvasLayout

        page = Page(
            id=page_id,
            name=name,
            layout_kind="canvas",
            theme=(form.get("theme") or "light"),
            style=(form.get("style") or "standard"),
            font=(form.get("font") or None),
            custom_css=(form.get("custom_css") or ""),
            canvas=CanvasLayout(w=design[0], h=design[1]) if design else CanvasLayout(),
        )
        _store().save(page)
        return redirect(url_for("panels.editor", canvas_id=page.id))

    # Panel dims come from app settings; the new page inherits them, unless a
    # size was chosen for it, which it then keeps as its own panel.
    panel = resolve_settings_panel(_settings_store())
    own_panel = Panel(w=design[0], h=design[1], gamut=panel.gamut) if design else None
    if own_panel is not None:
        panel = own_panel
    layout_slug = (form.get("layout") or "1_cell").strip()
    layout = LAYOUTS_BY_SLUG.get(layout_slug, LAYOUTS_BY_SLUG["1_cell"])
    initial_cells = [
        _new_cell(x=x, y=y, w=w, h=h) for x, y, w, h in to_panel_pixels(layout, panel.w, panel.h)
    ]

    try:
        page = Page(
            id=page_id,
            name=name,
            # panel left None on purpose, derived from settings at render
            # time so changing the panel in settings updates every page;
            # set only when a size was chosen for this dashboard.
            panel=own_panel,
            test_display_w=design[0] if design else None,
            test_display_h=design[1] if design else None,
            cells=initial_cells,
            font=(form.get("font") or None),
            theme=(form.get("theme") or "light"),
            style=(form.get("style") or "standard"),
            gap=_coerce_int(form.get("gap"), 0, lo=0),
            corner_radius=_coerce_int(form.get("corner_radius"), 0, lo=0),
            bleed_color=(form.get("bleed_color") or ""),
            custom_css=(form.get("custom_css") or ""),
        )
    except ValidationError as exc:
        flash(f"Could not create dashboard: {exc.errors()[0]['msg']}", "error")
        return redirect(url_for("pages.index"))

    _store().save(page)
    return redirect(url_for("pages.edit", page_id=page.id, new=1))


def _editor_version() -> str:
    return (
        "classic"
        if _settings_store().get_section("ui").get("dashboard_editor") == "classic"
        else "new"
    )


@bp.post("/editor-version")
def editor_version() -> Response:
    version = request.form.get("version")
    if version not in {"new", "classic"}:
        abort(400)
    _settings_store().patch_section("ui", {"dashboard_editor": version})
    target = local_return_path(request.form.get("next"))
    if target is None and request.referrer:
        try:
            referrer = urlsplit(request.referrer)
            origin = urlsplit(request.host_url)
            if (referrer.scheme, referrer.netloc) == (origin.scheme, origin.netloc):
                target = local_return_path(
                    referrer.path + (f"?{referrer.query}" if referrer.query else "")
                )
        except ValueError:
            pass
    return redirect(target or url_for("pages.index"))


@bp.get("/<page_id>")
def edit(page_id: str) -> Response | str:
    page = _store().get(page_id)
    if page is None:
        abort(404)
    # Freeform dashboards open in the composer, not the grid editor, so any
    # /pages/<id> link (list card, deep link) reaches the right editor.
    widget = request.args.get("widget")
    if page.layout_kind == "canvas":
        return redirect(url_for("panels.editor", canvas_id=page.id, widget=widget))
    template = (
        "page_editor.html"
        if not widget and _editor_version() == "classic"
        else "page_editor_v2.html"
    )
    return render_template(template, **_editor_context(page))


def _resync_cycle(deck: Deck) -> None:
    """A rotation mid-window keeps its step number, which names another
    dashboard once its page list changes: let the next tick send it rather
    than wait for the boundary (as the lineup editor does on a reorder)."""
    if deck.advance == "manual" or deck.advance_trigger != "cycle":
        return
    resync = getattr(current_app.config.get("SCHEDULER"), "resync_cycle", None)
    if callable(resync):
        resync(deck.id)


@bp.post("/<page_id>/lineups/<deck_id>/join")
def join_lineup(page_id: str, deck_id: str) -> Response:
    """Append a dashboard once, adding the lineup's displays when approved."""
    from app.deck_routes import _invalidate, _merged_deck

    page = _store().get(page_id)
    deck_store = current_app.config["DECK_STORE"]
    deck = deck_store.get(deck_id)
    if page is None or deck is None or (is_timed_view_deck(deck) and len(deck.pages) == 1):
        abort(404)
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("add_device", False), bool):
        abort(400)
    device_ids = _lineup_displays(deck)
    missing = [did for did in device_ids if did not in page.device_ids]
    if missing and not body.get("add_device", False):
        response = jsonify({"ok": False, "message": "Add the lineup's displays before joining."})
        response.status_code = 409
        return response
    if missing:
        page = page.model_copy(update={"device_ids": [*page.device_ids, *missing]})
        _store().save(page)
        current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)

    def plan(decks: dict[str, Deck]) -> tuple[list[Deck], Deck | None]:
        # Read and write under the store's lock, as the lineup editor does: an
        # edit made there since this request read the deck is kept.
        current = decks.get(deck_id)
        if current is None or page_id in current.page_ids:
            return [], None
        joined = _merged_deck(current, pages=[*current.pages, DeckPage(page_id=page_id)])
        return [joined], joined

    joined = deck_store.transaction(plan)
    if joined is not None:
        _invalidate(joined)
        _resync_cycle(joined)
    elif missing:
        _invalidate(deck)
    return jsonify({"ok": True, "lineups": _editor_lineups(page), "device_ids": page.device_ids})


@bp.post("/<page_id>/lineups/<deck_id>/leave")
def leave_lineup(page_id: str, deck_id: str) -> Response:
    """Remove only this membership; an empty lineup is deleted as in the cascade."""
    from app.deck_routes import _invalidate

    page = _store().get(page_id)
    deck_store = current_app.config["DECK_STORE"]
    deck = deck_store.get(deck_id)
    if page is None or deck is None:
        abort(404)
    body = request.get_json(silent=True)
    delete_ok = isinstance(body, dict) and body.get("delete_lineup") is True

    def plan(decks: dict[str, Deck]) -> tuple[list[Deck], tuple[str, Deck | None]]:
        current = decks.get(deck_id)
        if current is None or page_id not in current.page_ids:
            return [], ("unchanged", None)
        updated = deck_without_page(current, page_id)
        if updated is None:
            return [], ("empty", current)
        return [updated], ("left", updated)

    outcome, changed = deck_store.transaction(plan)
    if outcome == "empty":
        # Leaving deletes the lineup, which the page only asks about in the
        # browser. The request has to say so too, so a stale page or a script
        # can't delete one by leaving it.
        if not delete_ok:
            response = jsonify(
                {
                    "ok": False,
                    "deletes_lineup": True,
                    "message": "Leaving deletes this lineup, as it has no other dashboard.",
                }
            )
            response.status_code = 409
            return response
        deck_store.delete(deck_id)
        _invalidate(deck)
    elif changed is not None:
        _invalidate(deck)
        _resync_cycle(changed)
    return jsonify({"ok": True, "lineups": _editor_lineups(page), "device_ids": page.device_ids})


@bp.post("/<page_id>")
def update(page_id: str) -> Response:
    """Update page metadata, including its optional test-display size.

    Merge, don't replace: only fields actually present in the POST are
    updated; absent fields keep their stored value. The editor posts two
    *separate* forms to this endpoint, the header rename form (just
    ``name``) and the dashboard form (font / icon / device_ids / …). If
    absent fields were reset to defaults, the rename form would wipe the
    device bindings (and vice-versa), so each must touch only what it
    carries."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    form = request.form
    updates: dict[str, Any] = {}
    for field in ("test_display_w", "test_display_h"):
        if field not in form:
            continue
        try:
            size = int(form[field])
        except (ValueError, TypeError):
            return _flash_save(
                False, "Test display dimensions must be whole pixels from 100 to 4000."
            )
        if not 100 <= size <= 4000:
            return _flash_save(
                False, "Test display dimensions must be whole pixels from 100 to 4000."
            )
        updates[field] = size
    if "test_display_gamut" in form:
        from app.quantizer import ACCEPTED_GAMUTS, canonicalise_gamut

        gamut = (form.get("test_display_gamut") or "").strip()
        if gamut and gamut not in ACCEPTED_GAMUTS:
            return _flash_save(False, "Choose a supported test display type.")
        updates["test_display_gamut"] = canonicalise_gamut(gamut) if gamut else None
    if "name" in form:
        updates["name"] = (form.get("name") or page.name).strip() or page.name
    if "theme" in form:
        updates["theme"] = form.get("theme") or "light"
    if "style" in form:
        updates["style"] = form.get("style") or "standard"
    if "font" in form:
        updates["font"] = form.get("font") or None
    if "refresh_minutes" in form:
        # The Updates dropdown posts a preset, or the literal "custom" when the
        # user wants a cadence the presets don't cover (matching a battery
        # panel's own wake interval, typically). The minutes box carries the
        # value in that case; a non-numeric or empty one falls through to the
        # stored value, so a stray "custom" submit is a no-op rather than a
        # reset to zero.
        raw = form.get("refresh_minutes")
        if raw == "custom":
            raw = form.get("refresh_minutes_custom")
        updates["refresh_minutes"] = _coerce_int(raw, page.refresh_minutes, lo=0, hi=1440)
    # "sleep_interval_s" used to be read here (#144). The wake interval is the
    # display's now (#629); a form that still posts the field is ignored.
    if "gap" in form:
        updates["gap"] = _coerce_int(form.get("gap"), page.gap, lo=0)
    if "corner_radius" in form:
        updates["corner_radius"] = _coerce_int(form.get("corner_radius"), page.corner_radius, lo=0)
    if "bleed_color" in form:
        updates["bleed_color"] = form.get("bleed_color") or page.bleed_color
    if "custom_css" in form:
        # Empty is meaningful here: clearing the box removes the CSS. Cleaned
        # here as well as by the model's validator, since ``model_copy`` below
        # does not run validators and the in-memory page is what /compose reads.
        updates["custom_css"] = clean_custom_css(form.get("custom_css") or "")
    if "icon" in form:
        updates["icon"] = (form.get("icon") or None) or None
    # Device checkboxes vanish from the POST when all are unticked, so a
    # hidden ``device_ids_present`` sentinel marks the form that owns the
    # device list. That lets the dashboard form clear it to [] while the
    # name-only rename form leaves the bindings untouched.
    if "device_ids_present" in form or "device_ids" in form:
        updates["device_ids"] = _clean_device_ids(form.getlist("device_ids"))
    try:
        updated = page.model_copy(update=updates)
    except ValidationError as exc:
        return _flash_save(False, f"Invalid page: {exc.errors()[0]['msg']}")
    _store().save(updated)
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    return _flash_save(True, "Page saved.")


_TRUE_VALUES: Final = frozenset({"1", "true", "yes", "on"})


def remove_consent() -> bool:
    """Whether the caller approved taking the dashboard out of the lineups that
    use it: ``remove_from_lineups`` as a form field, a query argument or a JSON
    body key."""
    body = request.get_json(silent=True)
    raw = (
        request.form.get("remove_from_lineups")
        or request.args.get("remove_from_lineups")
        or (body.get("remove_from_lineups") if isinstance(body, dict) else None)
    )
    return str(raw).strip().lower() in _TRUE_VALUES


def lineups_using(page_id: str) -> list[str]:
    """Names of the lineups that reference the dashboard (steps and fallback)."""
    return _lineups_by_page().get(page_id, [])


def would_delete_lineups(page_ids: list[str]) -> list[str]:
    """Names of the lineups that deleting ``page_ids`` would leave with no
    dashboard, and so delete too."""
    return emptied_by(current_app.config.get("DECK_STORE"), page_ids)


def _lineup_members() -> list[dict[str, Any]]:
    """Each lineup's name and dashboard ids, for the list page's delete
    confirms (a lineup is taken down when every one of its dashboards is)."""
    deck_store = current_app.config.get("DECK_STORE")
    if deck_store is None:
        return []
    try:
        return [{"name": d.name, "pages": d.page_ids} for d in deck_store.all()]
    except Exception:
        current_app.logger.exception("deck store: listing lineups for the delete confirm failed")
        return []


def lineup_refusal(names: list[str], would_delete: list[str]) -> dict[str, Any]:
    """The JSON body for a delete refused until the caller consents, shared by
    the MCP and canvas routes."""
    return {
        "error": "page_in_lineups",
        "lineups": names,
        "would_delete_lineups": would_delete,
        "fix": "repeat with remove_from_lineups=true to delete it and remove it from them",
    }


def remove_page(page_id: str) -> tuple[bool, CascadeResult]:
    """Delete the dashboard after taking it out of every lineup that uses it,
    so nothing is left pointing at it. Callers have already got the user's
    consent. Running it again on a page that is gone just tidies leftovers."""
    from app.deck_routes import _invalidate

    result = remove_page_from_lineups(
        current_app.config.get("DECK_STORE"),
        current_app.config.get("DECK_NAV_STORE"),
        page_id,
        on_change=_invalidate,
    )
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    return _store().delete(page_id), result


def cascade_note(result: CascadeResult) -> str:
    """The sentence(s) appended to a delete flash for what happened to lineups."""

    def listed(names: list[str]) -> str:
        return ", ".join(f"'{n}'" for n in names)

    parts: list[str] = []
    if result.edited:
        plural = len(result.edited) != 1
        parts.append(f"Removed from the lineup{'s' if plural else ''} {listed(result.edited)}.")
    if result.removed:
        plural = len(result.removed) != 1
        parts.append(
            f"Lineup{'s' if plural else ''} {listed(result.removed)} had no other dashboard, "
            f"so {'they were' if plural else 'it was'} deleted too."
        )
    return " ".join(parts)


def emptied_note(would_delete: list[str]) -> str:
    """The warning for lineups the delete would take down with it."""
    if not would_delete:
        return ""
    names = ", ".join(f"'{n}'" for n in would_delete)
    if len(would_delete) == 1:
        return f"Lineup {names} has no other dashboard and will be deleted too."
    return f"Lineups {names} have no other dashboard and will be deleted too."


def _confirm_delete(page_ids: list[str]) -> Response | str:
    """The no-JavaScript second step: nothing is deleted yet; the page names the
    lineups and a form posts the same ids back with ``remove_from_lineups=1``."""
    lineups = _lineups_by_page()
    rows = []
    for pid in page_ids:
        page = _store().get(pid)
        rows.append(
            {
                "id": pid,
                "name": page.name if page is not None else pid,
                "lineups": lineups.get(pid, []),
            }
        )
    return render_template(
        "pages_delete_confirm.html",
        rows=rows,
        emptied=emptied_note(would_delete_lineups(page_ids)),
    )


@bp.post("/<page_id>/delete")
def delete(page_id: str) -> Response | str:
    """Delete one dashboard. One a lineup uses is not deleted until the caller
    consents (``remove_from_lineups=1``, which the list's confirm dialog sends
    and the no-JavaScript confirm page posts); then it also leaves the lineups."""
    if lineups_using(page_id) and not remove_consent():
        return _confirm_delete([page_id])
    deleted, result = remove_page(page_id)
    if deleted:
        flash(" ".join(filter(None, ["Page deleted.", cascade_note(result)])), "ok")
    else:
        flash(f"No page with id {page_id!r}.", "error")
    return redirect(url_for("pages.index"))


@bp.post("/bulk/delete")
def bulk_delete() -> Response | str:
    """Delete several dashboards at once (multi-select on the Dashboards page).
    Body: repeated ``page_ids`` form fields. If any is in a lineup nothing is
    deleted until the caller consents with ``remove_from_lineups=1``; then all
    go, and the ones in lineups leave them too."""
    ids = [i.strip() for i in request.form.getlist("page_ids") if i.strip()]
    lineups = _lineups_by_page()
    if any(pid in lineups for pid in ids) and not remove_consent():
        return _confirm_delete(ids)
    deleted = 0
    edited: list[str] = []
    removed: list[str] = []
    for pid in ids:
        ok, result = remove_page(pid)
        deleted += ok
        edited += [n for n in result.edited if n not in edited]
        removed += [n for n in result.removed if n not in removed]
    parts: list[str] = []
    if deleted:
        parts.append(f"Deleted {deleted} dashboard{'s' if deleted != 1 else ''}.")
        note = cascade_note(CascadeResult(edited=edited, removed=removed))
        if note:
            parts.append(note)
    else:
        parts.append("No dashboards deleted.")
    flash(" ".join(parts), "ok" if deleted else "error")
    return redirect(url_for("pages.index"))


def _archive_one(page_id: str, lineups: dict[str, list[str]]) -> tuple[bool, str | None]:
    """Park one dashboard. Returns ``(archived, reason)``: ``reason`` is the
    user-facing text when nothing changed (unknown id, or in a lineup)."""
    page = _store().get(page_id)
    if page is None:
        return False, f"No page with id {page_id!r}."
    names = lineups.get(page_id)
    if names:
        listed = ", ".join(f"'{n}'" for n in names)
        return False, (
            f"'{page.name}' is in the lineup {listed}. Remove it from the lineup first."
            if len(names) == 1
            else f"'{page.name}' is in the lineups {listed}. Remove it from them first."
        )
    if page.archived:
        return False, None
    _store().save(page.model_copy(update={"archived": True}))
    return True, None


@bp.post("/wake-interval-notice/dismiss")
def dismiss_wake_interval_notice() -> Response:
    """Stop showing the one-time note about the retired dashboard wake
    interval (#629). What the migration did stays on record."""
    from app import wake_interval_migration

    wake_interval_migration.dismiss_notice(current_app)
    return redirect(url_for("pages.index"))


@bp.post("/<page_id>/archive")
def archive(page_id: str) -> Response:
    """Move a dashboard to the Archived tab. Refused while any lineup
    references it, since the lineup would otherwise show a page the
    pickers no longer offer."""
    ok, reason = _archive_one(page_id, _lineups_by_page())
    if ok:
        page = _store().get(page_id)
        flash(f"Archived '{page.name if page else page_id}'.", "ok")
    elif reason:
        flash(reason, "error")
    return redirect(url_for("pages.index"))


@bp.post("/<page_id>/unarchive")
def unarchive(page_id: str) -> Response:
    """Bring an archived dashboard back to the working list."""
    page = _store().get(page_id)
    if page is None:
        flash(f"No page with id {page_id!r}.", "error")
        return redirect(url_for("pages.index", tab="archived"))
    if page.archived:
        _store().save(page.model_copy(update={"archived": False}))
    flash(f"Restored '{page.name}'.", "ok")
    return redirect(url_for("pages.index"))


@bp.post("/bulk/archive")
def bulk_archive() -> Response:
    """Archive several dashboards at once. Members of a lineup are skipped
    and counted, the rest are archived; the flash reports both."""
    ids = [i.strip() for i in request.form.getlist("page_ids") if i.strip()]
    lineups = _lineups_by_page()
    archived = 0
    skipped = 0
    for pid in ids:
        ok, _reason = _archive_one(pid, lineups)
        if ok:
            archived += 1
        elif pid in lineups:
            skipped += 1
    parts: list[str] = []
    if archived:
        parts.append(f"Archived {archived} dashboard{'s' if archived != 1 else ''}.")
    if skipped:
        parts.append(
            f"Skipped {skipped} still in a lineup; remove {'it' if skipped == 1 else 'them'} "
            "from the lineup first."
        )
    if not parts:
        parts.append("No dashboards archived.")
    flash(" ".join(parts), "ok" if archived else "error")
    return redirect(url_for("pages.index"))


@bp.post("/bulk/unarchive")
def bulk_unarchive() -> Response:
    """Restore several archived dashboards at once."""
    ids = [i.strip() for i in request.form.getlist("page_ids") if i.strip()]
    restored = 0
    for pid in ids:
        page = _store().get(pid)
        if page is not None and page.archived:
            _store().save(page.model_copy(update={"archived": False}))
            restored += 1
    if restored:
        flash(f"Restored {restored} dashboard{'s' if restored != 1 else ''}.", "ok")
    else:
        flash("No dashboards restored.", "error")
    return redirect(url_for("pages.index"))


@bp.post("/<page_id>/duplicate")
def duplicate(page_id: str) -> Response:
    """Clone an existing dashboard into a new one and drop the user into
    the editor for the copy. Preserves cells, theme, font, style, device
    bindings, panel override, and per-cell options; regenerates ids
    (page + every cell) so the copy is fully independent of the source."""
    wants_json = request.form.get("respond") == "json"
    src = _store().get(page_id)
    if src is None:
        if wants_json:
            return make_response(
                jsonify(ok=False, error="This dashboard was deleted. Reload the lineup."), 404
            )
        flash(f"No page with id {page_id!r}.", "error")
        return redirect(url_for("pages.index"))

    pages = _store().list()
    taken_ids = {p.id for p in pages}
    taken_names = {p.name for p in pages}
    new_id = _random_page_id(taken_ids)
    new_name = _duplicate_name(src.name, taken_names)

    # Fresh cell ids so the copy is independent: a cell-level update on
    # the copy must never reach into the source's pages.json entry.
    cell_ids = {c.id: uuid.uuid4().hex[:8] for c in src.cells}
    new_cells = [c.model_copy(update={"id": cell_ids[c.id]}, deep=True) for c in src.cells]
    # A copy is a fresh start, so it lands in the working list even when the
    # source is archived (duplicating is the way to pick a parked design up).
    copy = src.model_copy(
        update={
            "id": new_id,
            "name": new_name,
            "cells": new_cells,
            "archived": False,
            "status_bar_cell_id": cell_ids.get(src.status_bar_cell_id or ""),
        },
        deep=True,
    )
    _store().save(copy)
    if wants_json:
        from app.lineup_editor import dashboard_widgets

        return jsonify(
            ok=True,
            page={
                "id": new_id,
                "name": new_name,
                "widgets": dashboard_widgets(copy),
                "thumb": url_for("composer.compose_preview", page_id=new_id) + "?refresh=300",
            },
        )
    flash(f"Duplicated as {new_name!r}.", "ok")
    return redirect(url_for("pages.edit", page_id=new_id))


@bp.post("/<page_id>/status-bar/toggle")
def status_bar_toggle(page_id: str) -> Response:
    """Toggle the page-level status bar (v0.71.0).

    On: insert an auto-managed status_bar cell at (0, 0, panel.w, 48),
    shift + rescale existing cells to fit below it, remember the
    inserted cell's id on ``page.status_bar_cell_id``. A panel too
    short for the 48 px bar gets the tallest shorter one that fits
    (#639); the bar's Height option changes it afterwards. A panel too
    short for any of them but wide enough gets a vertical bar down the
    left side; Orientation and Side move it afterwards.

    Off: find the auto-managed cell by id, remove it, reverse the
    shift + rescale so the layout goes back to its pre-toggle shape.

    Refuses on panels where even the smallest bar would leave less
    than ``STATUS_BAR_MIN_REMAINING_PX`` for the other cells.
    """
    page = _store().get(page_id)
    if page is None:
        abort(404)
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    if page.status_bar_enabled:
        # Toggle OFF: remove the managed cell, then rescale everything
        # else up to fill the vacated band. Uses fit_cells_to_panel
        # so leftover space (e.g. from a user-modified cell that's
        # shorter than its shifted footprint) is absorbed rather than
        # left as an awkward strip of matting.
        bar_id = page.status_bar_cell_id
        bar = next((c for c in page.cells if c.id == bar_id), None) if bar_id else None
        side = strip_side((bar.x, bar.y, bar.w, bar.h)) if bar is not None else "top"
        remaining = [c for c in page.cells if c.id != bar_id] if bar_id else list(page.cells)
        restored = _refit_after_status_bar_removal(
            remaining, panel_w=panel.w, panel_h=panel.h, side=side
        )
        _store().save(
            page.model_copy(
                update={
                    "cells": restored,
                    "status_bar_enabled": False,
                    "status_bar_cell_id": None,
                }
            )
        )
        current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
        return _flash_save(True, "Status bar removed.")
    # Toggle ON.
    bar_height = _status_bar_height_for_panel(panel.h)
    bar_width = _status_bar_width_for_panel(panel.w) if bar_height is None else None
    if bar_height is None and bar_width is None:
        return _flash_save(
            False,
            (
                f"Panel is too small ({panel.w}×{panel.h} px) to fit a status bar and "
                f"still leave room for the rest of the dashboard."
            ),
        )
    # v0.71.x: grow the auto-inserted cell so it accommodates the
    # gap-derived padding. Composer applies ``outer_pad = gap // 2``
    # on the top edge (touches panel wall) and ``inner_pad = gap // 4``
    # on the bottom edge (touches other cells). Bumping the cell's h
    # by (outer_pad + inner_pad) keeps the visible content area at
    # the chosen bar height regardless of the user's gap setting AND
    # keeps the gap slider's matting visible around the bar on all
    # four sides. If the user later changes the gap, existing bar
    # cells stay at their original size; toggling off + on re-sizes
    # to the new gap.
    padding = _status_bar_padding(page.gap)
    options = _default_status_bar_options(page.name)
    if bar_height is not None:
        bar_px = STATUS_BAR_HEIGHTS[bar_height]
        bar_cell_h = bar_px + padding
        shifted = _rescale_cells_below_bar(
            list(page.cells), panel_h=panel.h, bar_h=bar_cell_h, direction="down"
        )
        bar_w, bar_h = panel.w, bar_cell_h
        options["bar_height"] = bar_height
        if bar_px != STATUS_BAR_HEIGHT_PX:
            message = f"Status bar added at the top, {bar_px} px tall to suit this panel."
        else:
            message = "Status bar added at the top."
    else:
        # #639: too short for a bar across the top, wide enough for a
        # column down the side (a 250x122 panel, say).
        assert bar_width is not None
        bar_px = STATUS_BAR_WIDTHS[bar_width]
        bar_cell_w = bar_px + padding
        shifted = _rescale_cells_beside_bar(list(page.cells), panel_w=panel.w, bar_w=bar_cell_w)
        bar_w, bar_h = bar_cell_w, panel.h
        options.update({"orientation": "vertical", "bar_side": "left", "bar_width": bar_width})
        message = (
            f"Status bar added down the left side, {bar_px} px wide: "
            f"this panel is too short for one across the top."
        )
    bar_cell = Cell(
        id=uuid.uuid4().hex[:8],
        plugin="tesserae_status",
        x=0,
        y=0,
        w=bar_w,
        h=bar_h,
        options=options,
    )
    _store().save(
        page.model_copy(
            update={
                "cells": [bar_cell, *shifted],
                "status_bar_enabled": True,
                "status_bar_cell_id": bar_cell.id,
            }
        )
    )
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    return _flash_save(True, message)


@bp.post("/<page_id>/layout")
def apply_layout(page_id: str) -> Response:
    page = _store().get(page_id)
    if page is None:
        abort(404)
    layout_slug = (request.form.get("layout") or "").strip()
    if layout_slug not in LAYOUTS_BY_SLUG:
        return _flash_save(False, f"Unknown layout {layout_slug!r}.")
    new_cells = _apply_layout_to_cells(layout_slug, page)
    _store().save(page.model_copy(update={"cells": new_cells}))
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    return _flash_save(True, f"{LAYOUTS_BY_SLUG[layout_slug].name} layout applied.")


# -- cell routes -------------------------------------------------


@bp.post("/<page_id>/cells")
def create_cell(page_id: str) -> Response:
    """Add an unassigned cell at the end. The user picks the plugin from
    the cell card afterwards."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    default_w = min(panel.w, 400)
    default_h = min(panel.h, 240)
    cell = _new_cell(x=0, y=0, w=default_w, h=default_h)
    updated = page.model_copy(update={"cells": [*page.cells, cell]})
    _store().save(updated)
    return _flash_save(True, "Cell added.")


def _apply_cell_form(cell: Cell, form: Any, panel: Any) -> Cell:
    """Build an updated Cell from a form-shaped dict. Shared between
    the persistent update_cell endpoint and the in-memory draft
    preview path so the two stay in lock-step."""
    new_plugin_id = (form.get("plugin") or "").strip() or None
    plugin_changed = new_plugin_id != cell.plugin
    plugin = _plugins().get(new_plugin_id) if new_plugin_id else None
    if plugin_changed:
        if plugin is None:
            options: dict[str, Any] = {}
        else:
            # v0.69.17 (issue #52 follow-up): a widget-type change used
            # to wipe every per-cell option override. Preserve any
            # override whose option name also exists on the new
            # plugin's ``cell_options`` schema so shared knobs like
            # ``location`` on weather_* variants, or a ``feeds_filter``
            # shared across calendar_* widgets, survive the swap.
            # Anything the new plugin doesn't declare drops off (it
            # would have no effect there anyway, but keeping it would
            # leave stale keys in the persisted options).
            new_option_names = {
                str(opt["name"]) for opt in plugin.manifest.get("cell_options", []) if "name" in opt
            }
            # Same name is not same choices: a value the new widget's
            # select doesn't list falls back to its default.
            specs_by_name = {
                str(opt["name"]): opt
                for opt in plugin.manifest.get("cell_options", [])
                if "name" in opt
            }
            preserved = {}
            for name, value in cell.options.items():
                if name not in new_option_names:
                    continue
                keep, carried = carried_value(specs_by_name[name], value)
                if keep:
                    preserved[name] = carried
            options = {**plugin.cell_option_defaults(), **preserved}
    elif plugin is not None:
        options = _cell_options_from_form(plugin, form)
    else:
        options = {}
    if plugin_changed:
        # The opt-in belongs to the old widget dependency, not merely the box.
        # A newly selected widget always starts at the contract default (off).
        update_on_change = False
        update_schedule = None
    else:
        update_on_change = _update_on_change_from_form(
            form,
            cell.update_on_change,
            supported=bool(plugin and plugin.on_change_updates),
        )
        update_schedule = _update_schedule_from_form(
            form,
            cell.update_schedule,
            supported=bool(plugin and plugin.on_schedule_updates),
        )
    return cell.model_copy(
        update={
            "plugin": new_plugin_id,
            "x": _coerce_int(form.get("x"), cell.x, lo=0, hi=panel.w - 1),
            "y": _coerce_int(form.get("y"), cell.y, lo=0, hi=panel.h - 1),
            "w": _coerce_int(form.get("w"), cell.w, lo=1, hi=panel.w),
            "h": _coerce_int(form.get("h"), cell.h, lo=1, hi=panel.h),
            "theme": (form.get("theme") or None),
            "style": (form.get("style") or None),
            "font": (form.get("font") or None),
            "options": options,
            "update_on_change": update_on_change,
            "update_schedule": update_schedule,
            "zoom": _coerce_float(form.get("zoom"), cell.zoom, lo=0.25, hi=3.0),
            "padding_override": _padding_override_from_form(form, cell.padding_override),
            "dither": _dither_override_from_form(form, cell.dither),
            **_touch_from_form(form, cell),
        }
    )


def _update_on_change_from_form(form: Any, current: bool, *, supported: bool) -> bool:
    """Parse the host-owned per-placement update policy.

    The hidden ``update_on_change_present`` marker distinguishes a complete
    widget form with an unchecked checkbox from partial autosave payloads that
    do not carry this control. Widgets without a manifest declaration can never
    retain or enable the policy.
    """
    if not supported:
        return False
    if "update_on_change_present" not in form:
        return current
    return form.get("update_on_change") in ("1", "true", "on")


def _update_schedule_from_form(form: Any, current: Any, *, supported: bool) -> Any:
    """Parse the daily schedule without clearing it on partial form posts.

    The presence marker follows the on-change control's round-trip contract.
    Enabling the default stores no ``at`` value (local day boundary). A time is
    persisted only when the user explicitly selects the custom-time mode.
    """
    from app.state.widget_update_schedule import WidgetUpdateSchedule

    if not supported:
        return None
    if "update_schedule_present" not in form:
        return current
    if form.get("update_schedule_enabled") not in ("1", "true", "on"):
        return None
    if form.get("update_schedule_timing") != "custom":
        return WidgetUpdateSchedule(kind="daily")
    custom_at = str(form.get("update_schedule_at") or "").strip()
    if not custom_at:
        return WidgetUpdateSchedule(kind="daily")
    return WidgetUpdateSchedule(kind="daily", at=custom_at)


def _touch_from_form(form: Any, cell: Cell) -> dict[str, Any]:
    """Parse the Advanced pane's ``touch_json`` field (issue #49) into the
    cell's ``on_tap`` / ``on_swipe`` / ``on_slide`` overrides.

    The touch Interaction editor serialises its state to a single hidden
    field ``{on_tap?, on_swipe?, on_slide?}``. Absent field (a partial-
    form autosave that didn't include it) keeps the current values; an
    empty object clears all three. Each branch is validated loosely: a
    tap is a string or a structured dict, swipe a direction->spec map,
    slide an ``{axis, action}`` object. Anything malformed is dropped
    rather than raising, so a bad blob can't 500 the save."""
    raw = form.get("touch_json")
    if raw is None:
        return {
            "on_tap": cell.on_tap,
            "on_swipe": cell.on_swipe,
            "on_slide": cell.on_slide,
        }
    try:
        parsed = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}

    tap = parsed.get("on_tap")
    on_tap = tap if isinstance(tap, (str, dict)) and tap else None

    swipe = parsed.get("on_swipe")
    on_swipe: dict[str, str] | None = None
    if isinstance(swipe, dict):
        cleaned = {
            k: v
            for k, v in swipe.items()
            if k in ("up", "down", "left", "right") and isinstance(v, str) and v
        }
        on_swipe = cleaned or None

    slide = parsed.get("on_slide")
    on_slide: dict[str, Any] | None = None
    if isinstance(slide, dict) and slide.get("action"):
        axis = slide.get("axis")
        on_slide = {"axis": axis if axis in ("x", "y") else "y", "action": slide["action"]}

    return {"on_tap": on_tap, "on_swipe": on_swipe, "on_slide": on_slide}


def _padding_override_from_form(form: Any, current: int | None) -> int | None:
    """Parse the "Layout tweaks" pane's padding-override pair.

    UI shape is a checkbox (``padding_override_enabled``) gating a
    slider (``padding_override``). Checkbox off -> None (inherit the
    page gap). Checkbox on -> clamp the slider value to the same
    0..80 envelope the page-level corner-radius slider uses. Missing
    checkbox is treated as "not on this form" (keep current value)
    so partial-form autosave paths don't wipe the setting."""
    if "padding_override_enabled" not in form and "padding_override" not in form:
        return current
    enabled = form.get("padding_override_enabled") in ("1", "true", "on")
    if not enabled:
        return None
    return _coerce_int(
        form.get("padding_override"), current if current is not None else 0, lo=0, hi=80
    )


def _dither_override_from_form(form: Any, current: str | None) -> str | None:
    """Parse the Advanced pane's dither-override pair (issue #86).

    UI shape mirrors the padding override: a checkbox
    (``dither_override_enabled``) gates a select (``dither_mode``, ``none``
    for flat / ``auto`` for smooth). Checkbox off -> None (inherit the
    widget's ``render.dither`` manifest hint, the default). A missing
    checkbox means the pair wasn't on this form (partial-form autosave), so
    keep the current value rather than wiping it."""
    if "dither_override_enabled" not in form and "dither_mode" not in form:
        return current
    enabled = form.get("dither_override_enabled") in ("1", "true", "on")
    if not enabled:
        return None
    mode = (form.get("dither_mode") or "").strip()
    if mode in ("none", "auto"):
        return mode
    return current if current in ("none", "auto") else "none"


@bp.post("/<page_id>/preview")
def preview(page_id: str) -> Response:
    """Build an in-memory draft Page from aggregated editor form data
    and stash it in PREVIEW_CACHE so the next /compose/<id> hit
    renders the draft instead of the persisted version.

    Form field convention (set by editor.js):
      ``name``, ``font``, ``bleed_color``, ``gap``,
      ``corner_radius``, ``custom_css``, page-level overrides.
      ``cell_<id>__<field>``, per-cell overrides (double-underscore
      separates the cell id from the field name to disambiguate cell
      ids containing underscores)."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    form = request.form

    cell_buckets: dict[str, dict[str, Any]] = {}
    for key in form:
        if key.startswith("cell_"):
            try:
                rest = key[len("cell_") :]
                cid, field = rest.split("__", 1)
            except ValueError:
                continue
            bucket = cell_buckets.setdefault(cid, {})
            bucket[field] = form.get(key)
    # multi-value form fields (e.g. <select multiple>), pick up lists
    for cid, bucket in cell_buckets.items():
        for field in list(bucket.keys()):
            values = form.getlist(f"cell_{cid}__{field}")
            if len(values) > 1:
                bucket[field] = values

    new_cells: list[Cell] = []
    for cell in page.cells:
        cell_bucket = cell_buckets.get(cell.id)
        if cell_bucket is None:
            new_cells.append(cell)
            continue
        try:
            new_cells.append(_apply_cell_form(cell, cell_bucket, panel))
        except ValidationError:
            new_cells.append(cell)
    # A draft that changes the status bar's size or side shows the layout
    # it would save; one that does not fit keeps the saved layout.
    bar = next((c for c in page.cells if c.id == page.status_bar_cell_id), None)
    if bar is not None:
        new_cells = _status_bar_resized_for_options(page, bar, new_cells) or new_cells

    try:
        draft = page.model_copy(
            update={
                "name": (form.get("name") or page.name).strip() or page.name,
                "font": (form.get("font") or None),
                "theme": (form.get("theme") or page.theme),
                "style": (form.get("style") or page.style),
                "gap": _coerce_int(form.get("gap"), page.gap, lo=0),
                "corner_radius": _coerce_int(form.get("corner_radius"), page.corner_radius, lo=0),
                "bleed_color": (
                    form.get("bleed_color") if "bleed_color" in form else page.bleed_color
                ),
                "custom_css": (
                    clean_custom_css(form.get("custom_css") or "")
                    if "custom_css" in form
                    else page.custom_css
                ),
                "icon": (form.get("icon") or None) or None,
                "device_ids": _clean_device_ids(form.getlist("device_ids")),
                "cells": new_cells,
            }
        )
    except ValidationError:
        draft = page.model_copy(update={"cells": new_cells})

    current_app.config.setdefault("PREVIEW_CACHE", {})[page_id] = draft

    # Hydrate the draft for each panel size the editor's iframes care
    # about. The client uses these to compute postMessage patches so a
    # gentle edit (gap nudge, single-cell option) doesn't require a full
    # iframe reload, see static/pages/editor.js.
    # ``panels`` form field carries one or more ``WxH`` strings; missing
    # ⇒ no hydrated state returned and the client falls back to full
    # iframe reload, same behaviour as before this change.
    hydrated_groups: list[dict[str, Any]] = []
    requested_panels = form.getlist("panels[]") or form.getlist("panels")
    for spec in requested_panels:
        try:
            w_str, h_str = str(spec).lower().split("x", 1)
            pw, ph = int(w_str), int(h_str)
        except (ValueError, AttributeError):
            continue
        if pw <= 0 or ph <= 0:
            continue
        page_dict = draft.model_dump(mode="json", exclude_none=True)
        page_dict["panel"] = {"w": pw, "h": ph}
        try:
            hydrated = _hydrate_page(page_dict, preview=True, fresh=form.get("fresh") == "1")
        except Exception:
            current_app.logger.exception("preview hydrate failed for %sx%s", pw, ph)
            continue
        hydrated_groups.append({"w": pw, "h": ph, "state": hydrated})

    # Background widget data can change without changing the saved page.
    if hydrated_groups:
        import hashlib
        import json

        current_app.config.setdefault("PREVIEW_PANEL_VERSIONS", {})[page_id] = hashlib.sha256(
            json.dumps(hydrated_groups, sort_keys=True, default=str).encode()
        ).hexdigest()[:16]

    # AJAX caller (the editor) wants JSON; non-AJAX (rare, direct curl
    # for debugging) keeps the existing flash-redirect behaviour.
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": True, "groups": hydrated_groups})
    return _flash_save(True, "preview-ready")


@bp.post("/<page_id>/cells/<cell_id>")
def update_cell(page_id: str, cell_id: str) -> Response:
    page = _store().get(page_id)
    if page is None:
        abort(404)
    cell = next((c for c in page.cells if c.id == cell_id), None)
    if cell is None:
        abort(404)

    form = request.form
    new_plugin_id = (form.get("plugin") or "").strip() or None
    plugin_changed = new_plugin_id != cell.plugin
    plugin = _plugins().get(new_plugin_id) if new_plugin_id else None
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    try:
        updated_cell = _apply_cell_form(cell, form, panel)
    except ValidationError as exc:
        return _flash_save(False, f"Invalid cell: {exc.errors()[0]['msg']}")

    new_cells = [updated_cell if c.id == cell_id else c for c in page.cells]
    resized = _status_bar_resized_for_options(page, cell, new_cells)
    if resized is None:
        if _status_bar_side(updated_cell.options) == "top":
            return _flash_save(
                False,
                "The dashboard is too short for a taller status bar and its other cells.",
            )
        return _flash_save(
            False,
            "The dashboard is too narrow for a vertical status bar that wide and its other cells.",
        )
    _store().save(page.model_copy(update={"cells": resized}))
    # Persisted page is now authoritative; drop any draft preview.
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    msg = "Plugin changed, options reset." if plugin_changed and plugin else "Cell saved."
    return _flash_save(True, msg)


# Everything that makes a cell "this widget" as opposed to "this box". Swapped
# as a unit so a move carries the widget's whole configuration, not just its id.
# Geometry (x/y/w/h) and the cell id itself are deliberately absent: they belong
# to the slot, and keeping them put means list order, the status-bar index and
# preset detection (all of which key off position) are untouched by a move.
_CELL_CONTENT_FIELDS: Final = (
    "plugin",
    "options",
    "theme",
    "style",
    "font",
    "zoom",
    "padding_override",
    "dither",
    "on_tap",
    "on_swipe",
    "on_slide",
    "update_on_change",
    "update_schedule",
    # "Show when" rules and their alternative travel with the widget.
    "show_when",
    "otherwise",
)


@bp.post("/<page_id>/cells/<cell_id>/swap")
def swap_cells(page_id: str, cell_id: str) -> Response:
    """Exchange two cells' contents, leaving both boxes where they are.

    This is "move a widget to another slot" (discussion #198). Dragging one
    cell card onto another in the editor lands here. The auto-managed status
    bar is refused: ``status_bar_cell_id`` names a specific cell, so swapping
    its contents would leave the page claiming a status bar that renders
    something else.
    """
    page = _store().get(page_id)
    if page is None:
        abort(404)
    body = request.get_json(silent=True) or {}
    target_id = str(body.get("target") or "").strip()
    source = next((c for c in page.cells if c.id == cell_id), None)
    target = next((c for c in page.cells if c.id == target_id), None)
    if source is None or target is None:
        return _flash_save(False, "No such cell.")
    if source.id == target.id:
        return _flash_save(True, "Nothing to move.")
    if page.status_bar_cell_id in (source.id, target.id):
        return _flash_save(False, "The status bar can't be moved.")

    source_content = {f: getattr(source, f) for f in _CELL_CONTENT_FIELDS}
    target_content = {f: getattr(target, f) for f in _CELL_CONTENT_FIELDS}
    swapped = {
        source.id: source.model_copy(update=target_content),
        target.id: target.model_copy(update=source_content),
    }
    new_cells = [swapped.get(c.id, c) for c in page.cells]
    _store().save(page.model_copy(update={"cells": new_cells}))
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    return _flash_save(True, "Cells swapped.")


@bp.post("/<page_id>/cells/<cell_id>/delete")
def delete_cell(page_id: str, cell_id: str) -> Response:
    page = _store().get(page_id)
    if page is None:
        abort(404)
    if not any(c.id == cell_id for c in page.cells):
        return _flash_save(False, f"No cell {cell_id!r}.")
    new_cells = [c for c in page.cells if c.id != cell_id]
    _store().save(page.model_copy(update={"cells": new_cells}))
    return _flash_save(True, "Cell deleted.")


@bp.post("/<page_id>/cells/batch")
def batch_cells(page_id: str) -> Response:
    """Apply a set of resize / create / delete cell mutations atomically.

    The layout editor uses this to push multi-cell rearrangements (e.g.
    dragging a shared boundary updates two cells at once; inserting a
    new cell shrinks the source and adds a new one) in a single save.

    Body: JSON
      {
        "updates": [{"id": "abc", "x": 0, "y": 0, "w": 100, "h": 100}, ...],
        "creates": [{"x": 0, "y": 0, "w": 100, "h": 100}, ...],
        "deletes": ["cell_id_1", "cell_id_2"]
      }

    Only x/y/w/h are mutable here, plugin assignment / options stay on
    the per-cell form path. Returns JSON {ok, cells: [...]} so the
    client can refresh without a full page reload.
    """
    page = _store().get(page_id)
    if page is None:
        abort(404)
    body = request.get_json(silent=True) or {}
    updates = body.get("updates") or []
    creates = body.get("creates") or []
    deletes = set(body.get("deletes") or [])

    panel = resolve_panel_for_page(page, _devices(), _settings_store())

    def _clamp_geom(g: dict[str, Any], existing: Cell | None) -> dict[str, int]:
        return {
            "x": _coerce_int(g.get("x"), existing.x if existing else 0, lo=0, hi=panel.w - 1),
            "y": _coerce_int(g.get("y"), existing.y if existing else 0, lo=0, hi=panel.h - 1),
            "w": _coerce_int(g.get("w"), existing.w if existing else 1, lo=1, hi=panel.w),
            "h": _coerce_int(g.get("h"), existing.h if existing else 1, lo=1, hi=panel.h),
        }

    by_id = {c.id: c for c in page.cells}
    for upd in updates:
        cid = str(upd.get("id") or "")
        if cid not in by_id:
            continue
        cell = by_id[cid]
        geom = _clamp_geom(upd, cell)
        by_id[cid] = cell.model_copy(update=geom)

    for cid in deletes:
        by_id.pop(cid, None)

    # Preserve original cell order; new cells append.
    remaining = [by_id[c.id] for c in page.cells if c.id in by_id]
    for spec in creates:
        geom = _clamp_geom(spec, None)
        remaining.append(_new_cell(**geom))

    _store().save(page.model_copy(update={"cells": remaining}))
    # Drop any stale draft preview, the layout is now persisted.
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    return jsonify(
        {
            "ok": True,
            "cells": [
                {"id": c.id, "x": c.x, "y": c.y, "w": c.w, "h": c.h, "plugin": c.plugin}
                for c in remaining
            ],
        }
    )


# -- the editor's own cell set (direct editing on the preview) ---------------
#
# The grid editor keeps the page's cells as client state and never reloads:
# it reads them here, sends whole cell sets back for a resize, an undo or a
# redo (``set_cells``), and asks for the changes that need the tiling rules
# (split, move, remove, duplicate, paste) by name (``cell_op``). The rules
# themselves are app/cell_tiling.py.


def _bar_id(page: Page) -> str | None:
    bar = page.status_bar_cell_id if page.status_bar_enabled else None
    return bar if bar and any(c.id == bar for c in page.cells) else None


def _over_ids(page: Page) -> list[str]:
    """Cells that lie over the others: a status bar drawn over the dashboard."""
    bar = _bar_id(page)
    if bar is None:
        return []
    cell = next(c for c in page.cells if c.id == bar)
    return [bar] if strip_overlay_from_options(cell.options) else []


def _cells_body(page: Page, panel: Any, **extra: Any) -> dict[str, Any]:
    min_w, min_h = cell_tiling.min_side(panel.w, panel.h)
    return {
        "ok": True,
        "panel": {"w": panel.w, "h": panel.h},
        "status_bar_cell_id": _bar_id(page),
        "over_ids": _over_ids(page),
        "min": {"w": min_w, "h": min_h},
        "cells": [c.model_dump(mode="json") for c in page.cells],
        **extra,
    }


def _refuse(message: str, status: int = 409) -> Response:
    """A change the rules don't allow: said in plain words, not an error."""
    resp = jsonify({"ok": False, "message": message})
    resp.status_code = status
    return resp


def _check_plugins(cells: list[Cell], before: dict[str, Cell]) -> str | None:
    known = _plugins()
    for c in cells:
        if not c.plugin or known.get(c.plugin) is not None:
            continue
        old = before.get(c.id)
        if old is not None and old.plugin == c.plugin:
            continue  # a widget that was already there and isn't installed stays
        return f"The {c.plugin} widget isn't installed here."
    return None


def _save_cells(page: Page, panel: Any, cells: list[Cell]) -> str | None:
    """Check ``cells`` against the tiling rules and save them. Returns what
    is wrong, or None once saved."""
    before = {c.id: c for c in page.cells}
    over = _over_ids(page)
    bar = _bar_id(page)
    if bar is not None:
        new_bar = next((c for c in cells if c.id == bar), None)
        old_bar = before[bar]
        if new_bar is None or cell_tiling.rect(new_bar) != cell_tiling.rect(old_bar):
            return "The status bar can't be moved or resized here. Change it in Layout."
    unchanged = {
        c.id
        for c in cells
        if c.id in before and cell_tiling.rect(before[c.id]) == cell_tiling.rect(c)
    }
    # An older layout may already leave gaps; a change may not make them bigger.
    allowed = cell_tiling.uncovered_area(page.cells, panel.w, panel.h, skip=over)
    problem = cell_tiling.validate(
        cells, panel.w, panel.h, skip=over, allowed_hole=allowed, unchanged=unchanged
    ) or _check_plugins(cells, before)
    if problem:
        return problem
    _store().save(page.model_copy(update={"cells": cells}))
    current_app.config.get("PREVIEW_CACHE", {}).pop(page.id, None)
    return None


@bp.get("/<page_id>/cells.json")
def cells_json(page_id: str) -> Response:
    """The page's cells as the editor holds them."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    return jsonify(_cells_body(page, panel))


_CELL_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


@bp.post("/<page_id>/cells/set")
def set_cells(page_id: str) -> Response:
    """Replace the whole cell set at once (a resize, undo, redo).

    Body: ``{"cells": [<cell>, ...]}`` in the shape ``cells_json`` returns.
    Refused unless the cells stay inside the panel, don't overlap, leave no
    new gap, keep the minimum size and name installed widgets; the status
    bar must come back where it is."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    body = request.get_json(silent=True)
    raw = body.get("cells") if isinstance(body, dict) else None
    if not isinstance(raw, list) or not raw:
        return _refuse("Send the cells as a list.", 400)
    cells: list[Cell] = []
    for item in raw:
        if not isinstance(item, dict) or not _CELL_ID_RE.match(str(item.get("id") or "")):
            return _refuse("Every cell needs an id.", 400)
        if not isinstance(item.get("options", {}), dict):
            return _refuse("A cell's options must be an object.", 400)
        try:
            cells.append(Cell.model_validate(item))
        except ValidationError as exc:
            return _refuse(f"Invalid cell: {exc.errors()[0]['msg']}", 400)
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    problem = _save_cells(page, panel, cells)
    if problem:
        return _refuse(problem)
    saved = _store().get(page_id) or page
    return jsonify(_cells_body(saved, panel, message="Saved."))


_SIDES: Final = frozenset(cell_tiling.SIDES)


def _paste_content(raw: Any) -> dict[str, Any] | str:
    """The content of a copied cell, checked; or what is wrong with it."""
    if not isinstance(raw, dict):
        return "Nothing to paste."
    plugin = raw.get("plugin")
    if not isinstance(plugin, str) or not plugin:
        return "Nothing to paste."
    if _plugins().get(plugin) is None:
        return f"The {plugin} widget isn't installed here."
    fields = {k: v for k, v in raw.items() if k in cell_tiling.CONTENT_FIELDS}
    if not isinstance(fields.get("options", {}), dict):
        return "The copied settings are damaged."
    try:
        probe = Cell.model_validate({"id": "probe", "x": 0, "y": 0, "w": 1, "h": 1, **fields})
    except ValidationError:
        return "The copied settings are damaged."
    return cell_tiling.content_of(probe)


@bp.post("/<page_id>/cells/op")
def cell_op(page_id: str) -> Response:
    """One change on the preview, made with the tiling rules.

    Body: ``{"op": ..., "cell": <id>, ...}``:

    * ``split``: ``side`` (left/right/top/bottom); a new empty cell there.
      With ``plugin`` the new cell gets that widget (a drop from the catalog).
    * ``move``: ``target``, ``side``; the widget goes beside the target.
    * ``swap``: ``target``; the two widgets change places.
    * ``remove``: a widget leaves an empty cell; an empty cell merges.
    * ``duplicate``: a copy in a new half of the cell.
    * ``paste``: ``content`` (a copied cell's content) replaces the cell's.

    Answers with the cells (as ``cells_json``), a message, and ``focus``:
    the cell the change is about (the new one after a split)."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _refuse("Send the change as JSON.", 400)
    op = str(body.get("op") or "")
    cid = str(body.get("cell") or "")
    target = str(body.get("target") or "")
    side = str(body.get("side") or "")
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    min_w, min_h = cell_tiling.min_side(panel.w, panel.h)
    bar = _bar_id(page)
    skip = [bar] if bar else []
    cells = list(page.cells)
    if not any(c.id == cid for c in cells):
        return _refuse("That cell is gone. Reload the editor.", 404)
    if bar is not None and cid == bar and op != "remove":
        return _refuse("The status bar stays where it is. Turn it off in Layout.")
    focus = cid
    try:
        if op == "split":
            if side not in _SIDES:
                return _refuse("Pick a side to split.", 400)
            plugin_id = str(body.get("plugin") or "")
            content: dict[str, Any] | None = None
            if plugin_id:
                plugin = _plugins().get(plugin_id)
                if plugin is None:
                    return _refuse(f"The {plugin_id} widget isn't installed here.")
                content = {"plugin": plugin_id, "options": plugin.cell_option_defaults()}
            cells, focus = cell_tiling.split(
                cells, cid, side, min_w=min_w, min_h=min_h, content=content
            )
            message = "Widget added." if content else "Cell added."
        elif op == "move":
            if side not in _SIDES:
                return _refuse("Pick a side to drop on.", 400)
            cells, focus = cell_tiling.move_beside(
                cells, cid, target, side, min_w=min_w, min_h=min_h, skip=skip
            )
            message = "Widget moved."
        elif op == "swap":
            if target == bar:
                return _refuse("The status bar can't be moved.")
            if not any(c.id == target for c in cells):
                return _refuse("That cell is gone. Reload the editor.", 404)
            cells = cell_tiling.swap(cells, cid, target)
            focus = target
            message = "Widgets swapped."
        elif op == "remove":
            cells, message = cell_tiling.remove(cells, cid, skip=skip)
            if not any(c.id == cid for c in cells):
                focus = ""
        elif op == "duplicate":
            cells, focus = cell_tiling.duplicate(cells, cid, min_w=min_w, min_h=min_h, skip=skip)
            message = "Widget duplicated."
        elif op == "paste":
            pasted = _paste_content(body.get("content"))
            if isinstance(pasted, str):
                return _refuse(pasted)
            cells = cell_tiling.paste(cells, cid, pasted)
            message = "Widget pasted."
        else:
            return _refuse(f"Unknown change {op!r}.", 400)
    except cell_tiling.TilingError as exc:
        return _refuse(str(exc))
    problem = _save_cells(page, panel, cells)
    if problem:
        return _refuse(problem)
    saved = _store().get(page_id) or page
    return jsonify(_cells_body(saved, panel, message=message, focus=focus or None))


@bp.get("/<page_id>/cells/fragments")
def cell_fragments(page_id: str) -> Response | str:
    """The Widgets step's rows, summary and icons, and the settings of the
    cells named in ``ids`` (comma separated; ``*`` for every cell), as the
    editor page renders them. The editor swaps them in after a change."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    wanted = {i for i in (request.args.get("ids") or "").split(",") if i}
    if "*" in wanted:
        wanted = {c.id for c in page.cells}
    return render_template(
        "partials/page_editor_v2_fragments.html", **_editor_context(page), panel_ids=wanted
    )


@bp.post("/<page_id>/refit")
def refit_cells(page_id: str) -> Response:
    """Explicitly rescale every cell so its proportions match the
    current primary panel. Power-user escape hatch for the case where
    you've intentionally swapped to a new panel size and want the
    saved coords scaled (with the implicit acceptance that
    non-uniform scaling will mangle pixel-perfect alignments).

    The edit page handler refuses to do this automatically — see
    ``_ensure_cells_fit_panel`` for the reasoning — so the editor
    surfaces a "Refit to current panel" button that posts here."""
    page = _store().get(page_id)
    if page is None:
        abort(404)
    if not page.cells:
        return _flash_save(True, "Nothing to refit.")
    panel = resolve_panel_for_page(page, _devices(), _settings_store())
    coords = [(c.x, c.y, c.w, c.h) for c in page.cells]
    top_strip_index = _status_bar_cell_index(page)
    fitted = fit_cells_to_panel(coords, panel.w, panel.h, top_strip_index=top_strip_index)
    new_cells = [
        cell.model_copy(update={"x": nx, "y": ny, "w": nw, "h": nh})
        for cell, (nx, ny, nw, nh) in zip(page.cells, fitted, strict=True)
    ]
    new_cells.sort(key=lambda cell: (cell.y, cell.x))
    if new_cells == page.cells:
        return _flash_save(True, "Cells already fit the current panel.")
    _store().save(page.model_copy(update={"cells": new_cells}))
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    return _flash_save(True, f"Refitted {len(new_cells)} cell(s) to {panel.w}×{panel.h}.")


def register(app: Flask) -> None:
    app.register_blueprint(bp)
