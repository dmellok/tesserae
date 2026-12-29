"""Composer: builds the page that Playwright screenshots and the editor previews.

Reads pages from the file-backed ``PageStore``, resolves font references through
the plugin registry, emits ``@font-face`` rules for every loaded font, and
renders one ``<div class="cell">`` per cell.

For plugins that ship a ``server.py``, the composer calls ``fetch()`` and
embeds the result as ``data-data`` on the cell so client.js receives it via
``ctx.data``.

The theme system was stripped in v0.17 to clear the deck for a redesign; cells
no longer carry palette / --theme-* / --c-* tokens.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    make_response,
    render_template,
    request,
)
from werkzeug.wrappers import Response as WerkzeugResponse

from app import widget_next_change
from app.artwork import cell_id_of
from app.bindings import apply_binding
from app.locale_resolve import resolve_locale
from app.location_time import is_iana_zone
from app.panel import PANEL_PRESETS, panel_groups_for_push, resolve_panel_for_page
from app.plugin_http import fetch_json
from app.plugin_loader import Font, PluginRegistry
from app.state.page_store import Page, PageStore
from app.touch_spec import PRIMITIVE_KINDS, is_spec_primitive, wire_is_upright

logger = logging.getLogger(__name__)

bp = Blueprint("composer", __name__)


# Sizes used by the /_test/render scaffolding so a single widget can be
# rendered into a known cell without a saved Page.
SIZE_DIMENSIONS: dict[str, tuple[int, int]] = {
    "xs": (180, 180),
    "sm": (380, 240),
    "md": (640, 400),
    "lg": (1200, 800),
}

# Bounds for an explicit ``w,h`` screenshot request (Screenshot Contract). Wide
# enough for any real panel, tight enough that a typo can't ask the browser for
# a runaway viewport.
SCREENSHOT_MIN_DIM = 16
SCREENSHOT_MAX_DIM = 4096


def clamp_screenshot_dim(value: int) -> int:
    """Clamp an explicit screenshot dimension to ``[MIN, MAX]``."""
    return max(SCREENSHOT_MIN_DIM, min(SCREENSHOT_MAX_DIM, value))


def _registry() -> PluginRegistry:
    registry: PluginRegistry = current_app.config["PLUGIN_REGISTRY"]
    return registry


def _resolve_locale_for_device_id(device_id: str) -> str:
    """Effective locale for a render targeting ``device_id`` (possibly
    ``""``, meaning no bound device -- a non-push preview): the
    device's own override if it has one, else the app-wide default.
    Shared by the grid path (``_resolve_page_locale``) and the canvas
    path (``_build_canvas_els``), the two places a render actually
    knows which device it's for."""
    store = current_app.config.get("SETTINGS_STORE")
    app_section = store.get_section("app") or {} if store is not None else {}
    devices = current_app.config.get("DEVICE_REGISTRY")
    device = devices.devices.get(device_id) if devices is not None and device_id else None
    return resolve_locale(app_section, device)


def _resolve_page_locale(page_dict: dict[str, Any]) -> str:
    """Effective locale for this render: the page's ``target_device_id``
    (already resolved by ``compose()`` before ``_hydrate_page`` runs, see
    ``_preview_target_device`` / the explicit ``?device_id=``) if bound
    to a real device, else the app-wide default. One call per page, not
    per cell -- every widget on a page renders in the same locale."""
    return _resolve_locale_for_device_id(str(page_dict.get("target_device_id") or ""))


def _app_location_dict() -> dict[str, Any] | None:
    """Return the app-level ``{latitude, longitude, name}`` dict from
    ``settings.app.location`` (v0.69.6, issue #52 items 5 + 6), or a
    migrated dict built from the legacy flat ``latitude`` / ``longitude``
    pair when the picker hasn't been touched yet. Returns ``None`` when
    neither is set.

    The migration lets a pre-v0.69.6 install upgrade cleanly: users with
    a flat lat/lon still get their weather widgets served, without
    forcing them to re-pick their location on first launch after the
    upgrade. Once the user opens Settings and re-saves via the picker,
    the ``location`` key wins and the flat fields become inert.
    """
    store = current_app.config.get("SETTINGS_STORE")
    if store is None:
        return None
    app_section = store.get_section("app") or {}

    picked = app_section.get("location")
    if isinstance(picked, dict) and picked:
        lat = picked.get("latitude")
        lon = picked.get("longitude")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            return {
                "latitude": float(lat),
                "longitude": float(lon),
                "name": str(picked.get("name") or ""),
            }

    # Legacy flat fields. Explicit isinstance narrowing (``int | float |
    # str`` is what ``float()`` accepts) so mypy can see the type is
    # safe. The subsequent try/except still catches malformed strings
    # (e.g. someone hand-edited ``settings.json`` with junk in the lat
    # field).
    lat_raw = app_section.get("latitude")
    lon_raw = app_section.get("longitude")
    if not isinstance(lat_raw, (int, float, str)) or not isinstance(lon_raw, (int, float, str)):
        return None
    if lat_raw == "" or lon_raw == "":
        return None
    try:
        lat_f = float(lat_raw)
        lon_f = float(lon_raw)
    except (TypeError, ValueError):
        return None
    return {"latitude": lat_f, "longitude": lon_f, "name": ""}


# Process-lifetime geocode cache. Keyed on the lowercased query string.
# A resolved dict is cached on success; the sentinel ``False`` is cached
# on failure so an unresolvable place doesn't re-hit the API on every
# render tick. Cleared on process restart, which is fine.
_GEOCODE_CACHE: dict[str, Any] = {}
_GEOCODE_TIMEOUT_S: Final[float] = 5.0


def _parse_lat_lon(text: str) -> dict[str, Any] | None:
    """Parse a literal ``"lat,lon"`` pair (``"-37.65, 145.09"``, or
    whitespace-separated ``"-37.65 145.09"``) into a location dict without
    touching the network. Returns ``None`` when the string isn't two
    in-range numbers. The editor's picker accepts the same shape (#302)."""
    parts = re.split(r"[,\s]+", text.strip())
    if len(parts) != 2:
        return None
    try:
        lat = float(parts[0].strip())
        lon = float(parts[1].strip())
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return {"latitude": lat, "longitude": lon, "name": ""}


def _geocode(query: str) -> dict[str, Any] | None:
    """Resolve free-text into ``{latitude, longitude, name, timezone?}``.

    Tolerant of three canonical shapes: a bare place name
    (``"South Morang"``), a ``"City, CC"`` form (``"Paris, FR"``), or a
    literal ``"lat,lon"`` pair (``"-37.65,145.09"``). The ``lat,lon``
    form is parsed locally; a name is resolved through the Open-Meteo
    geocoding API (no key required), trying the full string first and
    then the city segment so ``"Paris, FR"`` still resolves. Results
    cache in-process so repeated renders of the same dashboard don't
    re-hit the API. Returns ``None`` for an empty or unresolvable query
    so the caller can surface a real error instead of guessing."""
    q = query.strip()
    if not q:
        return None
    key = q.lower()
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key] or None

    coords = _parse_lat_lon(q)
    if coords is not None:
        _GEOCODE_CACHE[key] = coords
        return coords

    # Name search. "Paris, FR" won't match the API's bare-city name field,
    # so fall back to the segment before the comma.
    candidates = [q]
    if "," in q:
        head = q.split(",", 1)[0].strip()
        if head and head != q:
            candidates.append(head)
    for cand in candidates:
        try:
            payload = fetch_json(
                "https://geocoding-api.open-meteo.com/v1/search"
                f"?name={quote(cand)}&count=1&language=en&format=json",
                timeout=_GEOCODE_TIMEOUT_S,
                retries=0,
            )
        except Exception:
            continue
        results = payload.get("results") if isinstance(payload, dict) else None
        if not (isinstance(results, list) and results and isinstance(results[0], dict)):
            continue
        top = results[0]
        lat = top.get("latitude")
        lon = top.get("longitude")
        if not (isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
            continue
        resolved = {
            "latitude": float(lat),
            "longitude": float(lon),
            "name": str(top.get("name") or q),
        }
        # The geocoder's IANA zone for the place (#351), kept like the
        # editor's picker does so widgets can show the location's time.
        tz_name = top.get("timezone")
        if is_iana_zone(tz_name):
            resolved["timezone"] = str(tz_name).strip()
        _GEOCODE_CACHE[key] = resolved
        return resolved

    _GEOCODE_CACHE[key] = False  # negative cache
    return None


def _location_configured(raw: dict[str, Any] | None) -> bool:
    """True when an element carries an explicit location (a non-empty
    ``location`` dict or free-text string). The weather widgets fall back
    to a demo sample only when NO location is set; a set-but-unresolvable
    location surfaces its own error rather than silently rendering the
    sample city."""
    if not isinstance(raw, dict):
        return False
    loc = raw.get("location")
    if isinstance(loc, str):
        return bool(loc.strip())
    return isinstance(loc, dict) and bool(loc)


def _touch_attr(cell_value: Any, manifest_value: Any) -> str:
    """Serialise a touch action declaration into its ``data-on-*``
    attribute string (issue #49). The cell-level value wins over the
    widget-manifest default; strings pass through (the flat action
    grammar), dicts serialise to JSON (the structured / swipe forms).
    Empty string means "emit no attribute"."""
    value = cell_value if cell_value not in (None, "") else manifest_value
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict) and value:
        return json.dumps(value)
    return ""


def _stamp_touch(item: dict[str, Any], e: Any) -> None:
    """Attach a canvas element's touch attributes (issue #49) to its
    template dict. Config-authored actions (editor / MCP fields) are the
    trusted origin the dispatch gate honours for side-effecting actions;
    the compose template marks them ``data-touch-origin="config"``. Code
    elements also carry their named ``actions`` map so ``@name``
    references inside their markup resolve at extraction time."""
    item["on_tap_attr"] = _touch_attr(getattr(e, "on_tap", None), None)
    item["on_swipe_attr"] = _touch_attr(getattr(e, "on_swipe", None), None)
    item["on_slide_attr"] = _touch_attr(getattr(e, "on_slide", None), None)
    actions = getattr(e, "actions", None) or {}
    item["touch_actions_json"] = json.dumps(actions) if actions else ""


def _client_safe_options(plugin_id: str | None, resolved: dict[str, Any]) -> dict[str, Any]:
    """Drop manifest-declared ``secret: true`` cell options before the page
    payload reaches the browser.

    ``compose.html`` emits every cell's options into a ``data-options``
    attribute so client-side widgets can read their config. A credential has no
    business being there: the composed page is fetchable over loopback, the
    attribute is captured by anything that reads page source (render reports,
    diagnostics), and no widget that holds a secret needs it client-side
    anyway. ``rest_service`` does its fetching in ``server.py``, and the
    ``webpage`` widget's headers are attached by Chromium's request interceptor
    rather than by its markup, because an ``<iframe src>`` cannot carry a
    header (#234).

    Safe to strip here because the server-side data fetch has already run
    against the unredacted options by the time this is called; see the second
    pass in :func:`_hydrate_page`. Options with no ``secret`` flag are
    untouched, so this is a no-op for every widget that doesn't declare one.
    """
    if not plugin_id or not resolved:
        return resolved
    plugin = _registry().get(plugin_id)
    if plugin is None:
        return resolved
    secret_names = {
        str(opt.get("name"))
        for opt in (plugin.manifest.get("cell_options") or [])
        if isinstance(opt, dict) and opt.get("secret") and opt.get("name")
    }
    if not secret_names:
        return resolved
    return {key: value for key, value in resolved.items() if key not in secret_names}


def _disabled_name(plugin_id: str | None, registry: PluginRegistry) -> str:
    """Display name of ``plugin_id`` when the operator switched it off, else ""."""
    plugin = registry.disabled.get(plugin_id) if plugin_id else None
    return plugin.name if plugin is not None else ""


def _resolved_options(plugin_id: str, raw: dict[str, Any]) -> dict[str, Any]:
    plugin = _registry().get(plugin_id)
    if plugin is None:
        return dict(raw)
    merged: dict[str, Any] = plugin.cell_option_defaults()
    merged.update(raw)
    # Promote a ``location_search`` dict into the top-level options the
    # widget server.py reads (``latitude``, ``longitude``, ``label``).
    # The user-facing UX is a single search field + an editable label;
    # the dict is the source of truth and these promoted fields are
    # what the existing widget data-fetch code consumes, so no widget
    # code change is needed for the simpler shape.
    #
    # v0.69.6 (issue #52 items 5 + 6): the app-level Settings → Location
    # picker is the fallback for a cell that hasn't picked its own
    # location. The old objection (a half-configured cell silently
    # showing weather for somewhere else) doesn't apply when the app-
    # level location is itself an explicit ``location_search`` pick,
    # not two separate number fields someone could half-fill. If the
    # cell has no ``location`` dict of its own, we splice the app-level
    # one in here so the promote-to-flat step below still fills
    # ``latitude`` / ``longitude`` on the widget's options.
    # A ``location`` may arrive as the search-field dict, or as a bare
    # string (an MCP agent, or a hand-authored / imported doc, setting
    # ``location: "South Morang"`` or ``"-37.65,145.09"``). Geocode the
    # string here so both the preview and the push resolve it identically
    # through this one code path. An explicit-but-unresolvable location
    # does NOT fall back to the app-level location: that would resurrect
    # the "shows Melbourne" bug. We leave coords unset and carry the query
    # as the label so the widget surfaces an error for the intended place.
    location = merged.get("location")
    explicit_unresolved = False
    if isinstance(location, str) and location.strip():
        query = location.strip()
        resolved = _geocode(query)
        if resolved is not None:
            location = resolved
        else:
            # ``label`` pre-exists (empty) from the plugin defaults, so
            # setdefault won't take: fill it only when the user hasn't
            # typed a custom label.
            if not merged.get("label"):
                merged["label"] = query
            explicit_unresolved = True
            location = None
    if not (isinstance(location, dict) and location) and not explicit_unresolved:
        location = _app_location_dict()
    if isinstance(location, dict) and location:
        lat = location.get("latitude")
        lon = location.get("longitude")
        loc_name = location.get("name")
        if isinstance(lat, (int, float)):
            merged["latitude"] = float(lat)
        if isinstance(lon, (int, float)):
            merged["longitude"] = float(lon)
        # ``label`` defaults to the city name when the user hasn't typed
        # anything custom. JS in the cell editor mirrors this by auto-
        # filling the Label input on location select, the server-side
        # fallback handles the case where the cell was created via the
        # API (or restored from a backup) without the editor running.
        if isinstance(loc_name, str) and loc_name and not merged.get("label"):
            merged["label"] = loc_name
        # The resolved dict replaces a geocoded string or an empty pick, so a
        # widget reading ``location`` (its ``timezone`` above all, #351) sees
        # the place the coordinates came from. Only where the widget has a
        # ``location`` option: one that doesn't never asked for the key.
        if "location" in merged:
            merged["location"] = location
    return merged


def _data_root_or_none() -> Path | None:
    """The app's data root, or None outside an app context (unit tests that
    call the pure helpers directly)."""
    try:
        root = current_app.config.get("DATA_ROOT")
    except RuntimeError:
        return None
    return Path(root) if root else None


def _cached_font(font_id: str) -> Font | None:
    """A cached webfont (app/font_cache.py) as the same ``Font`` shape the
    bundled plugins produce, so the page / cell font pickers and the page CSS
    treat it like any other family. ``files`` carries the upright latin faces
    (the ``@font-face`` for every face, italics and other subsets included,
    comes from font_cache.all_font_face_css)."""
    from app import font_cache

    data_root = _data_root_or_none()
    if data_root is None:
        return None
    cached = font_cache.get(data_root, font_id)
    if cached is None:
        return None
    files = {
        str(f.weight): font_cache.local_url(cached.slug, f.file)
        for f in cached.faces
        if f.style == "normal" and f.subset == "latin"
    } or {str(f.weight): font_cache.local_url(cached.slug, f.file) for f in cached.faces}
    return Font(
        id=cached.slug,
        name=cached.family,
        category="",
        weights=tuple(cached.weights),
        files=files,
        plugin_id="font_cache",
    )


def _resolve_font(font_id: str | None, registry: PluginRegistry) -> Font | None:
    """The bundled font for ``font_id``, else a cached webfont by slug or
    family name, else the default. A cached family that has since been deleted
    therefore degrades to the default font rather than failing the render."""
    if font_id:
        font = registry.get_font(font_id)
        if font is not None:
            return font
        cached = _cached_font(font_id)
        if cached is not None:
            return cached
    return registry.get_font("default")


def _cached_code_fonts() -> list[dict[str, str]]:
    """Cached families for the code element sandbox's autolibs list: the
    same ``{id, name}`` shape as the bundled entries, resolved by the same
    ``/fonts/face/<id>.css`` endpoint."""
    from app import font_cache

    data_root = _data_root_or_none()
    if data_root is None:
        return []
    return [{"id": f.slug, "name": f.family} for f in font_cache.list_fonts(data_root)]


# Self-contained (data: URL) @font-face CSS per font, cached. Built from the
# font plugin's woff2 on disk. Used by the code element sandbox, which has no
# network and a ``font-src data:`` CSP, so file-URL @font-face won't load there.
_FONT_FACE_DATAURI_CACHE: dict[str, str] = {}
# Same for cached webfonts, keyed by the cache manifest's mtime so a re-cache
# (new weight added) is picked up without a restart.
_CACHED_FACE_DATAURI: dict[str, tuple[float, str]] = {}


def _cached_face_datauri(font_id: str) -> Any:
    from app import font_cache

    data_root = _data_root_or_none()
    cached = font_cache.get(data_root, font_id) if data_root is not None else None
    if cached is None or data_root is None:
        abort(404)
    stamp = font_cache.mtime(data_root, cached.slug)
    hit = _CACHED_FACE_DATAURI.get(cached.slug)
    if hit is None or hit[0] != stamp:
        hit = (stamp, font_cache.font_face_css_datauri(data_root, cached))
        _CACHED_FACE_DATAURI[cached.slug] = hit
    return current_app.response_class(hit[1], mimetype="text/css")


@bp.get("/fonts/face/<font_id>.css")
def font_face_datauri(font_id: str) -> Any:
    """Self-contained @font-face CSS (woff2 embedded as ``data:`` URLs) for one
    font id, so a code element can use it by family name inside its sandbox.
    Cached; the file list comes from the plugin manifest (not user input)."""
    css = _FONT_FACE_DATAURI_CACHE.get(font_id)
    if css is None:
        reg = current_app.config["PLUGIN_REGISTRY"]
        font = reg.fonts.get(font_id)
        if font is None:
            # Not a bundled id: a cached webfont's slug (app/font_cache.py).
            return _cached_face_datauri(font_id)
        plugin = reg.get(font.plugin_id)
        if plugin is None:
            abort(404)
        entry = next((f for f in plugin.manifest.get("fonts", []) if f.get("id") == font_id), None)
        if entry is None:
            abort(404)
        rules: list[str] = []
        for weight, rel in sorted(entry.get("files", {}).items()):
            try:
                data = (plugin.path / rel).read_bytes()
            except OSError:
                continue
            b64 = base64.b64encode(data).decode("ascii")
            rules.append(
                f"@font-face {{ font-family: '{font.name}'; font-weight: {weight}; "
                f"src: url(data:font/woff2;base64,{b64}) format('woff2'); font-display: block; }}"
            )
        css = "\n".join(rules)
        _FONT_FACE_DATAURI_CACHE[font_id] = css
    return current_app.response_class(css, mimetype="text/css")


def _all_font_face_css(registry: PluginRegistry) -> str:
    """Bundled ``@font-face`` rules plus one per cached webfont face, so a page
    or cell ``font`` naming a cached family resolves in the page CSS (served
    from the local origin; the renderer fetches it over loopback)."""
    from app import font_cache

    css = _font_face_css(registry.fonts)
    data_root = _data_root_or_none()
    if data_root is None:
        return css
    extra = font_cache.all_font_face_css(data_root)
    return f"{css}\n{extra}" if extra else css


def _font_face_css(fonts: dict[str, Font]) -> str:
    """Emit @font-face rules for every loaded font + weight."""
    rules: list[str] = []
    for font in fonts.values():
        for weight, url in font.files.items():
            rules.append(
                "@font-face { "
                f"font-family: '{font.name}'; "
                f"font-weight: {weight}; "
                f"src: url('{url}') format('woff2'); "
                "font-display: block; }"
            )
    return "\n".join(rules)


# Hydration-time hard caps. These bound the page-render budget against
# misbehaving widgets, a single hung fetch shouldn't sink the dashboard.
# Sized to fit inside the renderer's 15s page.goto budget: if hydration
# blows past goto's timeout, Playwright reports a broken navigation and
# the screenshot captures an empty page. Per-widget cap is the safety
# net; the overall cap is what actually fires when an upstream is dead.
# Per-widget cap is deliberately smaller than the overall cap so a
# widget with a 15s HTTP-level timeout can't push the total past the
# overall budget; the executor's shutdown below uses
# ``cancel_futures=True`` so stuck HTTP threads don't hold the
# composer up either.
_HYDRATE_PER_WIDGET_TIMEOUT_S: float = 6.0
_HYDRATE_OVERALL_TIMEOUT_S: float = 12.0
# Max concurrent in-flight widget fetches. Eight is enough for typical
# dashboards (~6 cells) without spawning a thread per cell on giant
# dashboards.
_HYDRATE_MAX_WORKERS: int = 8

# Process-lifetime "last good" cache. When a widget's server.py fetch()
# returns an error dict (or its fetch was cancelled by the hydration
# timeout), the composer falls back to the most recent successful
# result for the same (plugin_id, options, panel size) tuple. Without
# this, the first push of a dashboard with a slow upstream paints a
# "TimeoutError" into the cell; the second push (after the executor's
# straggler completes and writes the on-disk cache) is the workaround
# users found themselves doing manually. Now they don't have to -
# pushes after the first one show stale-but-real data instead of an
# error state. Cleared on process restart, which is fine for fresh
# installs (no fallback available either way).
_LAST_GOOD_DATA: dict[str, Any] = {}


def _last_good_key(
    plugin_id: str,
    options: dict[str, Any],
    panel_w: int,
    panel_h: int,
    placement: str = "",
) -> str:
    """Stable key for ``_LAST_GOOD_DATA``. Same widget at the same panel
    dims with the same options resolves to the same key, so the fallback
    is on-target rather than serving a 1200×1600 result into a tall
    portrait cell.

    A widget that declares ``render.per_placement`` also keys on its
    ``placement``: its payload is fitted to one cell, so another cell's last
    good result is not a fallback for this one.

    A Lineups draw's per-drawing tokens (``_draw``, ``_browse``, see
    :mod:`app.step_items`) are left out: each draw is unique, so keying on them
    would add an entry per draw that never goes, and any earlier drawing of the
    same widget is as good a fallback."""
    if "_draw" in options:
        options = {k: v for k, v in options.items() if k not in ("_draw", "_browse")}
    opts = json.dumps(options, sort_keys=True, default=str)
    key = f"{plugin_id}::{panel_w}x{panel_h}::{opts}"
    return f"{key}::{placement}" if placement else key


def _frame_shapes(page_id: str) -> list[str]:
    """``landscape`` / ``portrait`` / ``square`` for each kind of frame the
    page is on, sorted; empty when the page is unknown or on no frame. An
    unsaved editor copy (the preview cache) wins, as in ``compose``."""
    if not page_id:
        return []
    from app.panel import frame_shapes

    page = current_app.config.get("PREVIEW_CACHE", {}).get(page_id)
    store = current_app.config.get("PAGE_STORE")
    if page is None and store is not None:
        page = store.get(page_id)
    if page is None:
        return []
    return frame_shapes(page, current_app.config.get("DEVICE_REGISTRY"))


def _placement_id(page_id: str, cell_id: str, target_device_id: str = "") -> str:
    """Name one placement: the page, the cell (or canvas element) on it, and
    the device the render is for, as ``page/cell@device``. Empty when the
    page is unknown, so a caller without one adds nothing to ``ctx``."""
    if not page_id or not cell_id:
        return ""
    placement = f"{page_id}/{cell_id}"
    return f"{placement}@{target_device_id}" if target_device_id else placement


def _is_per_placement(plugin_id: str) -> bool:
    """Whether the widget's manifest declares ``render.per_placement``."""
    plugin = _registry().get(plugin_id)
    return bool(plugin and plugin.manifest.get("render", {}).get("per_placement"))


def _parallel_fetch_plugin_data(
    cells_meta: list[dict[str, Any]],
    panel_w: int,
    panel_h: int,
    preview: bool,
    settled: bool | None = None,
    *,
    sample: bool = False,
    fresh: bool = False,
    target_device_id: str = "",
    page_name: str = "",
    page_icon: str = "",
    page_id: str = "",
) -> dict[int, Any]:
    """Run each cell's ``server.py`` fetch() in a worker thread.

    Returns ``{cell_index: data}``. Cells with no plugin or whose plugin
    has no fetch() function are absent from the result (the caller
    treats them as ``None``-data). Cells whose fetch raises or exceeds
    the per-widget timeout get a ``{"error": …}`` payload, matching the
    serial path's failure shape so widget templates keep rendering an
    error state instead of crashing the whole page.
    """
    import concurrent.futures

    indexed: list[tuple[int, str, dict[str, Any], int, int, str]] = []
    sample_results: dict[int, Any] = {}
    for idx, meta in enumerate(cells_meta):
        plugin_id = meta["plugin_id"]
        if not plugin_id:
            continue
        # Sample mode (dev gallery): short-circuit fetch with a hand-
        # written fixture so widgets that need backends (HA, Spotify)
        # still render in /_test/widgets. Widgets without a sample
        # fall through to their real fetch. The gallery's standalone status
        # block cannot stand in for a managed bar: its fetch must receive
        # the orientation derived from the cell and the saved bar options.
        if sample and not meta.get("managed_status_bar"):
            from app.widget_samples import get_sample

            sample_data = get_sample(plugin_id, gallery=True)
            if sample_data is not None:
                sample_results[idx] = sample_data
                continue
        plugin = _registry().get(plugin_id)
        if plugin is None or plugin.server_module is None:
            continue
        if getattr(plugin.server_module, "fetch", None) is None:
            continue
        cell = meta.get("cell") or {}
        cell_w = int(cell.get("w") or 0)
        cell_h = int(cell.get("h") or 0)
        placement = _placement_id(page_id, str(cell.get("id") or idx), target_device_id)
        indexed.append((idx, plugin_id, meta["resolved_options"], cell_w, cell_h, placement))

    if not indexed:
        return sample_results

    # Capture the live Flask app object so worker threads can push
    # ``app.app_context()`` themselves, ``current_app`` is a thread-
    # local proxy and won't follow us off the request thread.
    app = current_app._get_current_object()  # type: ignore[attr-defined]

    def _worker(
        plugin_id: str, options: dict[str, Any], cell_w: int, cell_h: int, placement: str
    ) -> Any:
        with app.app_context():
            return _fetch_plugin_data(
                plugin_id,
                options,
                panel_w,
                panel_h,
                preview,
                settled=settled,
                cell_w=cell_w,
                cell_h=cell_h,
                fresh=fresh,
                target_device_id=target_device_id,
                page_name=page_name,
                page_icon=page_icon,
                placement=placement,
                page_id=page_id,
            )

    results: dict[int, Any] = {}
    # Cells whose result was synthesised by US (executor caught an
    # exception, or the future never completed before the overall
    # timeout) rather than returned by the widget's own ``fetch()``.
    # Only these are candidates for the last-good fallback, a widget
    # that legitimately returns something error-shaped (e.g.
    # ``{"connected": false, "error": "Spotify not connected"}``) is
    # providing real data and must NOT get overridden by a stale prior
    # result.
    synthesised_errors: set[int] = set()
    max_workers = min(_HYDRATE_MAX_WORKERS, len(indexed))
    # Manual pool + try/finally instead of ``with``: the context
    # manager's ``__exit__`` calls ``shutdown(wait=True)`` which blocks
    # until every worker returns, so a stuck HTTP call (upstream API
    # dead, 15s socket timeout) would hold the composer up long past
    # the overall budget and blow Playwright's page.goto downstream.
    # ``cancel_futures=True`` (3.9+) drops queued-but-unstarted work
    # immediately; still-running futures finish in the background but
    # don't hold us up. See v0.64.72 release notes.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    try:
        futures = {
            pool.submit(_worker, plugin_id, options, cw, ch, placement): idx
            for idx, plugin_id, options, cw, ch, placement in indexed
        }
        try:
            for fut in concurrent.futures.as_completed(futures, timeout=_HYDRATE_OVERALL_TIMEOUT_S):
                idx = futures[fut]
                try:
                    results[idx] = fut.result(timeout=_HYDRATE_PER_WIDGET_TIMEOUT_S)
                except Exception as err:
                    logger.warning(
                        "widget hydration failed (cell #%d): %s: %s",
                        idx,
                        type(err).__name__,
                        err,
                    )
                    results[idx] = {"error": f"{type(err).__name__}: {err}"}
                    synthesised_errors.add(idx)
        except concurrent.futures.TimeoutError:
            # Overall budget blew; any unfinished cells get a synthetic
            # error so the widget templates render a clear failure
            # message rather than ``None`` (which most widgets handle
            # as "no data").
            for _fut, idx in futures.items():
                if idx in results:
                    continue
                results[idx] = {
                    "error": "TimeoutError: widget data fetch exceeded the page-render budget"
                }
                synthesised_errors.add(idx)
            logger.warning(
                "page hydration overall timeout (%.1fs); cells still running: %d",
                _HYDRATE_OVERALL_TIMEOUT_S,
                sum(1 for f in futures if not f.done()),
            )
    finally:
        # Non-blocking shutdown: cancel queued work, let in-flight
        # threads finish in the background. Composer returns now.
        pool.shutdown(wait=False, cancel_futures=True)

    # Last-good fallback. Walk each cell's result; if it came back from
    # ``fetch()`` cleanly (whatever its shape, including widget-
    # returned error states), stash it under its (plugin, options,
    # panel) key. If we synthesised the error (executor exception or
    # overall timeout), try to serve the previous successful result.
    for idx, plugin_id, options, _cw, _ch, placement in indexed:
        result = results.get(idx)
        if result is None:
            continue
        key = _last_good_key(
            plugin_id,
            options,
            panel_w,
            panel_h,
            placement if _is_per_placement(plugin_id) else "",
        )
        if idx not in synthesised_errors:
            _LAST_GOOD_DATA[key] = result
            continue
        # ``fresh`` surfaces the real (fresh) result instead of masking a broken
        # reload with a stale last-good render.
        fallback = None if fresh else _LAST_GOOD_DATA.get(key)
        if fallback is not None:
            logger.info("widget hydration fallback to last-good for cell #%d (%s)", idx, plugin_id)
            results[idx] = fallback
    results.update(sample_results)
    return results


def _fetch_plugin_data(
    plugin_id: str,
    options: dict[str, Any],
    panel_w: int,
    panel_h: int,
    preview: bool,
    settled: bool | None = None,
    *,
    cell_w: int = 0,
    cell_h: int = 0,
    fresh: bool = False,
    target_device_id: str = "",
    page_name: str = "",
    page_icon: str = "",
    placement: str = "",
    page_id: str = "",
) -> Any:
    """Call the plugin's server.py fetch() if present. Returns None on miss.

    The call runs inside :func:`app.capabilities.capability_scope` so
    the socket egress hook can match against the widget's declared
    ``requires:`` list. Undeclared widgets get an unrestricted scope
    (legacy behaviour), declared ones get the snapshot the loader
    parsed at discovery.

    ``cell_w`` / ``cell_h`` carry the cell's actual pixel dims, useful
    for widgets that want to request an upstream image at the exact
    size they'll be painted at (e.g. fal_image). Defaults of 0 keep
    existing callers (single-cell preview, sample mode) backwards
    compatible: a plugin treats 0 as "unknown" and falls back to
    ``panel_w``/``panel_h``."""
    from app.capabilities import CapabilityDenied, capability_scope

    plugin = _registry().get(plugin_id)
    if plugin is None or plugin.server_module is None:
        return None
    fetch_fn = getattr(plugin.server_module, "fetch", None)
    if fetch_fn is None:
        return None
    settings_store = current_app.config.get("SETTINGS_STORE")
    settings: dict[str, Any] = {}
    if settings_store is not None:
        settings = settings_store.get_for_runtime(
            "plugins", plugin_id, plugin.manifest.get("settings", [])
        )
    # Server-level home location, used as a fallback when a cell's own
    # latitude/longitude is empty. Saves the user from re-typing the
    # same coordinates on every weather / sky / ai_* widget. Empty
    # string in settings.json means "not set"; the widget treats that
    # as 0.0 and renders an error state. Widgets opt in by reading
    # ctx["home_lat"] / ctx["home_lon"] in their fetch().
    home_lat = 0.0
    home_lon = 0.0
    if settings_store is not None:
        app_section = settings_store.get_section("app") or {}
        try:
            home_lat = float(app_section.get("latitude") or 0.0)
        except (TypeError, ValueError):
            home_lat = 0.0
        try:
            home_lon = float(app_section.get("longitude") or 0.0)
        except (TypeError, ValueError):
            home_lon = 0.0
    # v0.70.0: install identifier propagation. Plugins opt in via their
    # manifest with either ``needs_install_id`` (the raw UUID, for
    # shared-world features like the planned tamagotchi pet or dashboard
    # traveler that need cross-widget correlation) or ``needs_scoped_id``
    # (a per-plugin SHA-256 hash of the install id, so the widget's
    # identity can't be correlated with any other widget's). Plugins
    # that declare neither never see either value.
    manifest = plugin.manifest or {}
    ctx: dict[str, Any] = {
        "panel_w": panel_w,
        "panel_h": panel_h,
        "cell_w": cell_w,
        "cell_h": cell_h,
        "preview": preview,
        "data_dir": str(plugin.data_dir),
        "home_lat": home_lat,
        "home_lon": home_lon,
        # ``app.artwork``: a stable id for this placement's settings (secrets
        # left out), and whether this render is one to act on. A preview is
        # not settled: a widget that paints holds its paid work while the
        # dashboard is being edited; a push, a warm-ahead or an MCP render is.
        "cell_id": cell_id_of(plugin_id, _client_safe_options(plugin_id, options)),
        "settled": (not preview) if settled is None else settled,
    }
    # ``fresh`` (from ?fresh=1 on the probe / render) tells a widget to bypass
    # its own data_dir cache, so an edit to server.py is instantly verifiable.
    # Widgets opt in by checking ctx.get("fresh"); the field is absent otherwise
    # so non-fresh renders are byte-identical to before.
    if fresh:
        ctx["fresh"] = True
    # v0.71.x: per-device rendering. When the push pipeline is fanning
    # this render out to a specific device (multiple bound to the same
    # panel), the compose URL carries ``?device_id=<id>``. Widgets that
    # declare ``render.per_device_id: true`` in their manifest opt in
    # to reading it; other widgets never see the field so shared
    # renders stay identical to what they were before.
    if target_device_id and manifest.get("render", {}).get("per_device_id"):
        ctx["target_device_id"] = target_device_id
    # v0.71.x: expose the containing page's display metadata so widgets
    # like tesserae_status can inherit the dashboard's icon / name for
    # their leading chip. Always populated when the composer knows
    # them; widgets that don't care simply ignore the fields.
    # Which placement this is (page, cell and device), when the caller knows.
    # ``cell_id`` names the settings, so two identical cells on different pages
    # or devices share it; ``placement_id`` tells them apart, for state that
    # belongs to one spot on one screen (a rotation's turn). Absent when the
    # caller has no page, so such renders are unchanged.
    if placement:
        ctx["placement_id"] = placement
    if page_name:
        ctx["page_name"] = page_name
    if page_icon:
        ctx["page_icon"] = page_icon
    # The shapes of the frames the page is on, so a photo widget can match
    # each frame's shape when they differ (a portrait and a landscape frame).
    shapes = _frame_shapes(page_id)
    if shapes:
        ctx["frame_shapes"] = shapes
    install_uuid = current_app.config.get("INSTALL_ID")
    if isinstance(install_uuid, str) and install_uuid:
        if manifest.get("needs_install_id"):
            ctx["install_id"] = install_uuid
        if manifest.get("needs_scoped_id"):
            from app import install_id as _install_id_module

            ctx["widget_scoped_id"] = _install_id_module.scoped_id(install_uuid, plugin_id)
    try:
        with capability_scope(plugin.capabilities):
            return fetch_fn(
                options,
                settings,
                ctx=ctx,
            )
    except CapabilityDenied as err:
        # Capability violations get a tailored message so the cell
        # surfaces "this widget tried something its manifest didn't
        # claim" rather than the generic exception trace.
        logger.warning("plugin %s capability denied: %s", plugin_id, err)
        return {"error": f"Capability denied: {err}"}
    except Exception as err:
        # Surface the failure to the cell instead of failing the whole render.
        logger.warning("plugin %s fetch() raised: %s", plugin_id, err)
        return {"error": f"{type(err).__name__}: {err}"}


# A widget whose data carries ``live_refresh_s`` (2 to 120) is waiting on
# something: a painting in flight, a slow upstream. The editors fetch the cell
# again after that long. For a push the hint is written into the composed page
# as a <meta>, the capture reads it back, and the push pipeline sends the page
# again after the wait (``PushManager`` follow-ups), so a panel gets the finished
# page instead of the one caught mid-work.
REFRESH_HINT_MIN_S: Final = 2
REFRESH_HINT_MAX_S: Final = 120


def refresh_hint_s(items: Iterable[Mapping[str, Any]]) -> int:
    """The longest ``live_refresh_s`` among the items' widget data, clamped to
    the allowed window; 0 when nothing is waiting."""
    best = 0
    for item in items:
        data = item.get("data") if isinstance(item, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        try:
            wait = int(float(data.get("live_refresh_s") or 0))
        except (TypeError, ValueError):
            continue
        if wait > 0:
            best = max(best, min(REFRESH_HINT_MAX_S, max(REFRESH_HINT_MIN_S, wait)))
    return best


def pending_hint(items: Iterable[Mapping[str, Any]]) -> int:
    """How many pieces of work the items' widgets say are still pending
    (``live_pending`` in their data): what a warm-ahead learns its seconds
    per item from. 0 when nothing says."""
    total = 0
    for item in items:
        data = item.get("data") if isinstance(item, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        try:
            total += max(0, int(float(data.get("live_pending") or 0)))
        except (TypeError, ValueError):
            continue
    return min(total, 10_000)


def _hydrate_page(
    page_dict: dict[str, Any],
    *,
    preview: bool = False,
    settled: bool | None = None,
    sample: bool = False,
    fresh: bool = False,
    locale: str | None = None,
) -> dict[str, Any]:
    """Resolve options, fonts, server-side data, and visual layout.

    ``locale`` forces the render language, used by the dev ``/_test/*``
    preview surfaces' language picker. Left ``None`` (or ``""``) it
    resolves exactly as production does: the target device's own
    override, then the app-wide default, then the host locale (see
    ``_resolve_page_locale``)."""
    registry = _registry()
    locale = locale or _resolve_page_locale(page_dict)
    page_font = _resolve_font(page_dict.get("font"), registry)
    page_font_family = page_font.name if page_font else "system-ui"
    # Default to ``light`` when no per-page override is set so the
    # template can render ``page.theme`` unconditionally.
    if not page_dict.get("theme"):
        page_dict = {**page_dict, "theme": "light"}
    # Same for the orthogonal style axis, fall back to ``standard``
    # so the template can render ``page.style`` unconditionally.
    if not page_dict.get("style"):
        page_dict = {**page_dict, "style": "standard"}

    gap = int(page_dict.get("gap", 0) or 0)
    # ``gap`` is the visible matting strip the user sees. Make it look
    # identical whether between two cells or between a cell and the panel
    # edge: outer edges inset by gap/2, inner edges by gap/4 (so two facing
    # insets sum to gap/2).
    outer_pad = gap // 2
    inner_pad = gap // 4
    corner_radius = int(page_dict.get("corner_radius", 0) or 0)
    panel_w = int(page_dict["panel"]["w"])
    panel_h = int(page_dict["panel"]["h"])

    # Auto-rotate/scale cells if the saved layout doesn't match the
    # current panel orientation (e.g. dashboard designed for landscape
    # is being rendered for a flipped-to-portrait panel).
    from app.panel import (  # local import: avoid cycle
        fit_cells_to_panel,
        strip_overlay_from_options,
        strip_side,
    )

    raw_coords = [(int(c["x"]), int(c["y"]), int(c["w"]), int(c["h"])) for c in page_dict["cells"]]
    # v0.71.1: the auto-managed status bar cell is orientation-fixed
    # (always on its own edge of the target). Without this hint,
    # fit_cells_to_panel's 90° rotation puts a top bar on the right edge
    # of a portrait panel.
    status_bar_id = page_dict.get("status_bar_cell_id")
    top_strip_index: int | None = None
    if status_bar_id:
        for i, c in enumerate(page_dict["cells"]):
            if c.get("id") == status_bar_id:
                top_strip_index = i
                break
    # #639: the bar's edge comes from the shape of its stored cell, and
    # the widget is told the same, so the drawing can never disagree with
    # the layout (an option changed somewhere that does not re-lay the
    # cells out would otherwise draw a column inside a row). An overlaid
    # bar is drawn over the other cells, which then take the whole panel.
    strip_overlay = False
    if top_strip_index is not None:
        strip_cell = page_dict["cells"][top_strip_index]
        side = strip_side(raw_coords[top_strip_index])
        strip_options = dict(strip_cell.get("options") or {})
        strip_overlay = strip_overlay_from_options(strip_options)
        if str(strip_options.get("mode") or "bar") == "bar":
            strip_options["orientation"] = "horizontal" if side == "top" else "vertical"
            if side != "top":
                strip_options["bar_side"] = side
            cells_in = list(page_dict["cells"])
            cells_in[top_strip_index] = {**strip_cell, "options": strip_options}
            page_dict = {**page_dict, "cells": cells_in}
    fitted = fit_cells_to_panel(
        raw_coords,
        panel_w,
        panel_h,
        top_strip_index=top_strip_index,
        strip_overlay=strip_overlay,
    )
    page_dict = {
        **page_dict,
        "cells": [
            {**cell, "x": nx, "y": ny, "w": nw, "h": nh}
            for cell, (nx, ny, nw, nh) in zip(page_dict["cells"], fitted, strict=True)
        ],
    }

    # First pass: assemble the layout, font, options for each cell
    # synchronously. These are all in-memory operations (registry
    # lookups); the slow part, server-side widget data fetches, is
    # split out so it can run in parallel below.
    cells_meta: list[dict[str, Any]] = []
    for cell in page_dict["cells"]:
        cell_font = _resolve_font(cell["font"], registry) if cell.get("font") else page_font
        cell_font_family = cell_font.name if cell_font else page_font_family
        plugin_id = cell.get("plugin") or None
        plugin = registry.get(plugin_id) if plugin_id else None
        resolved_options = (
            _resolved_options(plugin_id, cell.get("options", {})) if plugin_id else {}
        )
        full_bleed = bool(plugin and plugin.manifest.get("render", {}).get("full_bleed"))
        # Per-cell padding override wins over both the page-level gap
        # and the ``full_bleed`` manifest flag when set (r/eink launch
        # feedback: users wanted per-cell breathing-room control
        # without touching the page gap that other cells share).
        pad_override = cell.get("padding_override")
        if isinstance(pad_override, int) and pad_override >= 0:
            left_pad = top_pad = right_pad = bottom_pad = pad_override
        else:
            # Full-bleed widgets (e.g. the tesserae_status bar) drop the
            # OUTER padding: any cell edge that touches the panel wall
            # renders at zero, so the widget goes edge-to-edge on those
            # sides. Inner padding (matting between this cell and a
            # neighbouring cell) still applies, so the user's gap slider
            # stays visible around the widgets that sit below or beside
            # the bar. Without this the 48 px bar either eats 3/4 of its
            # own height at large gaps (pre-v0.71.1) or has no visible
            # matting anywhere (v0.71.1's skip-everything shortcut).
            outer_left = 0 if full_bleed else outer_pad
            outer_top = 0 if full_bleed else outer_pad
            outer_right = 0 if full_bleed else outer_pad
            outer_bottom = 0 if full_bleed else outer_pad
            left_pad = outer_left if cell["x"] == 0 else inner_pad
            top_pad = outer_top if cell["y"] == 0 else inner_pad
            right_pad = outer_right if cell["x"] + cell["w"] == panel_w else inner_pad
            bottom_pad = outer_bottom if cell["y"] + cell["h"] == panel_h else inner_pad
        layout = {
            "x": cell["x"] + left_pad,
            "y": cell["y"] + top_pad,
            "w": max(1, cell["w"] - left_pad - right_pad),
            "h": max(1, cell["h"] - top_pad - bottom_pad),
        }
        cells_meta.append(
            {
                "cell": cell,
                "plugin_id": plugin_id,
                "resolved_options": resolved_options,
                "managed_status_bar": (
                    plugin_id == "tesserae_status"
                    and status_bar_id is not None
                    and cell.get("id") == status_bar_id
                ),
                "layout": layout,
                "font_family": cell_font_family,
                "full_bleed": full_bleed,
                # Widget-manifest default tap action (issue #49); the
                # per-cell ``on_tap`` override wins at emission time.
                "manifest_on_tap": plugin.manifest.get("on_tap") if plugin else None,
            }
        )

    # Second pass: fetch widget data in parallel. Before this, slow
    # upstreams (Open-Meteo, GitHub, …) added up, six 15s timeouts
    # in series is 90s, blowing past Playwright's navigation budget
    # and surfacing as a blank/timeout PNG. Workers share the Flask
    # app context the caller holds so each fetch can still read
    # SETTINGS_STORE / plugin registry from current_app.
    data_by_cell_index: dict[int, Any] = _parallel_fetch_plugin_data(
        cells_meta,
        panel_w,
        panel_h,
        preview,
        settled=settled,
        sample=sample,
        fresh=fresh,
        target_device_id=str(page_dict.get("target_device_id") or ""),
        page_name=str(page_dict.get("name") or ""),
        page_icon=str(page_dict.get("icon") or ""),
        page_id=str(page_dict.get("id") or ""),
    )

    # #243: remember when a widget says its own output goes stale, so the
    # status path can wake the panel then instead of on a blind grid.
    # Previews and sample renders are excluded: they are not what any
    # device is showing.
    # A per-device render names its device; a shared push render is fanned
    # out to every device on the panel group, so the hint is recorded for
    # each of them (the compose route lists them as ``hint_device_ids``).
    if not preview and not sample:
        _devices_for_hint = [str(page_dict.get("target_device_id") or "")]
        if not _devices_for_hint[0]:
            _devices_for_hint = [str(d) for d in page_dict.get("hint_device_ids") or [] if d]
        if _devices_for_hint:
            _hints = widget_next_change.collect(data_by_cell_index)
            _now = time.time()
        for _device_for_hint in _devices_for_hint:
            try:
                widget_next_change.record(
                    current_app._get_current_object(),  # type: ignore[attr-defined]
                    _device_for_hint,
                    _hints,
                    now=_now,
                )
            except Exception:
                logger.exception("compose: next-change hint failed for %s", _device_for_hint)

    cells_out: list[dict[str, Any]] = []
    for idx, meta in enumerate(cells_meta):
        cell = meta["cell"]
        plugin_id = meta["plugin_id"]
        plugin = registry.get(plugin_id) if plugin_id else None
        cells_out.append(
            {
                **cell,
                **meta["layout"],
                "plugin": plugin_id or "",
                # Redacted for the browser: the server-side fetch above already
                # ran against the full option set, so anything secret can be
                # dropped before it reaches the DOM (#234).
                "options": _client_safe_options(plugin_id, meta["resolved_options"]),
                "data": data_by_cell_index.get(idx),
                "font_family": meta["font_family"],
                "full_bleed": meta["full_bleed"],
                # #639: the status bar drawn over the other cells; the
                # template lifts it above them.
                "overlay": bool(strip_overlay and cell.get("id") == status_bar_id),
                # Locales contract (see docs/widgets.md#locales-strings):
                # every cell renders in the same page-level locale, and
                # gets its own widget's resolved strings map, {} for a
                # widget that hasn't opted into ``locales`` -- ctx.t()
                # then falls through to client.js's own hardcoded text.
                "locale": locale,
                "strings": plugin.strings_for(locale) if plugin else {},
                # Name of the switched-off widget this cell uses, "" otherwise;
                # composer.js paints a placeholder instead of importing it.
                "disabled_name": _disabled_name(plugin_id, registry),
                # Touch attributes (issue #49): stamped on the cell
                # container so the render-time extractor picks the whole
                # cell up as a region. Cell override wins over the
                # widget-manifest default.
                "on_tap_attr": _touch_attr(cell.get("on_tap"), meta["manifest_on_tap"]),
                "on_swipe_attr": _touch_attr(cell.get("on_swipe"), None),
                "on_slide_attr": _touch_attr(cell.get("on_slide"), None),
            }
        )

    return {
        **page_dict,
        "cells": cells_out,
        "font_family": page_font_family,
        "font_face_css": _all_font_face_css(registry),
        "corner_radius": corner_radius,
        "locale": locale,
        "refresh_s": refresh_hint_s(cells_out),
        "pending": pending_hint(cells_out),
    }


def _panel_override(w: str | None, h: str | None) -> tuple[int, int] | None:
    """Parse ?w=&h= into clamped panel dims, or None if absent/invalid."""
    if not w or not h:
        return None
    try:
        pw, ph = int(w), int(h)
    except ValueError:
        return None
    if pw < 1 or ph < 1:
        return None
    return min(pw, 10000), min(ph, 10000)


def _crop_layout(e: Any) -> dict[str, float] | None:
    """Footprint geometry for a cropped widget, or ``None`` when uncropped.

    Crop separates the widget's render box (``e.x/y/w/h``) from its painted
    footprint (the kept rectangle). The widget still renders at full size in an
    inner box (``ix``/``iy`` offset); the footprint (``fx/fy/fw/fh``) clips it,
    so the trimmed edges are dropped and the freed space is reclaimed, all
    undistorted. Mirrors the editor's ``footprint()``."""
    crop = getattr(e, "crop", None)
    if crop is None or not any([crop.top, crop.right, crop.bottom, crop.left]):
        return None
    left, right = crop.left / 100, crop.right / 100
    top, bottom = crop.top / 100, crop.bottom / 100
    sw = max(0.05, 1 - left - right)
    sh = max(0.05, 1 - top - bottom)
    return {
        "fx": e.x + left * e.w,
        "fy": e.y + top * e.h,
        "fw": e.w * sw,
        "fh": e.h * sh,
        "ix": -left * e.w,
        "iy": -top * e.h,
    }


def _slider_value_now(e: Any, registry: PluginRegistry) -> float:
    """The value a touch primitive is painted at. A slider bound to a bare
    light, fan, cover or media player is painted at that entity's level in
    the slider's own range (:func:`app.overlay_sync.slider_level`, #781);
    everything else, and any slider whose entity cannot be read, keeps the
    saved ``value_now``."""
    saved = float(e.value_now)
    if e.kind != "slider" or not e.value_key:
        return saved
    from app.overlay_sync import slider_key, slider_level

    if slider_key(e.value_key, e.value_min, e.value_max) == e.value_key:
        return saved  # not a level entity: no Home Assistant call at all
    plugin = registry.get("ha_core")
    mod = getattr(plugin, "server_module", None) if plugin is not None else None
    if mod is None or not getattr(mod, "is_configured", lambda: False)():
        return saved
    level = slider_level(e.value_key, e.value_min, e.value_max, mod.get_state)
    return saved if level is None else level


def _build_canvas_els(
    els: list[Any],
    cw: int,
    ch: int,
    *,
    target_device_id: str = "",
    page_id: str = "",
    fresh: bool = False,
    sample_widgets: bool = False,
    preview: bool = True,
) -> list[dict[str, Any]]:
    """Shape a canvas's elements for ``panels_compose.html``: decorations pass
    their raw props (drawn client-side), widget elements get resolved options +
    fetched data (sample fallback), all in the authored ``cw x ch`` space.

    ``target_device_id`` is threaded to each widget fetch so per-device widgets
    (``tesserae_status`` battery / signal) reflect the panel receiving this
    render rather than a min-across-all-devices aggregate. The grid path carries
    this through ``page_dict["target_device_id"]``; canvas needs it passed in
    because :func:`_render_canvas` fetches server-side here.

    ``fresh`` (from ``?fresh=1``) skips the last-good fallback and sets
    ``ctx["fresh"]`` on each widget fetch, mirroring the grid path.

    ``preview`` says whether this render is headed for a panel, and reaches
    each widget as ``ctx["preview"]``. Defaults to True so a caller that
    doesn't know (the standalone canvas route) is treated as a look, not a
    paint: a widget that advances state per render should move for the panel,
    not for someone opening the editor (#209)."""
    from app.widget_samples import get_sample

    # Locales contract (docs/widgets.md#locales-strings): one locale for
    # every widget element on this canvas, same "resolve once, not per
    # element" rule the grid path follows.
    locale = _resolve_locale_for_device_id(target_device_id)
    registry = _registry()
    # Whether the target panel's framebuffer shows this canvas upright; on a
    # turned frame buttons leave the touch-v3 spec and are painted here (#343).
    upright = _device_wire_is_upright(target_device_id)

    # Dedupe fetches across elements that resolve to the same widget +
    # options: a canvas often has several data primitives (temp, humidity,
    # wind) bound to the SAME weather widget, plus maybe the widget itself.
    # Fetching once per (widget, resolved-options) means one upstream call,
    # not one per element. Keyed on resolved options (not raw) so an
    # element inheriting the app-level location shares with one that picked
    # the same place explicitly.
    fetch_memo: dict[str, Any] = {}

    def _shared_fetch(
        plugin_id: str, opts: dict[str, Any], cell_w: int, cell_h: int, element_id: str
    ) -> Any:
        placement = _placement_id(page_id, element_id, target_device_id) or element_id
        memo_key = f"{plugin_id}::{json.dumps(opts, sort_keys=True, default=str)}"
        # A widget that fits its payload to its placement (or keeps a turn per
        # placement) must not share one fetch with another element; ordinary
        # data sources still do.
        if _is_per_placement(plugin_id):
            memo_key += f"::{placement}::{cell_w}x{cell_h}"
        if memo_key in fetch_memo:
            return fetch_memo[memo_key]
        try:
            fetched = _fetch_plugin_data(
                plugin_id,
                opts,
                cw,
                ch,
                preview=preview,
                cell_w=cell_w,
                cell_h=cell_h,
                fresh=fresh,
                target_device_id=target_device_id,
                placement=placement,
                page_id=page_id,
            )
        except Exception:
            fetched = None
        fetch_memo[memo_key] = fetched
        return fetched

    def _resolve_source(
        plugin_id: str, raw_options: dict[str, Any], cell_w: int, cell_h: int, element_id: str
    ) -> tuple[dict[str, Any], Any, str]:
        """Resolve options + fetch, classifying the result as ``live`` (real
        fetch), ``sample`` (demo fallback because nothing was configured), or
        ``error``. The classification is carried into the DOM so the render
        report can tell the agent which it got."""
        if sample_widgets:
            # Unconfigured widget elements in Tess's preview must never read live data.
            return raw_options, get_sample(plugin_id, gallery=True), "sample"
        opts = _resolved_options(plugin_id, raw_options)
        data = _shared_fetch(plugin_id, opts, cell_w, cell_h, element_id)
        if isinstance(data, dict) and not data.get("error"):
            return opts, data, "live"
        if not _location_configured(raw_options):
            sample = get_sample(plugin_id)
            if isinstance(sample, dict):
                return opts, sample, "sample"
        return opts, data, "error"

    def _resolve_url_source(url: str, headers: dict[str, str]) -> tuple[Any, str]:
        """Fetch a raw URL data source for a code element through the SSRF
        guard, classifying as ``live`` (parsed JSON) or ``error``. The parsed
        body is delivered as-is at ``ctx.data[name]``; on failure an
        ``{"error": ...}`` payload is delivered so the element can show it."""
        from app.net_guard import BlockedURLError, fetch_json

        try:
            return fetch_json(url, headers=headers or None), "live"
        except BlockedURLError as err:
            return {"error": str(err)}, "error"
        except Exception as err:  # network / decode / size-cap
            return {"error": f"{type(err).__name__}: {err}"}, "error"

    def _apply_binds(el: Any, out: dict[str, Any]) -> None:
        """Evaluate an element's live data bindings and patch its props in place,
        so a bound shape reflects data on this render (see :mod:`app.bindings`).
        Each binding fetches through the shared memo, so a shape bound to the same
        widget as a data element on the canvas costs no extra fetch."""
        for b in getattr(el, "bind", None) or []:
            if not b.source:
                continue
            _, bdata, _ = _resolve_source(b.source, b.options, el.w, el.h, el.id)
            patch = apply_binding(b, bdata)
            if patch:
                out.update(patch)

    els_out: list[dict[str, Any]] = []
    for e in els:
        if e.visible is False:
            continue
        if e.kind == "data":
            # Data primitive: fetch its source widget's data (sample fallback),
            # same path a widget uses, so the field resolves at render time.
            ddata: Any = None
            dsrc = "none"
            if e.source:
                _, ddata, dsrc = _resolve_source(e.source, e.options, e.w, e.h, e.id)
            els_out.append(
                {
                    "id": e.id,
                    "kind": "data",
                    "source": e.source,
                    "field": e.field,
                    "display": e.display,
                    "format": e.format,
                    "unit": e.unit,
                    "precision": e.precision,
                    "label": e.label,
                    "color": e.color,
                    "align": e.align,
                    "size": e.size,
                    "opacity": e.opacity,
                    "rotate": e.rotate,
                    "x": e.x,
                    "y": e.y,
                    "w": e.w,
                    "h": e.h,
                    "data": ddata,
                    "data_source": dsrc,
                }
            )
            _apply_binds(e, els_out[-1])
            _stamp_touch(els_out[-1], e)
            continue
        if e.kind == "code":
            # Author HTML/CSS/JS fed by ANY number of widgets' data primitives.
            # Resolve each named source server-side (same shared fetch as data
            # elements, deduped), so the client renderer injects them as
            # ctx.data[name] into a scripts-enabled but origin-less,
            # network-blocked sandbox. The data is delivered, never fetched from
            # inside the frame.
            from app.state.panel_store import CodeSource

            srcs = list(getattr(e, "sources", None) or [])
            # Legacy single-source form: a bare ``source`` becomes one source.
            if e.source and not any(s.key == e.source for s in srcs):
                srcs.insert(0, CodeSource(key=e.source, options=e.options, name=e.source))
            cdata: dict[str, Any] = {}
            csrc = "none"
            for s in srcs:
                if getattr(s, "url", ""):
                    # Raw URL source: fetch server-side through the SSRF guard
                    # and deliver the parsed JSON directly at ctx.data[name].
                    sdata, sstate = _resolve_url_source(s.url, getattr(s, "headers", {}) or {})
                    cdata[s.name or "data"] = sdata
                elif s.key:
                    _, sdata, sstate = _resolve_source(s.key, s.options, e.w, e.h, e.id)
                    cdata[s.name or s.key] = sdata
                else:
                    continue
                # Roll up a single status: live if any is live, else the first.
                if csrc == "none" or sstate == "live":
                    csrc = sstate
            els_out.append(
                {
                    "id": e.id,
                    "kind": "code",
                    "sources": [s.model_dump() for s in srcs],
                    "field": e.field,
                    "html": e.html,
                    "css": e.css,
                    "js": e.js,
                    # The element's own options, read in the sandbox as
                    # ``ctx.options``. Without this key every config input
                    # declared with ``slot: "options"`` rendered in the form and
                    # saved into the document, then reached the render as ``{}``:
                    # the input appeared to work and silently did nothing. Only
                    # a source's options travelled, and those go to the widget
                    # fetch, not to the author's code.
                    "options": e.options or {},
                    # Carried through so the sandbox can honour an opt-out of
                    # library/font auto-injection (decorate.js infers what to
                    # inline from the code itself; false means inline nothing).
                    "autolibs": e.autolibs,
                    # Explicit icon opt-in; None means "infer", which is what
                    # every element built before this field did.
                    "icons": e.icons,
                    "opacity": e.opacity,
                    "rotate": e.rotate,
                    "x": e.x,
                    "y": e.y,
                    "w": e.w,
                    "h": e.h,
                    "data": cdata,
                    "data_source": csrc,
                }
            )
            _stamp_touch(els_out[-1], e)
            continue
        if e.kind and e.kind != "widget":
            deco: dict[str, Any] = {
                "id": e.id,
                "kind": e.kind,
                "color": e.color,
                "fill": e.fill,
                "stroke": e.stroke,
                "radius": e.radius,
                "icon": e.icon,
                "weight": e.weight,
                "text": e.text,
                "align": e.align,
                "size": e.size,
                "html": e.html,
                "css": e.css,
                "opacity": e.opacity,
                "rotate": e.rotate,
                "x": e.x,
                "y": e.y,
                "w": e.w,
                "h": e.h,
                "data_source": "static",
            }
            if e.kind in PRIMITIVE_KINDS:
                # A touch-v3 primitive carries its own content: the caption, the
                # switch position, the value the slider / stepper sits at. The
                # firmware reads these from the wire spec, but the renderer needs
                # them too now that it draws the control for panels that don't
                # (#228), and they're inert on the kinds that ignore them.
                deco.update(
                    {
                        "label": e.label,
                        "state": e.state,
                        "value_key": e.value_key,
                        "axis": e.axis,
                        "value_min": e.value_min,
                        "value_max": e.value_max,
                        "value_step": e.value_step,
                        "value_now": _slider_value_now(e, registry),
                        # Whether the firmware will draw it: only primitives the
                        # frame spec carries. The rest (a button with no action)
                        # are painted here even for a device that draws its own
                        # controls, or they vanish from the panel (#343).
                        "t3_owned": is_spec_primitive(e, upright=upright),
                    }
                )
            els_out.append(deco)
            _apply_binds(e, els_out[-1])
            _stamp_touch(els_out[-1], e)
            continue
        item: dict[str, Any] = {
            "id": e.id,
            "kind": "widget",
            "widget": e.widget,
            "fragment": e.fragment or "full",
            "rotate": e.rotate,
            "opacity": e.opacity,
            "parts": [p.model_dump() for p in e.parts],
            "crop_layout": _crop_layout(e),
            "x": e.x,
            "y": e.y,
            "w": e.w,
            "h": e.h,
            "options": {},
            "data": None,
            "data_source": "none",
            "locale": locale,
            "strings": {},
        }
        if e.widget:
            opts, data, wsrc = _resolve_source(e.widget, e.options, e.w, e.h, e.id)
            item["options"] = opts
            item["data"] = data
            item["data_source"] = wsrc
            plugin = registry.get(e.widget)
            item["strings"] = plugin.strings_for(locale) if plugin else {}
            item["disabled_name"] = _disabled_name(e.widget, registry)
        _apply_binds(e, item)
        _stamp_touch(item, e)
        els_out.append(item)
    return els_out


def _device_wire_is_upright(device_id: str) -> bool:
    """:func:`app.touch_spec.wire_is_upright` for a device id; True when there
    is no such device (a preview), where nothing is device-drawn anyway."""
    devices = current_app.config.get("DEVICE_REGISTRY")
    device = devices.devices.get(device_id) if devices is not None and device_id else None
    if device is None:
        return True
    return wire_is_upright(getattr(device, "panel", None) or {})


def device_draws_touch_primitives(device_id: str) -> bool:
    """Whether the panel receiving this render draws touch-v3 primitives itself.

    True only for a device advertising protocol v2 (device-owned touch), the
    same capability :mod:`app.push` gates frame patches on. Those panels hit-test
    and draw button / switch / slider / stepper locally, so the composition
    leaves their rects blank; everywhere else nothing would ever fill that rect,
    so the renderer paints the control (#228). An unknown device, a device that
    has never advertised ``proto``, or no device at all all answer False: the
    honest default is to paint, since an unwanted control is visible and a
    missing one is not.
    """
    if not device_id:
        return False
    status_cache = current_app.config.get("DEVICE_STATUS") or {}
    status = status_cache.get(device_id) if isinstance(status_cache, dict) else None
    proto = status.get("proto") if isinstance(status, dict) else None
    v = proto.get("v") if isinstance(proto, dict) else None
    return isinstance(v, int) and not isinstance(v, bool) and v >= 2


def _render_canvas(
    layout: Any,
    *,
    target_w: int,
    target_h: int,
    target_device_id: str = "",
    page_id: str = "",
    fresh: bool = False,
    sample_widgets: bool = False,
    preview: bool = True,
    live: dict[str, Any] | None = None,
) -> str:
    """Render a canvas layout (authored at ``layout.w x layout.h``) scaled to fit
    a ``target_w x target_h`` panel, aspect preserved and centred. When the
    authored size already matches the target the scale is 1 (no transform).

    ``target_device_id`` names which bound device this render is for, so
    per-device widgets (``tesserae_status``) resolve to that device's telemetry.
    ``fresh`` bypasses widget-data caches (see :func:`_build_canvas_els`).

    Touch-v3 primitives are left blank only when this render is a frame for a
    panel that draws them itself: ``preview`` renders (the editor iframe, hover
    thumbnails, the MCP render loop) always paint the control, since a preview
    is a look at the design rather than the bytes a panel receives."""
    cw = max(1, int(layout.w))
    ch = max(1, int(layout.h))
    scale = min(target_w / cw, target_h / ch)
    if scale <= 0:
        scale = 1.0
    ox = round((target_w - cw * scale) / 2)
    oy = round((target_h - ch * scale) / 2)
    registry = current_app.config["PLUGIN_REGISTRY"]
    font = _resolve_font(layout.font or None, registry)
    els = _build_canvas_els(
        layout.els,
        cw,
        ch,
        target_device_id=target_device_id,
        page_id=page_id,
        fresh=fresh,
        sample_widgets=sample_widgets,
        preview=preview,
    )
    return render_template(
        "panels_compose.html",
        els=els,
        refresh_s=refresh_hint_s(els),
        pending=pending_hint(els),
        cw=cw,
        ch=ch,
        w=target_w,
        h=target_h,
        scale=scale,
        ox=ox,
        oy=oy,
        theme=layout.theme or "light",
        style=layout.style or "standard",
        font_family=font.name if font else "system-ui, sans-serif",
        locale=_resolve_locale_for_device_id(target_device_id),
        bg=layout.bg or "",
        bg_image=layout.bg_image or "",
        bg_fit=layout.bg_fit or "cover",
        font_face_css=_all_font_face_css(registry),
        code_fonts=[{"id": f.id, "name": f.name} for f in registry.fonts.values()]
        + _cached_code_fonts(),
        device_draws_touch=not preview and device_draws_touch_primitives(target_device_id),
        live=live,
    )


@bp.get("/compose/_measure")
def compose_measure() -> str:
    """A minimal loopback page that loads every widget font and exposes
    ``window.__measure(items)`` for the MCP ``measure_text`` helper. Screenshotted
    by nobody; the headless inspector navigates here and evaluates the measure
    function so an agent can size a box to its content (preventing text clipping).
    Path is static under ``/compose/`` so it wins over ``/compose/<page_id>`` and
    skips the login gate like the other composer render targets."""
    registry = current_app.config["PLUGIN_REGISTRY"]
    return render_template("panels_measure.html", font_face_css=_all_font_face_css(registry))


@bp.get("/compose/_overlay_atlas")
def compose_overlay_atlas() -> str:
    """A minimal loopback strip of glyphs for the overlay atlas
    rasterizer (hybrid render mode): each character of the requested
    charset in one Inter span, measured and cropped by
    ``app.overlay_sync``. Rendering through the same browser + font
    stack as compositions keeps overlay text pixel-identical to the
    baked-in render. Static path under ``/compose/`` so it skips the
    login gate like the other render targets (loopback only)."""
    from markupsafe import escape

    try:
        px = max(8, min(200, int(request.args.get("px", "32"))))
        weight = 700 if int(request.args.get("weight", "400")) >= 600 else 400
    except ValueError:
        abort(400)
    chars = request.args.get("chars") or ""
    # Cap is a loopback-only sanity bound, not a UX limit. The touch-v3 atlas
    # charset (printable ASCII + °) is 96 glyphs; a 64 cap silently 400'd every
    # touch atlas build, dropping text labels from the frame spec.
    if not chars or len(chars) > 256:
        abort(400)
    registry = current_app.config["PLUGIN_REGISTRY"]
    spans = "".join(f'<span data-ch="{escape(ch)}">{escape(ch)}</span>' for ch in chars)
    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        f"{_all_font_face_css(registry)}"
        "body{margin:0;background:#fff}"
        "#strip{display:flex;align-items:flex-start;font-family:'Inter',sans-serif;"
        f"font-size:{px}px;font-weight:{weight};line-height:1.2;white-space:pre;color:#000}}"
        "#strip span{display:inline-block}"
        f"</style></head><body><div id='strip'>{spans}</div>"
        # The renderer waits on this flag before it captures, as for a compose
        # render. Without it every atlas build sat out the full 25 s timeout.
        "<script>window.__tesseraeComposed = true;</script></body></html>"
    )


def _push_fanout_device_ids(
    page: Page, devices: Any, settings: Any, panel_w: int, panel_h: int
) -> list[str]:
    """Bound device ids a shared push render at ``panel_w x panel_h`` is
    fanned out to, so a widget's ``next_change_at`` (#243) can be recorded
    for each of them. A shared render carries no ``?device_id``: only pages
    with a per-device widget fan out per device, every other push renders
    once per panel group and copies the frame to each member.

    Matched on dims because a page bound to panels of different sizes gets
    one compose per group; a group whose dims do not match this render is
    rendered separately and records its own hint. Falls back to every bound
    device when no group matches (a ``?w=&h=`` override), where over-
    declaring costs at most one extra re-render."""
    if devices is None or not getattr(page, "device_ids", None):
        return []
    try:
        groups = panel_groups_for_push(page, devices, settings)
    except Exception:
        logger.debug("compose: panel groups for hint fan-out failed", exc_info=True)
        return [str(d) for d in page.device_ids]
    matched = [dids for panel, dids in groups if (panel.w, panel.h) == (panel_w, panel_h)]
    if matched:
        return [str(d) for dids in matched for d in dids]
    return [str(d) for d in page.device_ids]


def _bound_device_for_group(
    page: Page, devices: Any, gamut: str, width: int, height: int
) -> Any | None:
    """The page's bound display whose panel has ``gamut`` at ``width`` x
    ``height``, or ``None`` when no bound display matches (the caller then
    previews the palette without a display)."""
    from app.panel import device_panel
    from app.quantizer import canonicalise_gamut

    wanted = canonicalise_gamut(gamut)
    for did in getattr(page, "device_ids", None) or []:
        device = devices.get(did) if devices is not None else None
        panel = device_panel(device) if device is not None else None
        if panel is None:
            continue
        if (panel.w, panel.h) == (width, height) and (
            canonicalise_gamut(str(getattr(panel, "gamut", "") or "")) == wanted
        ):
            return device
    return None


def _preview_target_device(page: Page, devices: Any) -> str:
    """First bound device id that exists in the registry, or ``""``.

    A non-push preview render (the dashboards-list hover thumbnail, the live
    compose iframe) carries no ``?device_id``. Without a target, per-device
    widgets like ``tesserae_status`` fall back to a min-across-all-devices
    aggregate, so the preview shows the wrong (worst) battery / signal. Picking
    the page's first bound device makes the preview show a real device instead."""
    if devices is None:
        return ""
    for did in getattr(page, "device_ids", None) or []:
        if devices.devices.get(did) is not None:
            return str(did)
    return ""


# Live mode poll interval, in seconds. Every poll runs each widget's fetch, and
# only some widgets cache their upstream call, so the default stays gentle and
# ``?interval=`` cannot go below the floor.
LIVE_INTERVAL_DEFAULT_S: Final = 30
LIVE_INTERVAL_MIN_S: Final = 5
LIVE_INTERVAL_MAX_S: Final = 3600


def _live_rev(page_dict: dict[str, Any]) -> str:
    """A token that changes whenever the stored dashboard does. A live page
    holds the one it was served with and reloads itself when a poll answers
    with another, so an edit in the editor reaches the screen without anyone
    touching the browser. Data never enters it: fresh data is applied in place."""
    blob = json.dumps(page_dict, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _live_config(rev: str) -> dict[str, Any]:
    """What the live page needs to run: its revision and how often to poll."""
    try:
        interval = int(request.args.get("interval") or LIVE_INTERVAL_DEFAULT_S)
    except ValueError:
        interval = LIVE_INTERVAL_DEFAULT_S
    return {
        "rev": rev,
        "interval": max(LIVE_INTERVAL_MIN_S, min(LIVE_INTERVAL_MAX_S, interval)),
    }


def _live_data_response(rev: str, items: Iterable[Mapping[str, Any]]) -> Response:
    """The ``?live=data`` poll answer: the dashboard's revision and, per
    element, what the page needs to repaint it. A widget carries its fetched
    data; every other canvas element carries its whole record, the same one the
    template printed into ``data-el``, so the page can tell what changed."""
    els: list[dict[str, Any]] = []
    for item in items:
        if item.get("kind", "widget") == "widget":
            els.append({"id": item.get("id"), "kind": "widget", "data": item.get("data")})
        else:
            els.append({"id": item.get("id"), "kind": item.get("kind"), "el": dict(item)})
    resp = make_response(current_app.json.dumps({"rev": rev, "els": els}))
    resp.mimetype = "application/json"
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


def _uncacheable(html: str) -> Response:
    """Wrap a composition in a response no cache may keep.

    A composition is live widget data plus per-request state, so reusing one is
    never right. It went out with no cache directives at all, which leaves an
    intermediary free to cache it heuristically: behind a caching reverse proxy
    the editor's preview can be served a composition rendered by an older
    Tesserae, so anything added to this template (the drag-to-swap overlay, say)
    simply isn't there, with nothing in the console to explain it. The push
    renderer fetches over loopback where this costs nothing.
    """
    resp = make_response(html)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    return resp


@bp.get("/compose/<page_id>")
def compose(page_id: str) -> Response:
    preview_cache: dict[str, Page] = current_app.config.get("PREVIEW_CACHE", {})
    page = preview_cache.get(page_id)
    if page is None:
        store: PageStore = current_app.config["PAGE_STORE"]
        page = store.get(page_id)
    if page is None:
        abort(404)
    for_push = request.args.get("for_push") == "1"
    preview_mode = request.args.get("preview") == "1" and not for_push
    # ``?fresh=1`` (MCP render_preview / render_report debug loop): bypass the
    # last-good fallback and set ``ctx["fresh"]`` on widget fetches, so a
    # render mid-investigation can't be poisoned by a stale cached result.
    fresh = request.args.get("fresh") in ("1", "true", "True")
    # ``?live=1`` (live mode, behind the ``live`` feature switch): the same
    # composition, served to a browser that keeps it on screen. The page fits
    # itself to the window and polls ``?live=data`` for fresh widget data, which
    # it applies in place. A push render never takes this path.
    live = "" if for_push else (request.args.get("live") or "").strip().lower()
    if live:
        from app import experiments

        if not experiments.is_enabled("live"):
            abort(404)
    # Inject the resolved panel before hydrate, _hydrate_page expects
    # page_dict["panel"] to always be present. An explicit ?w=&h= override
    # wins (the editor's per-aspect previews and the per-panel push render
    # at a specific size); otherwise fall back to the page's primary panel.
    page_dict = page.model_dump(mode="json", exclude_none=True)
    live_rev = _live_rev(page_dict) if live else ""
    # ``?item=<key>`` renders the dashboard with its list widget pinned to one
    # item (the Lineups page's per-item preview and push); a key the dashboard
    # does not list is a 404, so nothing else can be written into a cell.
    item_key = request.args.get("item")
    if item_key:
        from app.step_items import pin_item

        pinned_dict = pin_item(
            page, page_dict, item_key, (request.args.get("device_id") or "").strip() or None
        )
        if pinned_dict is None:
            abort(404)
        page_dict = pinned_dict
    # A canvas renders from its layout, not page_dict, so the pin has to reach it.
    canvas_layout = page.canvas
    if item_key and page.canvas is not None:
        canvas_layout = type(page.canvas).model_validate(page_dict["canvas"])
    settings_store = current_app.config["SETTINGS_STORE"]
    devices = current_app.config.get("DEVICE_REGISTRY")
    override = _panel_override(request.args.get("w"), request.args.get("h"))
    if override is not None:
        panel_w, panel_h = override
    else:
        panel = resolve_panel_for_page(page, devices, settings_store)
        panel_w, panel_h = panel.w, panel.h

    # ``?device_id=<id>`` on the compose URL names which bound device this
    # render is for, so per-device widgets (tesserae_status battery / signal)
    # reflect the panel receiving the frame rather than a min-across-all-devices
    # aggregate. The push pipeline sets this when it fans out to devices sharing
    # a panel. A non-push preview (hover thumbnail / live iframe) carries no
    # device_id, so we default to the page's first bound device rather than
    # rendering the aggregate. Grid and canvas both consume it (grid via
    # page_dict, canvas via _render_canvas).
    explicit_device_id = (request.args.get("device_id") or "").strip()
    if explicit_device_id:
        target_device_id = explicit_device_id
    elif not for_push:
        target_device_id = _preview_target_device(page, devices)
    else:
        target_device_id = ""

    # Freeform (canvas) dashboards render the composer layout scaled to the
    # panel, and share this route so push / scheduler / rotation drive them by
    # page id exactly like a grid page. An unbound, un-overridden canvas renders
    # at its authored size.
    if page.layout_kind == "canvas" and canvas_layout is not None:
        if override is None and not page.device_ids:
            target_w, target_h = canvas_layout.w, canvas_layout.h
        else:
            target_w, target_h = panel_w, panel_h
        if live == "data":
            els = _build_canvas_els(
                canvas_layout.els,
                max(1, int(canvas_layout.w)),
                max(1, int(canvas_layout.h)),
                target_device_id=target_device_id,
                page_id=page.id,
                fresh=fresh,
                preview=True,
            )
            return _live_data_response(live_rev, els)
        return _uncacheable(
            _render_canvas(
                canvas_layout,
                page_id=page.id,
                target_w=target_w,
                target_h=target_h,
                target_device_id=target_device_id,
                fresh=fresh,
                preview=not for_push,
                live=_live_config(live_rev) if live else None,
            )
        )

    page_dict["panel"] = {"w": panel_w, "h": panel_h}
    if target_device_id:
        page_dict["target_device_id"] = target_device_id
    elif for_push:
        page_dict["hint_device_ids"] = _push_fanout_device_ids(
            page, devices, settings_store, panel_w, panel_h
        )
    hydrated = _hydrate_page(page_dict, preview=not for_push, fresh=fresh)
    if live == "data":
        return _live_data_response(live_rev, [{**c, "kind": "widget"} for c in hydrated["cells"]])
    return _uncacheable(
        render_template(
            "compose.html",
            page=hydrated,
            for_push=for_push,
            preview_mode=preview_mode,
            live=_live_config(live_rev) if live else None,
        )
    )


# Longest side of the cached hover-preview PNG. The dashboards list shows the
# image scaled well below this, so 800px is plenty sharp and small to cache.
# The page is still rendered at the panel's native size and the PNG is
# downscaled to this afterwards (``preview_cache``), so the layout matches a push.
PREVIEW_MAX_DIM: Final = 800


def _sent_composition_response(page_id: str) -> WerkzeugResponse | None:
    """A downscale of the composition last pushed for ``page_id``, or ``None``
    when the dashboard has never been pushed (or its PNG has been culled).

    Same source the History page reads, which is why History has always agreed
    with the panel while the thumbnails did not: the pushed composition is the
    exact bytes Playwright captured for that push, whereas the preview cache
    re-renders the page definition and cannot reproduce a widget whose output
    moves on its own.

    Typed as a werkzeug ``Response`` rather than flask's because that is what
    ``send_from_directory`` hands back; ``flask.Response`` is a subclass, so
    the route's other returns still satisfy it."""
    from app.app_factory import _serve_render_thumbnail

    events = current_app.config.get("EVENT_LOG")
    if events is None:
        return None
    try:
        rows = events.list(type="push", target=page_id, statuses=("sent", "ok"), limit=1)
    except Exception:  # pragma: no cover - never let a preview 500
        logger.debug("preview: sent-frame lookup failed for %s", page_id, exc_info=True)
        return None
    if not rows:
        return None
    digest = rows[0].extra.get("composition_digest") or rows[0].digest
    if not isinstance(digest, str) or not digest:
        return None
    renders_dir = Path(current_app.config["DATA_ROOT"]) / "core" / "renders"
    resp = _serve_render_thumbnail(renders_dir, f"{digest}.png", PREVIEW_MAX_DIM)
    if resp is None:
        return None
    # The composition is content-addressed and immutable, but which digest is
    # current changes on every push, so revalidate rather than cache hard.
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["ETag"] = f'"{digest}"'
    return resp


def _preview_timezone_id() -> str | None:
    """The render timezone for a preview, resolved on the request thread.

    ``preview_cache`` renders on a bare daemon thread with no app context, so
    it cannot reach the settings store; without this the browser falls back to
    the container clock (UTC under Docker) and clock widgets in a thumbnail
    disagree with the frame that was pushed."""
    from app.push import resolve_render_timezone_id

    store = current_app.config.get("SETTINGS_STORE")
    if store is None:
        return None
    try:
        return resolve_render_timezone_id(store)
    except Exception:  # pragma: no cover - defensive, never block a preview
        logger.debug("preview: could not resolve render timezone", exc_info=True)
        return None


def preview_dims(page: Page, devices: Any, settings_store: Any) -> tuple[int, int]:
    """The dims to render a dashboard's preview at: its panel (or an unbound
    canvas's authored size), at native size, exactly as a push lays it out.
    Rendering smaller would re-flow the layout and leave widget text and icons
    far too big for the frame (#364); thumbnails are downscaled *after* the
    render instead (``PREVIEW_MAX_DIM``)."""
    cv = (
        page.canvas
        if (page.layout_kind == "canvas" and page.canvas and not page.device_ids)
        else None
    )
    if cv is not None:
        pw, ph = int(cv.w), int(cv.h)
    else:
        panel = resolve_panel_for_page(page, devices, settings_store)
        pw, ph = int(panel.w), int(panel.h)
    return clamp_screenshot_dim(pw), clamp_screenshot_dim(ph)


def page_preview_token(page: Page, dims: tuple[int, int]) -> str:
    """A short content hash identifying this dashboard's rendered look.

    Changes whenever any render-affecting field of the page (or its resolved
    preview dims) changes, and stays stable otherwise, so a cached preview
    image can be reused until the dashboard is actually edited. Volatile
    concurrency metadata (``updated_at`` / ``updated_by``) is excluded so a
    no-op save doesn't needlessly invalidate the cache."""
    payload = page.model_dump(mode="json", exclude_none=True)
    payload.pop("updated_at", None)
    payload.pop("updated_by", None)
    blob = json.dumps(payload, sort_keys=True, default=str) + f"|{dims[0]}x{dims[1]}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


@bp.get("/compose/thumbs/v1/<kind>/<key>.<ext>")
def lineup_thumbnail(kind: str, key: str, ext: str) -> WerkzeugResponse:
    from app.lineup_thumbs import serve

    return serve(kind, key, ext, large=request.args.get("lg") == "1")


@bp.get("/compose/<page_id>/preview.png")
def compose_preview(page_id: str) -> WerkzeugResponse:
    """A cached PNG preview of a dashboard, for the dashboards-list hover.

    Rendered once per content version (the token) via the same headless path a
    push uses, cached on disk, and served immutably keyed by the token in the
    URL. The dashboards list embeds the current token, so an edit produces a new
    URL and a fresh render; unchanged dashboards keep hitting the cached image.

    The render is deliberately kept OFF this request thread: if the image isn't
    cached yet we enqueue a background render and return ``202`` so the client
    falls back to a live iframe meanwhile. Rendering inline would pin a waitress
    worker for up to ~105s while the screenshot self-requests ``/compose``,
    which a burst of hovers could turn into thread starvation.

    ``?refresh=<seconds>`` opts into content freshness for live-status
    consumers (the Lineups screen cards): the token only tracks the page
    DEFINITION, so a dashboard whose data moves (a clock, a feed) would
    otherwise stay frozen at its first render forever. With the param, a
    cached image older than the window is served as-is but queued for a
    background re-render, and caching switches to revalidation (mtime-aware
    ETag, no-cache) so the next poll picks the fresh image up.

    ``?sent=1`` serves the composition actually pushed for this dashboard
    instead of any render, for surfaces that answer "what is on that screen"
    (the Lineups cards). A re-render can never match a dashboard whose output
    moves on its own - a fractal draws differently every time - so re-rendering
    shows something the panel has never displayed. Falls back to the render
    path when the dashboard has never been pushed. A dashboard edited since its
    last push deliberately keeps showing the old frame: that IS what the panel
    is displaying until the next push.
    """
    preview_pages: dict[str, Page] = current_app.config.get("PREVIEW_CACHE", {}) or {}
    page = preview_pages.get(page_id) or current_app.config["PAGE_STORE"].get(page_id)
    if page is None:
        abort(404)

    if request.args.get("sent", type=int):
        sent = _sent_composition_response(page_id)
        if sent is not None:
            return sent
    devices = current_app.config.get("DEVICE_REGISTRY")
    settings_store = current_app.config["SETTINGS_STORE"]
    width, height = preview_dims(page, devices, settings_store)
    token = page_preview_token(page, (width, height))

    cache_dir = Path(current_app.config["DATA_ROOT"]) / "core" / "previews"
    cache_path = cache_dir / f"{page_id}__{token}.png"
    refresh_after = request.args.get("refresh", type=int)

    if not cache_path.exists():
        from app import preview_cache
        from app.renderer import active_browser_pool

        preview_cache.submit(
            key=f"{page_id}__{token}",
            base_url=request.host_url.rstrip("/"),
            page_id=page_id,
            width=width,
            height=height,
            cache_path=cache_path,
            thumb_max=PREVIEW_MAX_DIM,
            pool=active_browser_pool(current_app),
            timezone_id=_preview_timezone_id(),
        )
        # Not ready yet: tell the client to fall back to the iframe now, and
        # don't let the browser cache this so it re-fetches once the render
        # lands. Any non-2xx / empty body fires the <img> error handler.
        resp = current_app.response_class(status=202)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    mtime = cache_path.stat().st_mtime
    if refresh_after is not None and refresh_after > 0 and time.time() - mtime > refresh_after:
        from app import preview_cache
        from app.renderer import active_browser_pool

        preview_cache.submit(
            key=f"{page_id}__{token}",
            base_url=request.host_url.rstrip("/"),
            page_id=page_id,
            width=width,
            height=height,
            cache_path=cache_path,
            thumb_max=PREVIEW_MAX_DIM,
            pool=active_browser_pool(current_app),
            force=True,
            timezone_id=_preview_timezone_id(),
        )

    # Immutable per token: the URL changes when the dashboard changes, so the
    # browser can hold it for a day and a matching If-None-Match short-circuits.
    # Freshness-opted requests revalidate instead, with the render time in the
    # ETag so a background re-render shows up on the next request.
    etag = token if refresh_after is None else f"{token}-{int(mtime)}"
    if request.if_none_match and etag in request.if_none_match:
        resp = current_app.response_class(status=304)
    else:
        resp = current_app.response_class(cache_path.read_bytes(), mimetype="image/png")
    resp.set_etag(etag)
    resp.headers["Cache-Control"] = (
        "private, max-age=86400" if refresh_after is None else "private, no-cache"
    )
    return resp


@bp.get("/compose/<page_id>/panel.png")
def compose_panel_preview(page_id: str) -> Response:
    """Panel view route. A composition evicted mid-request answers ``202`` so
    the editor polls again and the next request re-renders it."""
    try:
        return _panel_preview_response(page_id)
    except FileNotFoundError:
        resp = current_app.response_class(status=202)
        resp.headers["Cache-Control"] = "no-store"
        return resp


def _panel_preview_response(page_id: str) -> Response:
    """Panel view (#45): the dashboard preview quantised and dithered to a target
    device's palette, so the editor can show the exact per-pixel output the e-ink
    panel paints rather than the full-colour composition.

    Reuses the same rendered composition as ``preview.png`` (returning ``202``
    while that render is in flight), then runs it through the quantiser.
    ``?device=<id>`` selects the panel's gamut and dither (falls back to the
    page's first bound device, then the dashboard's test display type).
    Bound and typed test previews inherit their renderer's picture settings. Explicit
    ``?gamut`` and ``?dither`` choices apply only to a virtual preview.
    The cache also tracks the draft and source-image revision."""
    from typing import cast, get_args

    from app.panel import device_panel, resolve_test_display
    from app.quantizer import DitherMode, canonicalise_gamut, quantize_for_gamut_to_png

    preview_pages: dict[str, Page] = current_app.config.get("PREVIEW_CACHE", {}) or {}
    page = preview_pages.get(page_id) or current_app.config["PAGE_STORE"].get(page_id)
    if page is None:
        abort(404)
    devices = current_app.config.get("DEVICE_REGISTRY")
    settings_store = current_app.config["SETTINGS_STORE"]
    # The editor passes the preview group's real ?w/?h so Panel view renders at
    # that panel's native size (as a push does), not the largest bound panel's
    # (#364). Panel renders live under their own ``~panel<w>x<h>`` cache
    # prefix: native size, never downscaled, one per size so groups coexist.
    w_arg = request.args.get("w", type=int)
    h_arg = request.args.get("h", type=int)
    if w_arg and h_arg:
        width, height = clamp_screenshot_dim(w_arg), clamp_screenshot_dim(h_arg)
    else:
        width, height = preview_dims(page, devices, settings_store)
    prefix = f"{page_id}~panel{width}x{height}"
    token = page_preview_token(page, (width, height))
    revision = current_app.config.get("PREVIEW_PANEL_VERSIONS", {}).get(page_id)
    if revision:
        token = hashlib.sha256(f"{token}:{revision}".encode()).hexdigest()[:16]
    # Whether the caller named a display. A request without one is a preview
    # group picked by size and palette, so its ``?gamut`` still applies.
    asked_device = bool((request.args.get("device") or "").strip())

    # A real display owns its palette. Explicit gamut choices are for virtual
    # previews. Skip deleted bindings when choosing the default display.
    device_id = (request.args.get("device") or "").strip() or _preview_target_device(page, devices)
    device = devices.get(device_id) if device_id and devices is not None else None
    target_panel = device_panel(device) if device is not None else None
    if target_panel is None:
        device = None
    asked_gamut = (request.args.get("gamut") or "").strip()
    if device is not None and not asked_device and asked_gamut:
        # An older editor names the group's palette, not its display. Use the
        # bound display that has that palette at this size, never the primary
        # display's renderer on another panel's pixels.
        device = _bound_device_for_group(page, devices, asked_gamut, width, height)
        target_panel = device_panel(device) if device is not None else None
    gamut = "" if device is not None else asked_gamut
    if not gamut and device is not None:
        panel = device_panel(device)
        if panel is not None and getattr(panel, "gamut", None):
            gamut = str(panel.gamut)
    virtual_panel = resolve_test_display(page, settings_store)
    gamut = canonicalise_gamut(gamut or virtual_panel.gamut)

    from app.display_color import display_color_mode

    mode = display_color_mode(device, current_app.config.get("RENDERER_REGISTRY"), settings_store)
    dither = (
        (mode.dither or "floyd-steinberg")
        if device
        else (request.args.get("dither") or "floyd-steinberg").strip()
    )
    if dither not in get_args(DitherMode):
        dither = "floyd-steinberg"

    # A second display may have device-specific widgets even at the same size.
    # It gets its own cache prefix as well as its own token: the cache keeps one
    # render per prefix, so two displays of one size sharing a prefix would
    # delete each other's render on every switch.
    primary_id = next((did for did in page.device_ids if devices and devices.get(did)), "")
    if device is not None and device.id != primary_id:
        device_key = hashlib.sha256(device.id.encode()).hexdigest()[:8]
        prefix = f"{prefix}~d{device_key}"
        # "v2": renders made before #616 was fixed were laid out for the wrong
        # display, and nothing else about them would change the token.
        token = hashlib.sha256(f"{token}:device:v2:{device.id}".encode()).hexdigest()[:16]

    cache_dir = Path(current_app.config["DATA_ROOT"]) / "core" / "previews"
    comp_path = cache_dir / f"{prefix}__{token}.png"
    if not comp_path.exists():
        from app import preview_cache
        from app.renderer import active_browser_pool

        preview_cache.submit(
            key=f"{prefix}__{token}",
            base_url=request.host_url.rstrip("/"),
            page_id=page_id,
            width=width,
            height=height,
            cache_path=comp_path,
            pool=active_browser_pool(current_app),
            timezone_id=_preview_timezone_id(),
            # Leading "&": the queue appends this to "?w=..&h=..". Without it
            # the height read "240device_id=..", the size was dropped and the
            # page was laid out for its first display, then clipped to this
            # one's viewport (#616).
            query=f"&device_id={quote(device.id, safe='')}" if device else "",
        )
        resp = current_app.response_class(status=202)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    renderer_registry = current_app.config.get("RENDERER_REGISTRY")
    renderer = (
        renderer_registry.get(device.renderer_ids[0])
        if device is not None and device.renderer_ids and renderer_registry is not None
        else None
    )
    # Test displays use the matching real renderer and its saved picture settings.
    # An unset type retains the legacy virtual preview path.
    if device is None and page.test_display_gamut and renderer_registry is not None:
        renderer_id = {
            "mono": "esp32_bw_bin",
            "gray_4": "esp32_gray2_bin",
            "gray_8": "esp32_gray_bin",
            "gray_16": "esp32_gray_bin",
            "rgb24": "circuitpython_png",
            "rgb16": "circuitpython_png",
            "kaleido3": "kaleido_png",
        }.get(gamut, "esp32_bin")
        # B/W/yellow tags use the generic quantiser, not the colour .bin format.
        renderer = renderer_registry.get(renderer_id) if gamut != "bwy_3" else None
        target_panel = virtual_panel.model_copy(
            update={
                "w": width,
                "h": height,
                "gamut": gamut,
                "native_w": width,
                "native_h": height,
                "native_declared": True,
                "col_offset": None,
                "flip": False,
                "vflip": False,
            }
        )
    render_settings: dict[str, Any] = {}
    if renderer is not None:
        render_settings = current_app.config["PUSH_MANAGER"]._resolve_render_settings(renderer)
        render_settings = {**render_settings, **(renderer.manifest.get("render_overrides") or {})}
    settings_key = hashlib.sha256(
        json.dumps(
            [
                renderer.id if renderer else None,
                target_panel.model_dump() if target_panel else None,
                render_settings,
            ],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()[:16]
    source_revision = comp_path.stat().st_mtime_ns
    panel_path = (
        cache_dir / f"{prefix}__{token}__{gamut}__{source_revision}__{settings_key}__{dither}.png"
    )
    if not panel_path.exists():
        # ``kaleido3`` (colour e-readers) has no ink palette: it is dithered
        # per channel to 16 levels, which this dispatches to; every other
        # gamut is a palette match.
        if renderer is not None:
            from app.dither_regions import regions_from_page, renderer_takes_regions
            from app.panel_preview import render_panel_preview

            assert target_panel is not None
            target = target_panel.model_copy(update={"w": width, "h": height})
            if renderer_takes_regions(renderer.id, renderer.extension):
                render_settings = {**render_settings, "_dither_regions": regions_from_page(page)}
            preview_renderer = renderer
            if renderer.id.split("__", 1)[0] == "fraimic_bin":
                # Fraimic uses the same Spectra packer, then scrambles the
                # raster into controller blocks. Preview the raster stage.
                preview_renderer = (
                    renderer_registry.get("esp32_bin") if renderer_registry else None
                ) or renderer
                render_settings.pop("_dither_regions", None)
            source = comp_path.read_bytes()
            # Hardware buffers require whole bytes. A hardware-free test display
            # may have any width: append hidden white columns, then crop them off.
            padding = 0
            if device is None and preview_renderer.extension == "bin":
                import io

                from PIL import Image

                stride = (
                    8 if gamut == "mono" else (4 if gamut in ("gray_4", "bwry_4", "bwr_3") else 2)
                )
                padding = -width % stride
                if padding:
                    with Image.open(io.BytesIO(source)) as image:
                        padded = Image.new("RGB", (width + padding, height), "white")
                        padded.paste(image, (0, 0))
                    out = io.BytesIO()
                    padded.save(out, "PNG")
                    source = out.getvalue()
                    target = target.model_copy(
                        update={"w": width + padding, "native_w": width + padding}
                    )
            try:
                quantised = render_panel_preview(
                    source, renderer=preview_renderer, panel=target, settings=render_settings
                )
            except FileNotFoundError:
                raise
            except Exception:
                # A renderer that cannot draw this size or palette is a bad
                # preview request, not a server fault.
                logger.warning(
                    "panel preview failed: page=%s renderer=%s %sx%s",
                    page_id,
                    preview_renderer.id,
                    width,
                    height,
                    exc_info=True,
                )
                resp = current_app.response_class(
                    "This display's panel view can't be drawn at this size.",
                    status=422,
                    mimetype="text/plain",
                )
                resp.headers["Cache-Control"] = "no-store"
                return resp
            if padding:
                with Image.open(io.BytesIO(quantised)) as image:
                    cropped = image.crop((0, 0, width, height))
                out = io.BytesIO()
                cropped.save(out, "PNG")
                quantised = out.getvalue()
        else:
            quantised = quantize_for_gamut_to_png(
                comp_path.read_bytes(),
                gamut=gamut,
                dither=cast(DitherMode, dither),
            )
        # The push path lets a cell opt out of dithering. Apply the same
        # composition-space regions to the preview, including overlap order.
        from app.dither_regions import has_nearest_region, rasterize_region_mask, regions_from_page

        regions = regions_from_page(page)
        if renderer is None and dither != "none" and has_nearest_region(regions):
            import io

            from PIL import Image

            with Image.open(io.BytesIO(quantised)) as diffuse:
                flat_png = quantize_for_gamut_to_png(
                    comp_path.read_bytes(), gamut=gamut, dither="none"
                )
                with Image.open(io.BytesIO(flat_png)) as flat:
                    mask = rasterize_region_mask(regions, diffuse.width, diffuse.height)
                    merged = Image.composite(flat.convert("RGB"), diffuse.convert("RGB"), mask)
                    out = io.BytesIO()
                    merged.save(out, "PNG")
                    quantised = out.getvalue()
        panel_path.write_bytes(quantised)

    etag = f"{token}-{gamut}-{source_revision}-{settings_key}-{dither}"
    if request.if_none_match and etag in request.if_none_match:
        resp = current_app.response_class(status=304)
    else:
        resp = current_app.response_class(panel_path.read_bytes(), mimetype="image/png")
    resp.set_etag(etag)
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


@bp.get("/compose/canvas/<canvas_id>")
def compose_canvas(canvas_id: str) -> str:
    """Render target for a Panels canvas document (issue #60).

    Lives under ``/compose/`` so it inherits that path's loopback bypass (the
    headless renderer reaches it without the login gate). Gated by the
    ``composer`` feature switch. Each element is a widget instance rendered as one
    fragment: this fetches its data with the element's resolved options (falling
    back to the dev-gallery sample so an unconfigured or erroring widget still
    paints), then hands the elements to ``panels_compose.html``, which mounts
    each as the real widget via ``composer.js`` with ``ctx.fragment`` set.
    """
    from app import experiments

    if not experiments.is_enabled("composer"):
        abort(404)
    store = current_app.config.get("PANEL_STORE")
    doc = store.get(canvas_id) if store is not None else None
    if doc is None:
        abort(404)
    return _render_canvas(doc.to_layout(), target_w=doc.w, target_h=doc.h, page_id=doc.id)


@bp.get("/_test/render")
def test_render() -> str:
    """Mount one plugin into a known cell size, no Page needed.

    Available in debug or testing mode (the per-plugin smoke tests use it), and
    over loopback so the MCP widget render endpoint can screenshot a single widget
    on a production / HA instance. The renderer navigates via ``127.0.0.1`` (see
    ``to_loopback_url``), the same loopback trust boundary ``/compose`` relies on.
    """
    from app.auth import _is_loopback

    if not (current_app.debug or current_app.testing or _is_loopback()):
        abort(404)

    plugin_id = request.args.get("plugin")
    if not plugin_id:
        abort(400)

    size = request.args.get("size", "md")
    if size not in SIZE_DIMENSIONS:
        abort(400)
    # Explicit ``w,h`` (Screenshot Contract) override the size preset for the
    # cell dimensions; absent, the size mapping stands (default behaviour).
    dim_w = request.args.get("w")
    dim_h = request.args.get("h")

    sample_mode = request.args.get("sample") == "1"
    # ?theme=<id> picks one of the Spectra theme blocks
    # (light / dark / high-contrast / sepia / nord / cool-gray, plus the
    # three movement themes bauhaus / destijl / brutalist).
    theme_id = request.args.get("theme") or "light"
    # ?style=<id> picks one of the orthogonal Spectra style blocks
    # (standard / bento / display / editorial / mono / elegant / condensed, plus
    # the three movement styles bauhaus / destijl / brutalist).
    style_id = request.args.get("style") or "bento"

    # ?fragment=<id> renders a single declared fragment of the widget
    # (``ctx.cell.fragment``); defaults to "full". Validated against the
    # widget's declared fragments so an unknown id 400s rather than silently
    # rendering the whole card.
    fragment = request.args.get("fragment") or "full"
    plugin = _registry().get(plugin_id)
    if fragment != "full" and plugin is not None:
        from app.panels_schema import fragments_of

        if fragment not in {f["id"] for f in fragments_of(plugin)}:
            abort(400)
    # ?fresh=1 bypasses caches so a just-edited server.py is reflected
    # immediately: it sets ``ctx["fresh"]`` (widgets opt in to skip their own
    # data_dir cache) and skips the render path's last-good fallback. Default off.
    fresh = request.args.get("fresh") in ("1", "true", "True")

    # ?locale=<bcp47> forces the render language for the dev preview
    # surfaces' language picker (/_test/widgets, /_test/preview). Absent
    # -> the production resolution (device override / app default / host).
    # Clamped to the picker's own tags: the value reaches the client as
    # ``ctx.locale``, and a free-typed invalid tag would make
    # ``Intl.DateTimeFormat`` throw mid-render.
    locale_override = request.args.get("locale") or ""
    if locale_override not in _preview_locale_ids():
        locale_override = ""

    # Per-widget content zoom from the gallery's zoom picker. Same
    # 0.25–3.0 clamp the Cell model enforces; out-of-range or unparseable
    # values silently fall back to 1.0.
    try:
        zoom_val = float(request.args.get("zoom") or "1")
    except ValueError:
        zoom_val = 1.0
    zoom_val = max(0.25, min(3.0, zoom_val))

    # ?opts=<json> lets the dev widget-preview page inject cell options
    # (place label, units, API key, etc.) so the preview reflects what a
    # composed dashboard would actually show. Malformed JSON silently
    # falls through to the plugin's defaults via ``_resolved_options``.
    opts_raw = request.args.get("opts") or ""
    cell_options: dict[str, Any] = {}
    if opts_raw:
        try:
            parsed = json.loads(opts_raw)
            if isinstance(parsed, dict):
                cell_options = parsed
        except (json.JSONDecodeError, ValueError):
            cell_options = {}

    if sample_mode and plugin_id == "countdown_date" and not cell_options.get("target_date"):
        from datetime import date, timedelta

        cell_options["target_date"] = (date.today() + timedelta(days=28)).isoformat()
        cell_options.setdefault("label", "Spring festival")
    if sample_mode and plugin_id == "webpage" and not cell_options:
        from app.widget_samples import webpage_sample_options

        cell_options = webpage_sample_options()

    if dim_w is not None or dim_h is not None:
        try:
            cell_w = clamp_screenshot_dim(int(dim_w))  # type: ignore[arg-type]
            cell_h = clamp_screenshot_dim(int(dim_h))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            abort(400)
    else:
        cell_w, cell_h = SIZE_DIMENSIONS[size]
    page = {
        "id": "_test",
        "name": f"Test: {plugin_id} @ {size}",
        "panel": {"w": cell_w, "h": cell_h},
        "font": "default",
        "theme": theme_id,
        "style": style_id,
        "cells": [
            {
                "id": "test-cell",
                "x": 0,
                "y": 0,
                "w": cell_w,
                "h": cell_h,
                "plugin": plugin_id,
                "fragment": fragment,
                "options": cell_options,
                "zoom": zoom_val,
            }
        ],
    }
    return render_template(
        "compose.html",
        page=_hydrate_page(
            page,
            preview=True,
            sample=sample_mode,
            fresh=fresh,
            locale=locale_override,
            settled=True,
        ),
        for_push=False,
        preview_mode=False,
    )


_MATRIX_THEMES: Final[list[dict[str, str]]] = [
    {"id": "light", "label": "Light", "group": "Spectra"},
    {"id": "dark", "label": "Dark", "group": "Spectra"},
    {"id": "paper", "label": "Paper", "group": "Spectra"},
    {"id": "high-contrast", "label": "High contrast", "group": "Spectra"},
    {"id": "sepia", "label": "Sepia", "group": "Spectra"},
    {"id": "nord", "label": "Nord", "group": "Spectra"},
    {"id": "cool-gray", "label": "Cool gray", "group": "Spectra"},
    {"id": "bauhaus", "label": "Bauhaus", "group": "Movement"},
    {"id": "destijl", "label": "De Stijl", "group": "Movement"},
    {"id": "brutalist", "label": "Brutalist", "group": "Movement"},
]
_MATRIX_STYLES: Final[list[dict[str, str]]] = [
    {"id": "bento", "label": "Bento"},
    {"id": "standard", "label": "Standard"},
    {"id": "display", "label": "Display"},
    {"id": "editorial", "label": "Editorial"},
    {"id": "mono", "label": "Mono"},
    {"id": "elegant", "label": "Elegant"},
    {"id": "condensed", "label": "Condensed"},
    {"id": "bauhaus", "label": "Bauhaus"},
    {"id": "destijl", "label": "De Stijl"},
    {"id": "brutalist", "label": "Brutalist"},
]


@bp.get("/_test/matrix")
def test_theme_style_matrix() -> str:
    """Theme × style coverage matrix for one widget at a time.

    The matrix lazy-loads one iframe per combination, so opening this page
    doesn't fetch every cell up front. Each iframe drives ``/_test/render``
    with one ``(theme, style)`` pair so the combinations get eyeballed
    instead of trusted on faith. Dev-only, guarded behind debug/testing
    the same way ``/_test/widgets`` is.

    Query params:
      ?widget=<plugin_id>   widget to use as the test cell (default: first
                            registered widget alphabetically)
      ?size=xs|sm|md|lg     cell size (default md)
      ?sample=1             pass ``sample=1`` through to /_test/render so
                            widgets with hand-written fixtures don't
                            error-state
    """
    if not (current_app.debug or current_app.testing):
        abort(404)
    widgets = sorted(_registry().widgets(), key=lambda p: p.name.lower())
    if not widgets:
        abort(404)
    widget_id = request.args.get("widget") or widgets[0].id
    plugin = next((p for p in widgets if p.id == widget_id), None)
    if plugin is None:
        abort(400)
    size = request.args.get("size", "md")
    if size not in SIZE_DIMENSIONS:
        abort(400)
    sample = request.args.get("sample") == "1"
    cell_w, cell_h = SIZE_DIMENSIONS[size]
    return render_template(
        "theme_style_matrix.html",
        widget=plugin,
        widgets=widgets,
        size=size,
        cell_w=cell_w,
        cell_h=cell_h,
        themes=_MATRIX_THEMES,
        styles=_MATRIX_STYLES,
        sample=sample,
    )


# Panel presets the preview page exposes in its panel-size dropdown.
# Hand-ordered: the portrait 13.3" (which most of the dev work targets)
# leads; the rest follow native landscape sizes top-to-bottom. ``label``
# is the picker text; ``w`` / ``h`` are the composition dimensions the
# synthetic page renders at.
_PREVIEW_PANELS: Final[list[dict[str, Any]]] = [
    {"id": pid, "label": preset.label, "w": preset.w, "h": preset.h}
    for pid, preset in PANEL_PRESETS.items()
]
_PREVIEW_PANEL_IDS: Final[set[str]] = {p["id"] for p in _PREVIEW_PANELS}
_DEFAULT_PREVIEW_PANEL_ID: Final[str] = "waveshare_e6_13_3"


def _preview_locales() -> list[dict[str, str]]:
    """Language picker rows for the dev preview surfaces: every locale a
    loaded widget ships strings for, plus English (app.locale_choices).
    Computed per request rather than at import so a widget authored or
    installed after startup shows up too."""
    from app.locale_choices import available_locales

    registry = current_app.config.get("PLUGIN_REGISTRY")
    return [{"id": row["value"], "label": row["label"]} for row in available_locales(registry)]


def _preview_locale_ids() -> set[str]:
    return {loc["id"] for loc in _preview_locales()}


# Multi-cell layout for the preview synthetic page. Spiral halving:
# each cell takes half of the remaining region, alternating sides
# (top / left / bottom / right) so the layout spirals inward and each
# cell ends up at half the area of the previous one. The last cell is
# the leftover remainder so the unassigned placeholder sits in the
# tightest corner.
#
# On a 1200×1600 portrait panel the cells land at:
#   1: 1200×800 [LG]   2: 600×800  [MD]   3: 600×400 [MD]
#   4: 300×400 [SM]    5: 300×200  [SM]   6: 150×200 [XS]
#   7: 150×200 [XS, unassigned]
# Fractions stay relative so the same pattern reflows on any panel.
def _spiral_halving_cells(n: int) -> list[tuple[float, float, float, float]]:
    """Recursive halving spiral. ``n`` is the total cell count incl. the
    leftover remainder cell."""
    cells: list[tuple[float, float, float, float]] = []
    # (x, y, w, h) of the still-unallocated region, as panel fractions.
    rx, ry, rw, rh = 0.0, 0.0, 1.0, 1.0
    # Direction sequence, top first (the user's "half the page is used
    # on the top"), then left (their "half of the left hand side"),
    # then continue the spiral with bottom + right so successive cells
    # tessellate cleanly around the centre.
    dirs = ("top", "left", "bottom", "right")
    for i in range(n - 1):
        d = dirs[i % 4]
        half_w = rw / 2
        half_h = rh / 2
        if d == "top":
            cells.append((rx, ry, rw, half_h))
            ry += half_h
            rh = half_h
        elif d == "left":
            cells.append((rx, ry, half_w, rh))
            rx += half_w
            rw = half_w
        elif d == "bottom":
            cells.append((rx, ry + half_h, rw, half_h))
            rh = half_h
        else:  # right
            cells.append((rx + half_w, ry, half_w, rh))
            rw = half_w
    cells.append((rx, ry, rw, rh))
    return cells


_PREVIEW_CELLS_FRAC: Final[list[tuple[float, float, float, float]]] = _spiral_halving_cells(7)


def _size_label(w_px: int) -> str:
    """Bucket cell width into the same xs/sm/md/lg buckets widgets use
    in their container queries. Boundaries match the breakpoints in
    weather_now / weather_forecast (and the other Spectra widgets that
    do size-tiered layouts) so the preview's label tracks the layout
    the widget actually picks."""
    if w_px < 280:
        return "XS"
    if w_px < 440:
        return "SM"
    if w_px < 700:
        return "MD"
    return "LG"


def _build_preview_page(
    *,
    plugin_id: str,
    panel_w: int,
    panel_h: int,
    theme_id: str,
    style_id: str,
    cell_options: dict[str, Any],
) -> dict[str, Any]:
    """Compose the synthetic multi-cell page the widget preview renders.

    Cells 1-6 are assigned to ``plugin_id`` so the same widget paints at
    every size bucket (lg / md / sm / xs). Cell 7 has ``plugin=None`` so
    the composer paints the empty "pick a widget" placeholder beside the
    live cells. Coordinates round to integers because Page / Cell are
    pydantic-typed for ``int``, float fractions blow up at hydrate.
    ``size_label`` rides along on each cell so compose.html's preview-
    mode tag can show the bucket the widget is actually rendering in."""
    cells: list[dict[str, Any]] = []
    for idx, (x_frac, y_frac, w_frac, h_frac) in enumerate(_PREVIEW_CELLS_FRAC):
        is_unassigned = idx == len(_PREVIEW_CELLS_FRAC) - 1
        w_px = round(panel_w * w_frac)
        cells.append(
            {
                "id": f"preview-{idx + 1}",
                "x": round(panel_w * x_frac),
                "y": round(panel_h * y_frac),
                "w": w_px,
                "h": round(panel_h * h_frac),
                "plugin": None if is_unassigned else plugin_id,
                "options": {} if is_unassigned else cell_options,
                "zoom": 1.0,
                "size_label": _size_label(w_px),
            }
        )
    return {
        "id": "_test_preview",
        "name": f"Preview: {plugin_id}",
        "panel": {"w": panel_w, "h": panel_h},
        "font": "default",
        "theme": theme_id,
        "style": style_id,
        "cells": cells,
    }


def _parse_preview_args() -> dict[str, Any]:
    """Common querystring parse for the preview controls. Pulled into a
    helper so the parent page and the iframe-rendered synthetic page
    agree on defaults + validation."""
    widget_id = request.args.get("widget") or ""
    theme_id = request.args.get("theme") or "light"
    style_id = request.args.get("style") or "bento"
    locale_id = request.args.get("locale") or ""
    if locale_id not in _preview_locale_ids():
        locale_id = ""
    sample_mode = request.args.get("sample") == "1"
    panel_id = request.args.get("panel") or _DEFAULT_PREVIEW_PANEL_ID
    if panel_id not in _PREVIEW_PANEL_IDS:
        panel_id = _DEFAULT_PREVIEW_PANEL_ID
    preset = PANEL_PRESETS[panel_id]
    opts_raw = request.args.get("opts") or ""
    cell_options: dict[str, Any] = {}
    if opts_raw:
        try:
            parsed = json.loads(opts_raw)
            if isinstance(parsed, dict):
                cell_options = parsed
        except (json.JSONDecodeError, ValueError):
            cell_options = {}
    return {
        "widget_id": widget_id,
        "theme_id": theme_id,
        "style_id": style_id,
        "locale_id": locale_id,
        "sample": sample_mode,
        "panel_id": panel_id,
        "panel_w": preset.w,
        "panel_h": preset.h,
        "panel_label": preset.label,
        "cell_options": cell_options,
        "opts_raw": opts_raw,
    }


@bp.get("/_test/preview")
def test_widget_preview() -> str:
    """Interactive single-widget preview as a synthetic composed page.

    Renders the chosen widget across a 7-cell layout that exercises
    every size bucket (lg / md / sm / xs) plus one unassigned cell so
    the reviewer can compare a populated cell against the empty
    placeholder side by side. The dropdown drives panel dimensions so
    the same widget can be eyeballed at every Tesserae-supported
    panel (Inky / Waveshare presets) without composing a real page.

    Dev-only, guarded behind ``debug or testing`` like every other
    ``/_test/...`` route. Cell options post via ``?opts=<json>``;
    panel via ``?panel=<preset_id>``."""
    if not (current_app.debug or current_app.testing):
        abort(404)
    widgets = sorted(_registry().widgets(), key=lambda p: p.name.lower())
    if not widgets:
        abort(404)
    parsed = _parse_preview_args()
    plugin = next((p for p in widgets if p.id == parsed["widget_id"]), None)
    if plugin is None:
        plugin = widgets[0]

    # ``cell_options`` from the plugin manifest drive the form-builder.
    # Each entry shape: ``{name, type, label, default?, choices?, secret?}``
    # , same schema the page editor reads. Defaults override URL-supplied
    # values only when the URL omits a field, so reloading the page with
    # an explicit blank still wins over the manifest default.
    #
    # Materialised through the page editor's helper so ``choices_from``
    # options (the plugin resolves those at edit time) arrive with concrete
    # choices. Reading the raw manifest here rendered every dynamic dropdown
    # in this preview empty, for every widget that uses one.
    from app.page_routes import _materialize_cell_options

    schema = list(_materialize_cell_options([plugin]).get(plugin.id) or [])
    supplied_opts: dict[str, Any] = parsed["cell_options"]
    form_values: dict[str, Any] = {}
    for spec in schema:
        name = spec.get("name")
        if not isinstance(name, str):
            continue
        if name in supplied_opts:
            form_values[name] = supplied_opts[name]
        else:
            form_values[name] = spec.get("default", "")

    return render_template(
        "widget_preview.html",
        widget=plugin,
        widgets=widgets,
        themes=_MATRIX_THEMES,
        styles=_MATRIX_STYLES,
        panels=_PREVIEW_PANELS,
        locales=_preview_locales(),
        theme_id=parsed["theme_id"],
        style_id=parsed["style_id"],
        locale_id=parsed["locale_id"],
        panel_id=parsed["panel_id"],
        panel_w=parsed["panel_w"],
        panel_h=parsed["panel_h"],
        panel_label=parsed["panel_label"],
        sample=parsed["sample"],
        schema=schema,
        form_values=form_values,
        opts_json=json.dumps(supplied_opts) if supplied_opts else "",
    )


@bp.get("/_test/preview/page")
def test_widget_preview_page() -> str:
    """Iframe target for ``/_test/preview``: renders the synthetic
    multi-cell page through ``compose.html`` with preview-mode badges
    so the cells get their "1 · widget_id" tags. The parent
    ``widget_preview.html`` embeds this in a single iframe.

    Dev-only, same gate as ``/_test/render``."""
    if not (current_app.debug or current_app.testing):
        abort(404)
    parsed = _parse_preview_args()
    plugin = _registry().get(parsed["widget_id"])
    # No widget picked yet, surface a blank synthetic page rather than
    # 404. Cells stay unassigned so the reviewer sees seven empty
    # placeholders instead of an opaque error.
    widget_id = "" if plugin is None else plugin.id
    page = _build_preview_page(
        plugin_id=widget_id,
        panel_w=parsed["panel_w"],
        panel_h=parsed["panel_h"],
        theme_id=parsed["theme_id"],
        style_id=parsed["style_id"],
        cell_options=parsed["cell_options"],
    )
    return render_template(
        "compose.html",
        page=_hydrate_page(page, preview=True, sample=parsed["sample"], locale=parsed["locale_id"]),
        for_push=False,
        preview_mode=True,
    )


@bp.get("/_test/widgets")
def test_widget_gallery() -> str:
    """All widgets at every supported size, iframed via /_test/render.

    Dev-only review surface, lets you scan every widget's render in
    one place so you can spot regressions or queue tweaks. Each iframe
    is lazy-loaded so opening the page doesn't fire 100+ widget fetches
    at once.
    """
    if not (current_app.debug or current_app.testing):
        abort(404)
    widgets = sorted(_registry().widgets(), key=lambda p: p.name.lower())
    rows = []
    for plugin in widgets:
        supported = plugin.manifest.get("supports", {}).get("sizes") or ["md"]
        sizes = [s for s in ("xs", "sm", "md", "lg") if s in supported]
        rows.append(
            {
                "id": plugin.id,
                "name": plugin.name,
                "description": plugin.manifest.get("description") or "",
                "icon": plugin.manifest.get("icon"),
                "version": plugin.manifest.get("version") or "",
                "sizes": sizes,
            }
        )
    return render_template(
        "widget_gallery.html",
        widgets=rows,
        size_dims=SIZE_DIMENSIONS,
        locales=_preview_locales(),
    )
