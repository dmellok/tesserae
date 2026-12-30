"""tesserae-mcp — the stdio MCP bridge an AI agent connects to.

A thin client over a running Tesserae's ``/api/mcp`` HTTP surface. It exposes
tools an agent uses to build **freeform (canvas) dashboards**: discover widgets
and devices, create + edit a canvas, **render a preview image** to check its own
work, and push to a panel.

Tesserae side: agent access is on by default (Settings → System → MCP holds the
switch and the token).

Config via environment:
- ``TESSERAE_URL``        base URL of a running Tesserae (default http://127.0.0.1:8765)
- ``TESSERAE_MCP_TOKEN``  the MCP token (optional when the agent runs on the same
                          machine as Tesserae, since loopback is trusted)

Run it as ``tesserae-mcp`` (console script) or ``python -m tesserae_mcp``.
"""

from __future__ import annotations

import functools
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

__version__ = "0.25.0"

_BASE = os.environ.get("TESSERAE_URL", "http://127.0.0.1:8765").rstrip("/")
_TOKEN = os.environ.get("TESSERAE_MCP_TOKEN", "").strip()

# Payload shape of GET /api/mcp/instructions this bridge understands. The server
# bumps its own schema only when the response *shape* changes; the docs text can
# change freely without a bump. A mismatch means the bridge falls back to the
# embedded copy below rather than trusting a shape it can't read.
_DOCS_SCHEMA = 1

# The two tools that write a canvas document, so their description carries the
# doc-shape. Kept out of the served per-tool text so the shape is stated once.
_DOC_SHAPE_TOOLS = ("set_canvas", "add_element")

# The canvas-document shape, embedded in the set_canvas tool description so the
# agent knows exactly what to write.
_DOC_SHAPE = """A canvas document is JSON:
{
  "w": int, "h": int,                 # artboard size in px (match the target panel)
  "theme": str, "style": str,         # ids from list_widgets(section="appearance")
  "font": str, "bg": str,             # optional font id (bundled, or a webfont cached with add_font) and background colour override
  "els": [ <element>, ... ]           # painted in list order: first = back, last = front
}
Elements may sit partly off the panel (it clips at the edge). Each element has a
unique "id" and a box "x","y","w","h" (px, top-left origin; x/y may be negative),
plus optional "opacity" (0-100) and "rotate" (degrees). By "kind":
- widget:  {"kind":"widget","widget":"<key>","fragment":"full","options":{...}}
           <key> from list_widgets(); "fragment" from that widget's fragments (or "full");
           "options" per get_widget_options(<key>).
- text:    {"kind":"text","text":"...","color":"<css or var(--accent-1)>","size":<px, 0=auto>,"align":"left|center|right"}
- rect:    {"kind":"rect","color":"...","fill":true,"stroke":<px>,"radius":<px>}
- ellipse: {"kind":"ellipse","color":"...","fill":true,"stroke":<px>}
- line:    {"kind":"line","color":"...","stroke":<px>}
- icon:    {"kind":"icon","icon":"<name or ph-name>","color":"...","weight":"thin|light|regular|bold|fill|duotone"}
           1500+ Phosphor names; don't guess, search them with list_icons(q)
           (a wrong name renders a blank box, no error; render_report().icon_invalid flags it).
- data:    {"kind":"data","source":"<widget key>","options":{...},"field":"<path>",
            "display":"text|number|line|bar|sparkline","format":"","unit":"","precision":0,
            "label":"","color":"...","size":<px, 0=auto>,"align":"..."}
           Binds a widget's data field to a scalable value or graph. "source" is a widget key from
           list_widgets(); configure it via "options" (get_widget_options). Use probe_widget_data(source,
           options) to see the real data shape before choosing "field". "format" (text/number only) is a
           date pattern ("HH:mm","MMM d","ddd HH:mm"), "relative", or a number pattern ("0.0").
- html:    {"kind":"html","html":"<div>…</div>","css":"div{…}"}
           A mini widget from static HTML + CSS in a sandboxed iframe (no scripts, no network).
- svg:     {"kind":"svg","html":"<svg …>…</svg>","css":""}   -- raw SVG, scaled to fill the box.
- code:    {"kind":"code","sources":[{"key":"<widget key>","options":{...},"name":"weather"}, ...],
            "html":"…","css":"…","js":"…"}
           HTML + CSS + JS fed by ANY number of widgets' live data. Each source in "sources" is a widget
           ({key, options, optional name}); its fetched data is injected into a sandboxed iframe as
           ctx.data[name] (name falls back to key). So two sources named "weather" and "transit" give you
           ctx.data.weather and ctx.data.transit. Your "js" builds the DOM from them (also ctx.options,
           ctx.w, ctx.h). The frame runs scripts and can load remote IMAGES (<img src="https://...">, e.g.
           a Spotify album cover from ctx.data or an Unsplash photo URL), but has NO readable network
           (fetch/XHR blocked) and NO same-origin access -- source data is delivered, never fetched -- and
           renders ONCE (e-ink is static -- no interactivity or animation).
           Use this for custom layouts/formatting a "data" primitive can't express, or to combine widgets.
           Call probe_widget_data(key, options) per source to see field shapes, then read those paths off
           ctx.data.<name>. Example js: "document.body.textContent = Math.round(ctx.data.weather.current.temp)+'°'".
           These libraries are preloaded in the sandbox (each auto-loads only when your code references
           it by the global shown, so unused ones cost nothing). No script-fetch, so they're your toolkit:
             - Chart.js -> window.Chart. Charts to a <canvas>. Animations are already off. On e-ink there's
               no hover, so bake values in: also reference ChartDataLabels (chartjs-plugin-datalabels,
               auto-registered) and add datalabels to a dataset/options to print values on bars/points.
               A Sankey chart type (chartjs-chart-sankey) is registered too (type:'sankey') for flow diagrams.
             - canvas-gauges -> RadialGauge / LinearGauge. Dials + meters (temperature, fuel-style).
             - dayjs -> dayjs(...). Date/time parse + format; utc + timezone plugins are pre-extended, so
               dayjs.utc(...) and dayjs(...).tz("Europe/Berlin") work. Use for formatting ctx.data times.
             - qrcode -> qrcode(typeNumber, ecc). QR codes; render .createSvgTag() or .createImgTag().
             - marked -> marked.parse(md). Markdown -> HTML string; assign to an element's innerHTML.
             - chroma -> chroma(...). Colour parsing/scales for rich fills + gradients. Use the full
               spectrum: the renderer dithers to the panel, so you do NOT need to snap to the raw
               palette. Reserve exact palette hex (list_devices()) only for fine text/icons where
               dithering would look noisy.
             - SVG -> SVG(). @svgdotjs/svg.js for programmatic vector graphics (rings, arcs, badges).
             - Phosphor icons, all six weights: <i class="ph-bold ph-heart"></i> (also ph (regular),
               ph-thin, ph-light, ph-fill, ph-duotone). Each weight's font is inlined only when its
               class appears in your code. Search the 1500+ valid names with list_icons(q) rather than
               guessing. Two traps: regular weight needs BOTH classes (class="ph ph-heart" -- ph-heart
               alone renders nothing), and a wrong slug renders a BLANK BOX with no error;
               render_report().icon_invalid names bad icon refs, check it whenever you placed icons.
             - Fonts: any bundled font (list_widgets(section="appearance").fonts) works in the
               sandbox by family name, e.g. `font-family: "Fira Code"` or `"Press Start 2P"`. Only
               fonts your code actually names are inlined, so there's a broad programming + pixel set
               available at no cost until used.
           Every one of those is chosen by matching your code, so render_report().injected_libs
           reports what got inlined and the token that triggered it -- check it if an element
           renders styled in a way you didn't author. To take no ambient CSS or JS at all (an
           element that hand-authors its own SVG and styling), set "autolibs": false on it; nothing
           is then injected, icon classes and bundled font names included.
           Chart.js example: put a <canvas id="c"> in "html", then in "js":
           "new Chart(document.getElementById('c'),{type:'line',data:{labels:[...],
           datasets:[{data: ctx.data.weather.hourly.map(h=>h.temp)}]}})".

INTERACTIVE CONTROLS -- two ways, don't mix them up:
  * Want a BUTTON, SWITCH, SLIDER, or STEPPER (a control the user names)? Use a TYPED TOUCH PRIMITIVE
    {"kind":"button"|"switch"|"slider"|"stepper", ...} (see "TOUCH PRIMITIVES" below). This is the
    DEFAULT for any control asked for by name; the firmware draws it, you don't style it. "Add a
    button" -> {"kind":"button"}, NOT a rect with on_tap.
  * Want to make an EXISTING visual (a widget, a shape, a code element's output) respond to a tap
    without drawing a control? Add "on_tap"/"on_swipe"/"on_slide" to that element (TAP ACTIONS below).

TAP ACTIONS ("on_tap"/"on_swipe"/"on_slide" on ANY element -- make an existing element respond to taps):
  Touch-capable displays report a stroke; the server hit-tests it against regions extracted from the
  RENDERED layout (so they track the design, no coordinates to hand-place) and dispatches the action.
  Add any of these optional fields to an element:
    "on_tap":   an action spec -- a STRING ("refresh", "rotate_next", "rotate_prev", "step:<n>",
                "page:<page_id>", "webhook:<url>") OR a Home Assistant service-call OBJECT
                {"action":"ha","domain":"light","service":"turn_on","data":{"entity_id":"light.x", ...}}.
    "on_swipe": {"up":"<spec>","down":"<spec>","left":"<spec>","right":"<spec>"} -- each value is a
                string spec OR a Home Assistant object, same forms as on_tap. A bare object with no
                up/down/left/right key won't fire and is reported in render_report().tap_invalid.
    "on_slide": {"axis":"x"|"y","action":<spec>} -- the element becomes a SLIDER: the stroke's end
                point maps to an absolute 0-100 value along the axis (vertical fills upward; a plain
                tap sets the value at that point) and replaces "{value}" in the action. e.g. a
                one-stroke dimmer: {"action":"ha","domain":"light","service":"turn_on",
                "data":{"entity_id":"light.x","brightness_pct":"{value}"}}, or "webhook:https://…/set/{value}".
  - hotspot: {"kind":"hotspot", <box>, "on_tap"|"on_swipe"|"on_slide": ...} -- paints NOTHING; an
    invisible tap target you position over anything (e.g. over part of a code element's output).
  Code element named actions: give a "code" element "actions":{"<name>":<spec>, ...} and reference
    them from its markup as data-on-tap="@name" (also data-on-swipe / data-on-slide), in static HTML
    or JS-built DOM. Structured (HA) specs stay in validated config; the markup holds a plain @name.
    An @name with no matching entry is reported in render_report().tap_dangling.
  HOME ASSISTANT action shape (READ THIS -- getting it wrong makes the action silently no-op):
    canonical: {"action":"ha","domain":"<domain>","service":"<service>","data":{"entity_id":"<id>", ...}}.
    The entity_id and any service fields (brightness_pct, etc.) go INSIDE "data". These forgiving
    variants are also accepted and normalise to the canonical form: omitting "action" when you give a
    "service" (it's inferred), a dotted "service":"light.turn_on" (splits into domain+service), a
    top-level "entity_id", the HA-native "target":{"entity_id":...}, service fields at the top level
    beside entity_id (brightness_pct etc. are folded into data), and a comma-joined entity_id string
    (split into the list HA wants). Sliders substitute the 0-100
    value into "{value}" (also "$value"), which becomes a number for fields like brightness_pct.
    Execution is SERVER-SIDE via the ha_core plugin's connection (base URL + long-lived token in
    Settings -> Plugins -> Home Assistant Core), a POST to /api/services/<domain>/<service>. This is
    NOT the read-only ha_service data source; you do NOT need a "callable" service source.
  On-device requirement: the target panel must be touch-capable (list_devices() shows "touch": true,
    e.g. the reTerminal E1003) AND running firmware that reports touch. On a display-only panel these
    fields render but never fire.

TOUCH PRIMITIVES (button / switch / slider / stepper -- the DEFAULT for interactive controls):
  Typed controls the FIRMWARE draws + owns (the render reserves a blank rect); it hit-tests locally
  and reports the action. Reach for these whenever the user asks for a button/switch/slider/stepper:
    {"kind":"button",  <box>, "label":"Movie", "icon":"<phosphor>"?, "on_tap":<action spec>} -- fires on_tap.
    {"kind":"switch",  <box>, "label":"Desk", "value_key":"ha:<entity>", "state":"on"|"off"?} -- taps
      toggle the bound entity and reflect its live state (no on_tap; the toggle is derived).
    {"kind":"slider",  <box>, "axis":"x"|"y", "value_key":"ha:<entity>[:<attr>]",
      "value_min":0, "value_max":100, "value_step":5} -- drag sets the bound value.
    {"kind":"stepper", <box>, "value_key":"ha:<entity>", "value_min":0, "value_max":30, "value_step":1}.
  On-device: shown on touch panels running the touch-v3 firmware; a display-only panel renders the
  reserved (blank) rect but no control. The action spec forms (HA object, etc.) match TAP ACTIONS above.
  Code element named actions: give a "code" element "actions":{"<name>":<spec>, ...} and reference
    them from its markup as data-on-tap="@name" (also data-on-swipe / data-on-slide), in static HTML
    or JS-built DOM. Structured (HA) specs stay in validated config; the markup holds a plain @name.
    An @name with no matching entry is reported in render_report().tap_dangling.
  Actions you set through THESE tools are trusted config, so webhook + HA calls dispatch. The same
  action written into raw widget markup is limited to navigation (refresh/rotate/step/page) for
  safety.
  STABLE REGION IDS (protocol v2 panels -- list_devices entry carries "proto": {"v": 2}): these
  panels hit-test touch locally against per-region ids and give instant local feedback (invert,
  pre-shipped state tiles, live slider thumbs), with the server confirming by patch. Canvas
  elements are pinned automatically by their element id; interactive nodes INSIDE code-element
  markup should carry data-touch-id="<stable-name>" so the id survives markup edits -- an
  unpinned markup region gets a content-hash id that can churn, silently downgrading its instant
  feedback to a plain invert. Harmless and ignored on v1 panels, so add it whenever you author
  interactive code-element markup.
  VERIFY with render_report(): tap_regions lists every region that rendered (with its stable
  touch_id when pinned), tap_dangling lists unresolved @name refs, and tap_invalid lists regions
  whose action would NOT dispatch (with the box + gesture + reason). A region in tap_regions was
  only STORED; it will fire only if tap_invalid is empty. Always check tap_invalid == [] before
  trusting a touch dashboard.

LIVE BINDINGS ("bind" on ANY element -- makes a SHAPE reflect data):
  Data elements auto-update, but shapes (rect/ellipse/icon/line/text) are static geometry.
  Add "bind": [ <binding>, ... ] to drive a shape's props from data each render (in lockstep
  with data elements, no polling). A binding is:
    {"source":"<widget key>","options":{...},"field":"<path>","transform":"<t>","params":{...}}
  transforms:
    position -- scalar to a coordinate: {"axis":"x"|"y","in":[lo,hi],"out":[p0,p1],"center":<elemSize>}
                lo/hi may be numbers OR other field paths (e.g. "sun.riseMin").
    length   -- scalar to a size: {"dim":"w"|"h","in":[lo,hi],"out":[minPx,maxPx],"anchorMax":<px>?}
    pick     -- integer field indexes arrays: {"set":{"x":[...],"color":[...],...},"center":<elemSize>?}
    color    -- scalar to a colour by ascending thresholds: {"stops":[[max,"#hex"],...],"else":"#hex"}
    gradient -- scalar interpolated smoothly along colour stops: {"stops":[[value,"#hex"],...]}
                (quantised to the panel palette on e-ink; a value-driven gradient, not animation)
    icon     -- code/string to a Phosphor glyph: {"table":{"<code>":"ph-name"},"default":"ph-name"}
  Several bindings combine (e.g. bind x by position AND colour by threshold). A binding that
  can't resolve its value is skipped, so the element keeps its authored props.

DATA SOURCES (how every data-bearing element pulls from widgets):
  A "source" is always a WIDGET, referenced by its list_widgets() key plus an "options" object
  (the same shape get_widget_options(key) returns, e.g. a weather location or an HA entity_id).
  Tesserae fetches that widget's data server-side at render time; you read fields out of it.
  Three element kinds consume sources, all the same way:
    - data     -> ONE source ("source" + "options"), shown as a scalar/chart via "field".
    - bind     -> ONE source per binding, drives a shape's geometry/colour/icon.
    - code     -> MANY sources (the "sources" array), each named, injected as ctx.data.<name>.
  Workflow for any of them:
    1. Pick the widget key from list_widgets().
    2. Configure it with get_widget_options(key) -> set "options".
    3. probe_widget_data(key, options) -> returns "data_source" (live|sample|error), the real
       "data", and a "fields" list of bindable dot-paths with sample values. Do this BEFORE
       choosing a "field" / writing code, so you use paths that exist.
  Combining widgets is ONLY possible with a code element: give it several sources with distinct
  names and read ctx.data.<nameA>, ctx.data.<nameB>, ... (e.g. weather + transit + calendar in one
  card). The SAME (key, options) is fetched once and shared across every element that uses it, so
  reusing a source across elements is free. A source that errors still appears (as ctx.data.<name> =
  null for code, or the sample/error state for data), so guard for missing data in your code.

FIELD PATHS ("field" on data elements):
  dotted -- "current.temp"
  array index -- "hourly.0.temp"  (or "hourly[0].temp")
  pluck (for charts) -- "series.*.total"  (or "series[].total")  maps .total over every item of
     the array "series", yielding an array of numbers. Charts (line/bar/sparkline) need a field that
     resolves to an array of numbers -- use pluck to get one from an array-of-objects.
  probe_widget_data() returns a "fields" list of the bindable paths (with sample values), so you
  don't have to reverse-engineer the shape.

EDITING WITHOUT RESENDING EVERYTHING:
  update_element / delete_element / patch_canvas change one thing without re-sending the whole
  document (cheaper, fewer errors on a big canvas). add_element appends one. For a code element,
  append_code(page_id, element_id, field, text) appends to its html/css/js and saves each time, so
  an open editor re-renders after each chunk -- stream a code element in line by line for a live
  build instead of one big post at the end (add the empty code element first, then append).

AVOID CLOBBERING A CONCURRENT EDIT:
  get_canvas() returns a "rev". Pass it as base_rev to a write; if the page changed since (someone
  edited it in the UI, or another agent), the write returns HTTP 409 with the current rev, so you
  re-read instead of overwriting.

LAY OUT BY INTENT, NOT PIXELS:
  arrange(box, layout, count) returns aligned child boxes (grid/row/column) to spread across your
  elements -- no hand-computed x/y. measure_text() tells you how wide text renders so a box fits
  its content (prevents clipping). render_report() reads back what actually rendered (per-element
  value, overflow flags, live-vs-sample, colours) so you verify without eyeballing the PNG.

MATCH THE HARDWARE:
  list_devices() reports each panel's colour capability (color_mode, the renderable palette as hex,
  and a "mono" flag). The panel does NOT paint only those raw inks: the renderer dithers the
  full-colour composition down to them, so rich colours, gradients, and photos reproduce as
  blended approximations. A red+yellow dither reads as orange at panel DPI.
  So DESIGN IN FULL COLOUR; don't flatten a layout to the handful of pure palette inks
  (that's the common mistake -- it throws away everything dithering buys you and looks poster-flat).
  Two caveats: (1) reserve exact palette hex for FINE detail -- thin text, hairline rules, small
  icons -- where dithering reads as speckle; (2) honour the "mono" flag, going grayscale only on a
  genuinely 1-2 colour panel. The palette is a fidelity guide for fine detail, not a straitjacket
  for the whole design.
"""


def _request(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, bytes, str]:
    """Call the Tesserae MCP API. Returns (status, raw_bytes, content_type)."""
    status, raw, headers = _open(method, path, body)
    return status, raw, headers.get("Content-Type", "")


def _open(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, bytes, Any]:
    """Call the Tesserae MCP API. Returns (status, raw_bytes, headers): the
    headers a mapping whose .get is not case-sensitive (an HTTPMessage)."""
    url = f"{_BASE}/api/mcp{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    # Cloudflare (and similar WAFs) block urllib's default "Python-urllib/x.y"
    # user agent, so identify ourselves explicitly.
    req.add_header("User-Agent", f"tesserae-mcp/{__version__}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if _TOKEN:
        req.add_header("Authorization", f"Bearer {_TOKEN}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers if exc.headers else {}
    except urllib.error.URLError as exc:
        detail = getattr(exc, "reason", exc)
        raise RuntimeError(
            f"Cannot reach Tesserae at {_BASE} ({detail}). Is it running, and is agent "
            f"access switched on in Settings → System → MCP?"
        ) from exc


def _truncate_payload(value: Any, max_items: int, _path: str = "data") -> tuple[Any, list[str]]:
    """Shorten long lists in a probe payload, returning (value, trimmed paths).

    A widget's data is for picking field paths, so the SHAPE matters and the
    hundredth row does not. A 24h Home Assistant history overflows the MCP
    result limit with no truncation, which leaves the whole result unusable and
    the only recourse grepping a saved tool-result file.

    Each trimmed list keeps its first ``max_items`` entries, and its parent
    object gains ``<key>__truncated`` naming the real length, so the shape stays
    self-describing rather than silently looking short. Dicts recurse; scalars
    pass through untouched.
    """
    dropped: list[str] = []
    if isinstance(value, list):
        out_list: list[Any] = []
        for i, item in enumerate(value[:max_items]):
            child, child_dropped = _truncate_payload(item, max_items, f"{_path}[{i}]")
            out_list.append(child)
            dropped.extend(child_dropped)
        if len(value) > max_items:
            dropped.append(f"{_path} ({len(value)} items)")
        return out_list, dropped
    if isinstance(value, dict):
        out_dict: dict[str, Any] = {}
        for key, item in value.items():
            child, child_dropped = _truncate_payload(item, max_items, f"{_path}.{key}")
            out_dict[key] = child
            dropped.extend(child_dropped)
            if isinstance(item, list) and len(item) > max_items:
                out_dict[f"{key}__truncated"] = {
                    "total": len(item),
                    "shown": max_items,
                }
        return out_dict, dropped
    return value, dropped


_CATALOG_SUMMARY_KEYS = (
    "key",
    "id",
    "name",
    "title",
    "summary",
    "desc",
    "description",
    "fragments",
)


def _summarise_catalog(catalog: dict[str, Any]) -> dict[str, Any]:
    """Trim the widget list to what "which widget do I want" needs.

    The full catalog is ~95k characters, past the MCP result cap, so it spools to
    a file the caller then has to grep, which is worse than useless for a
    question this cheap. Each widget keeps its identity, one-line description and
    fragment list; its full option schema is dropped, because
    get_widget_options(key) is the call that answers that and it answers it for
    one widget instead of every widget at once.

    Everything that isn't the widget list passes through untouched: the
    libraries block and the appearance / icons descriptors are small, and they
    are exactly the parts a summary could not stand in for.
    """
    out: dict[str, Any] = {}
    trimmed = 0
    for block, value in catalog.items():
        if block != "widgets" or not isinstance(value, list):
            out[block] = value
            continue
        items: list[Any] = []
        for w in value:
            if not isinstance(w, dict):
                items.append(w)
                continue
            slim = {k: w[k] for k in _CATALOG_SUMMARY_KEYS if k in w}
            if len(slim) < len(w):
                trimmed += 1
            items.append(slim)
        out[block] = items
    if trimmed:
        out["summarised"] = {
            "widgets": trimmed,
            "note": (
                "Each widget is trimmed to its identity + description + fragments. "
                "Call get_widget_options(key) for one widget's full option schema, "
                "or list_widgets(full=True) for the unsummarised catalog."
            ),
        }
    return out


def _json(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """Call the API expecting JSON. Non-2xx bodies are returned as-is (so the agent
    sees 422 validation details) rather than raised."""
    status, raw, _ = _request(method, path, body)
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {"error": raw.decode("utf-8", "replace")}
    if status >= 400 and isinstance(parsed, dict):
        parsed.setdefault("_status", status)
    return parsed


def _scene_from(scene: dict[str, Any] | None, scene_path: str) -> dict[str, Any] | None:
    """The scene a native-scene tool was given: inline, or read from a local
    JSON file by this bridge (so a large scene never has to pass through the
    agent's own output). Never both."""
    if not scene_path:
        return scene
    if scene is not None:
        raise RuntimeError('give "scene" or "scene_path", not both')
    path = Path(scene_path).expanduser()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"cannot read scene_path {str(path)!r}: {exc.strerror or exc}") from exc
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"scene_path {str(path)!r} is not JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise RuntimeError(
            f"scene_path {str(path)!r} holds a JSON {type(doc).__name__}, not a scene object"
        )
    return doc


def _native_notes(headers: Any) -> str:
    """The words a native preview's headers carry: the scene's warnings and,
    for a preview over time, where things moved. Empty when there are none."""
    lines: list[str] = []
    try:
        warned = json.loads(headers.get("X-Scene-Warnings") or "[]")
    except ValueError:
        warned = []
    if warned:
        count = headers.get("X-Scene-Warning-Count") or str(len(warned))
        lines.append(f"Scene warnings ({count}; the scene still draws, these parts may not):")
        lines.extend(f"- {w}" for w in warned)
    regions = headers.get("X-Motion-Regions")
    if regions is not None:
        try:
            boxes = json.loads(regions)
        except ValueError:
            boxes = []
        if boxes:
            lines.append(
                "Moved over the span (glass pixels, [x, y, w, h], outlined on the sheet): "
                + ", ".join(json.dumps(b) for b in boxes)
            )
        else:
            lines.append("Nothing moved over the span: every frame is the same.")
    return "\n".join(lines)


def _fetch_docs() -> dict[str, Any]:
    """Pull the canonical agent-facing docs from a running Tesserae, so a
    server-side copy / capability change goes live on the next agent connection
    with no bridge republish.

    Reads the handshake ``instructions``, the canvas ``doc_shape``, per-tool
    descriptions (``tool_docs``), and ``bridge`` (the release that Tesserae ships
    with, so we can tell the agent this bridge is behind).

    Returns whichever of those it could read, or ``{}`` on any failure --
    unreachable server, agent access switched off (404), an older Tesserae without
    the endpoint, or a payload schema this bridge doesn't understand. The caller
    falls back to the embedded copy per key, so the bridge always works offline.
    """
    try:
        status, raw, _ = _request("GET", "/instructions")
    except Exception:
        return {}
    if status != 200 or not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict) or data.get("schema") != _DOCS_SCHEMA:
        return {}
    out: dict[str, Any] = {}
    for key in ("instructions", "doc_shape"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val
    served_tools = data.get("tool_docs")
    if isinstance(served_tools, dict):
        # Per-tool descriptions, keyed by tool name. Take only non-empty strings:
        # a malformed entry falls back to this bridge's own docstring rather than
        # registering a tool with no description at all.
        out["tool_docs"] = {
            str(name): text
            for name, text in served_tools.items()
            if isinstance(text, str) and text.strip()
        }
    served_bridge = data.get("bridge")
    if isinstance(served_bridge, dict):
        out["bridge"] = served_bridge
    return out


def _version_tuple(text: str) -> tuple[int, ...] | None:
    """``"0.13.0"`` -> ``(0, 13, 0)``; None if it isn't plain dotted numbers.
    Deliberately strict and stdlib-only -- the bridge has no packaging dep, and
    an unparseable version should simply mean "say nothing"."""
    parts = text.strip().split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def _upgrade_note(served_bridge: Any) -> str:
    """A line appended to the handshake instructions when Tesserae ships a newer
    bridge than this one, so the agent can tell the operator instead of silently
    running against stale tool descriptions.

    Empty string whenever we can't be sure: no ``bridge`` block, an unparseable
    version on either side, or a bridge that's level with (or ahead of) the
    server, which is the running-from-a-clone case."""
    if not isinstance(served_bridge, dict):
        return ""
    latest = str(served_bridge.get("latest") or "")
    mine = _version_tuple(__version__)
    theirs = _version_tuple(latest)
    if mine is None or theirs is None or theirs <= mine:
        return ""
    upgrade = str(served_bridge.get("upgrade") or "pipx upgrade tesserae-mcp")
    return (
        f"\n\nBRIDGE OUT OF DATE: this is tesserae-mcp {__version__}; the connected Tesserae "
        f"ships {latest}. Tool descriptions and result handling come from the installed bridge, "
        f"so some tools may be missing or documented wrongly here. Tell the operator to run "
        f"`{upgrade}` on this machine and restart you. Carry on in the meantime."
    )


# Sent to the connecting agent at handshake (FastMCP ``instructions``) so it drives
# the compose loop the way the canvas surface expects, the operator prompt lives with
# the tools instead of being pasted in by hand.
_INSTRUCTIONS = """\
You compose Tesserae canvases through these tools (mcp__tesserae__*). Work this loop.

DEFAULT TO THE CODE ELEMENT. For anything beyond a trivial single-widget page, build the
dashboard as a `code` element: HTML/CSS/JS fed by any number of widget sources (read as
ctx.data.<name>), with the vendored toolkit available (Chart.js, canvas-gauges, dayjs, qrcode,
marked, chroma, SVG.js, Phosphor icons). It gives full control over layout, typography, and
styling that the widget/data/shape elements can't match, and it's the only way to combine
several widgets into one cohesive design. Reach for a bare widget/data/shape element only when
the page really is just one widget, or a couple of standalone values.

START HERE (do this first, before designing the layout):
- list_devices() -> pick the target panel(s). create_canvas_page(name, w, h) sized to that
  panel's dims, then bind_devices(page_id, [device_ids]) RIGHT AWAY -- bind early even if the
  operator didn't explicitly ask. Binding up front fixes the artboard to the real panel and means
  Send / schedule / rotation already target the right hardware; you only rebind if the target
  actually changes. Skip binding only if there are genuinely no devices yet.
- Then add an EMPTY code element and build it up with append_code (streams the html/css/js in a
  chunk at a time; an open editor re-renders after each chunk). Do NOT compose the whole design
  silently and post one giant set_canvas at the end -- that reads as a long pause then a blob.
  Build incrementally and render_preview early and often so the work stays visible and responsive.

LOOP: probe -> place -> render_preview -> render_report -> adjust -> (push).
- get_widget_options(key) before placing, so you fill "options" correctly.
- probe_widget_data(key, options) to get real field dot-paths BEFORE binding any data
  primitive or shape. It reports data_source: live | sample | error, never treat
  sample/error as real.
- add_element (one at a time) or set_canvas (whole layout); for a code element, add it empty then
  append_code in chunks. Elements paint back-to-front in list order (first = back, last = front).
- render_preview(page_id) = the image; render_report(page_id) = machine-readable
  (resolved box, rendered text, overflow_x/y, data_source, colours). Use render_report to
  catch clipping and confirm live data without eyeballing pixels.
- Render looks wrong and the cause isn't visible? render_report(page_id, debug=True) BEFORE
  pixel-hunting: its "diagnostics" section names sandbox script errors (tagged [code-el <id>]),
  failed/404'd assets with URLs (fonts included), per-font-face load status, authored CSS the
  browser silently dropped (selector + declaration + reason), which vendored libs each code
  element inlined, and what gated the screenshot (settle phases + ms). One call, no bisecting.
- Debugging data staleness? Pass fresh=True to render_preview / render_report to bypass the
  last-good fallback and widget caches, so you never chase a stale cached frame.
- If a just-pushed widget shows "Failed to fetch dynamically imported module .../client.js",
  the widget isn't loaded yet (not a canvas problem): it adds an admin blueprint() (a
  restart is pending, poll /healthz then retry), the reload hasn't completed, or client.js
  errored. Reload/restart Tesserae (or wait for the restart) and re-render.

VERIFY EVERY SIZE (this is where layouts break)
- Size token comes from the cell's LONGER side: xs <=200, sm <=400, md <=700, lg >700 px.
- To review a widget across sizes on live data, build one contact-sheet canvas with the same
  widget at lg (~760px), md (~550px), sm (~380px), xs (~180px) boxes plus each fragment
  (e.g. a 430x72 "bar"), all with the same options, and render_preview once. sm/xs are where
  things overflow, check them, not just md.

BINDING & DECORATION
- data element (live NUMBER / TEXT / graph): {kind:"data", source:<key>, options:{...},
  field:"<dot.path from probe>", display:"text|number|line|bar|sparkline", ...}. A wrong
  field simply isn't in probe's list.
- Live SHAPE binding: a data element makes a value live; a "bind" on a shape makes the shape
  itself move / grow / recolour from a field. Add "bind":[{source, options, field, transform,
  params}] to any rect / ellipse / icon / line / text. Transforms: position, length, pick,
  color, gradient (a value interpolated smoothly along colour stops, quantised to the panel
  palette on e-ink), icon. Several combine. Reach for this instead of a static shape whenever
  the shape should track data. Full shape is in the set_canvas tool description.
- Paint from var(--accent-N) / semantic tokens or documented data-identity colours; avoid
  arbitrary hex.

INTERACTIVITY (touch panels): touch is NOT a separate tool. Any element can carry touch actions
as FIELDS you write into the doc-shape (full detail in the set_canvas description):
- "on_tap": a string action ("refresh", "rotate_next", "rotate_prev", "step:<n>", "page:<id>",
  "webhook:<url>") or a Home Assistant object {"action":"ha","domain","service","data":{...}}.
- "on_swipe": {"up":"<spec>","down":"<spec>","left":"<spec>","right":"<spec>"}.
- "on_slide": {"axis":"x"|"y","action":<spec>} turns the element into a slider, the stroke maps to
  0-100 and replaces "{value}" in the action (e.g. HA brightness_pct, or ".../set/{value}").
- "kind":"hotspot" is an invisible tap target you position over anything; a "code" element can take
  an "actions" map referenced from its markup as data-on-tap="@name".
render_report() returns tap_regions + tap_dangling so you can verify what's tappable. Only add
touch actions when the user asks for interactivity, and confirm before wiring a Home Assistant call.

LIVE VALUE SLOTS (overlay-capable panels): devices whose list_devices entry carries an "overlay"
object repaint small regions locally in under a second; its "max_targets" is that panel's
interactive-region budget (8 on the oldest firmware, 64 on current; always read the device's own
number). Three things follow:
- Tap targets on those panels get instant visual echo automatically -- nothing to author.
- If "overlay" reports "schema": 2, taps that fire Home Assistant actions also self-heal: the
  server re-renders after the action and the panel partial-paints just the changed regions within
  a couple of seconds (schema 1 panels converge via a full re-push a few seconds after the tap
  burst). Periodic re-renders that only move small chrome (a header clock) arrive the same way,
  so a clock on the dashboard does not cost these panels a full e-ink flash every tick. Design
  the dashboard to SHOW state normally; do not encode state in tap-echo inversion tricks, avoid
  clocks for flash reasons, or warn the user about stale control panels.
- The element showing a live value can carry data-overlay-key (optional data-overlay-suffix, e.g.
  a degree sign) -- in an authored widget's markup AND inside a canvas code element (its sandbox
  reports slots out the same way it reports touch regions). Keys are "ha:<entity_id>" (state) or
  an attribute path "ha:<entity_id>:attributes.<name>" (e.g. ha:light.desk:attributes.brightness).
  GUARDRAILS the server enforces (stay inside them by design, not by luck): at most 8 slots per
  frame; at most 2 distinct (font-size, weight) pairs across all slots (each pair costs a glyph
  atlas and the firmware carries two); values are the RAW resolved value + suffix, clipped to 47
  chars, drawn from a numeric charset (0-9 . , : - + % degree C F space) -- free text renders as
  blanks, so annotate numeric-ish values, or add data-overlay-map='{"on":"1","off":"0"}' to remap
  non-numeric states into that charset. Verify with render_report(): "overlay_slots" lists the
  annotations that actually extracted, and an empty list against your markup means the annotation
  was lost (zero-size box, hidden, or malformed key). On panels without an "overlay" entry the
  attribute is inert and harmless.
  THE REGION BUDGET IS A HARD CAP on protocol v2 panels ("proto": {"v": 2}): the device
  hit-tests locally against a manifest trimmed to "max_targets", so interactive zones beyond the
  budget DO NOT FIRE AT ALL -- whole sections of an over-budget dashboard feel dead to the user
  (on v1 panels the overflow merely loses its instant echo and still dispatches). The server
  trims by priority -- navigation, then sliders, then taps, then swipes, document order within
  each class -- and logs the dropped region ids by name. So: count your interactive zones
  against the device's advertised "max_targets" before authoring, put the most important
  controls earliest in the document, and split a denser dashboard across deck pages rather than
  exceeding the budget.

PUSH: once the render looks right, push_to_device to the same panel(s) you bound at the start --
device_ids may name several panels and the one render fans out to each, fitted to its own dims.
(You already called bind_devices up front, so scheduling / rotation / the editor's Send are set;
only call it again if the target changed.) Confirm before pushing to a real panel.

WIRE UP NAVIGATION / SCHEDULING (once the pages exist):
- rotations (list_rotations / create_rotation / delete_rotation): cycle a device through several
  pages on a wall-clock cadence; steps are [{page_id, dwell_minutes}]. Bind the step pages first.
- schedules (list_schedules / create_schedule / delete_schedule): push a page to its devices on an
  interval or at a daily time.
- decks (list_decks / create_deck / delete_deck, and suggest_decks): group pages a user navigates
  between (button / touch) and keep them PRE-RENDERED per device so a press or tap is instant. A
  deck is exactly the graph of page:<id> tap/swipe links between pages, so once you have wired
  those links (on_tap:"page:<id>" / on_swipe), call suggest_decks() to get a ready-made deck (graph
  + touch zones filled in) and create_deck() it instead of hand-building the graph. Offer this when
  several pages link to each other. Devices whose list_devices entry carries "deck_cache" go one
  better: they store the deck's frames on local storage (SD) and navigate with the radio off, so
  decks are the single snappiest navigation you can give those panels.
"""


def _off_loop(fn: Any) -> Any:
    """Wrap a blocking tool so it runs on a worker thread.

    FastMCP calls a plain function directly on its one event loop, so a slow
    Tesserae call (a render_preview can take tens of seconds) would stall every
    other request, parallel tool calls included, until it returned. ``wraps``
    keeps the name, docstring and signature FastMCP builds the schema from.
    """

    @functools.wraps(fn)
    async def run(**kwargs: Any) -> Any:
        import anyio.to_thread

        return await anyio.to_thread.run_sync(functools.partial(fn, **kwargs))

    return run


def tool_functions(transport: Any, Image: Any) -> tuple[Any, ...]:
    """The same tools for stdio and built-in chat, with a caller-supplied transport."""

    def list_widgets(
        section: str = "",
        full: bool = False,
        q: str = "",
        fields: list[str] | None = None,
    ) -> Any:
        """List every widget that can be placed on a canvas (with its fragments), the
        vendored code-element libraries (Chart.js, canvas-gauges, dayjs, qrcode,
        marked, chroma, SVG.js, Phosphor), and descriptors for the icon set and the
        appearance options. Search icon names with list_icons().

        The whole catalog runs to ~95k characters, past the tool-result cap, so by
        default each widget is summarised to {key, name, desc, fragments} and the
        library block is returned in full. "desc" is the first sentence of the
        widget's description only. That is enough to answer "which widget do I want";
        follow with get_widget_options(key) for one widget's full description and
        option schema, which is the call that actually matters before placing it.

        When you already know roughly what you want, ask for less. "q" keeps only
        the widgets whose key, name or full description contains every word
        (case-insensitive, punctuation ignored): list_widgets(q="weather") is a
        few widgets instead of forty. "fields" names the per-widget fields to
        return, e.g. ["name", "desc"]; "key" is always included so the entry can
        still be passed to get_widget_options. Valid fields are key, name, icon,
        desc, fragments, updates_on_change, updates_on_schedule and strings; an
        unknown one is an error listing them. A filtered result carries a
        "filter" block with how many of the catalog's widgets matched, so an
        empty list means nothing matched, not that there are no widgets.

        The theme / style / font lists are not in the default response: "appearance"
        carries only a count of each. Call list_widgets(section="appearance") to get
        the full lists, and only when you are setting a page's theme, style or font;
        placing widgets never needs them.

        "section" narrows to one top-level block ("widgets", "appearance",
        "libraries", "icons"). "full" returns the unsummarised catalog for the rare
        case that needs it, and will likely overflow the cap."""
        if section == "appearance" and not full:
            # The catalog carries only counts for these (#257); the lists live
            # behind their own read so a build that never restyles never pays
            # for them.
            return {"appearance": transport._json("GET", "/appearance")}
        params: dict[str, str] = {}
        if q and q.strip():
            params["q"] = q.strip()
        wanted = [f.strip() for f in (fields or []) if isinstance(f, str) and f.strip()]
        if wanted:
            params["fields"] = ",".join(wanted)
        path = "/catalog" + ("?" + urllib.parse.urlencode(params) if params else "")
        out = transport._json("GET", path)
        if full or not isinstance(out, dict):
            return out
        if section:
            narrowed: dict[str, Any] = {section: out.get(section)}
            if "filter" in out:
                narrowed["filter"] = out["filter"]
            return narrowed
        if wanted:
            # The server already trimmed each entry to exactly the fields asked
            # for (and summarised desc); the local summary would drop any of
            # them that isn't in its own key list.
            return out
        return _summarise_catalog(out)

    def add_font(
        family: str,
        weights: list[int] | None = None,
        styles: list[str] | None = None,
        subsets: list[str] | None = None,
        url: str = "",
        weight: int = 400,
        style: str = "normal",
    ) -> Any:
        """Cache a webfont on the server so pages and code elements can use it by name
        with no network at render time. family + weights (default [400, 700]) +
        styles (default ["normal"]) fetches it from Google Fonts once; family + url
        stores one face from a direct .woff2 / .ttf / .otf URL (repeat per weight).
        Only the latin subset is kept unless "subsets" says otherwise, which keeps a
        CJK family like Shippori Mincho small. Returns {id, name, weights, styles,
        bytes, usage}. Afterwards `font-family: 'Shippori Mincho', serif` in a code
        element's CSS renders the cached face (autolibs inlines it like a bundled
        font), and "font": "<id>" on the page sets it canvas-wide. Keep the fallback
        stack: a deleted cache entry degrades to it rather than failing. A <link>
        or @import to a font CDN never works in the sandbox; this is the way."""
        body: dict[str, Any] = {"family": family}
        if url:
            body.update({"url": url, "weight": weight, "style": style})
        else:
            if weights is not None:
                body["weights"] = weights
            if styles is not None:
                body["styles"] = styles
            if subsets is not None:
                body["subsets"] = subsets
        return transport._json("POST", "/fonts", body)

    def list_fonts() -> Any:
        """The cached webfonts (id, name, weights, styles, subsets, bytes). Bundled
        families are in list_widgets(section="appearance").fonts, where cached ones
        also appear with "source": "cached"."""
        return transport._json("GET", "/fonts")

    def delete_font(font: str) -> Any:
        """Remove a cached webfont by id or family name. Pages that named it fall back
        to the default font; code elements to their CSS fallback stack."""
        return transport._json("DELETE", f"/fonts/{font}")

    def list_icons(q: str = "", limit: int = 100) -> Any:
        """Search the vendored Phosphor icon set (all six weights) by case-insensitive
        substring, so you pick a real slug instead of guessing. The query is
        normalised to slug form first (a "ph-" prefix is stripped, underscores become
        dashes), so q="ph-heart" and q="calendar_heart" both match. Use a returned
        slug as an icon element's "icon" value, or in code-element markup as ph-<slug>
        (weight via ph / ph-bold / ph-thin / ph-light / ph-fill / ph-duotone; regular
        weight needs BOTH classes, class="ph ph-heart" -- ph-heart alone renders
        nothing). An icon name that isn't in this set renders a BLANK BOX with no
        error; render_report().icon_invalid names such references after the fact.
        Empty "q" returns a capped sample plus the total; "limit" caps results
        (max 500)."""
        path = f"/icons?limit={limit}"
        if q:
            path += f"&q={q}"
        return transport._json("GET", path)

    def list_services() -> Any:
        """List SERVICE data sources (kind "service") -- non-placeable plugins that
        expose a whole external service's API (e.g. Home Assistant, a weather API, a
        generic REST endpoint) as data for a code element. They don't appear in
        list_widgets (they can't be placed), but you use one exactly like a widget
        source: its "key" is a valid "source"/"sources[].key" for a code or data
        element. Workflow: list_services() -> get_widget_options(key) to see its
        scope options -> probe_widget_data(key, {}) with EMPTY options first (a
        service returns a self-describing map of the scopes/endpoints it offers) ->
        probe_widget_data(key, {scope...}) to see a specific slice -> use it as a
        source. Returns {services: [{key, name, description, options}]}."""
        return transport._json("GET", "/services")

    def get_widget_options(widget: str, include_choices: bool = False) -> Any:
        """Get the configurable options for one widget, so you can fill an element's
        "options" correctly (e.g. a weather widget's location). Also returns the
        widget's full "desc" (list_widgets carries only its first sentence). Each
        option carries a "format" hint for its type. Big choice lists (HA entity
        pickers) are omitted by default (the option shows "choices_count" + a
        "choices_endpoint"); pass include_choices=True to inline them, or call
        get_widget_choices() to page."""
        suffix = "?include_choices=true" if include_choices else ""
        return transport._json("GET", f"/widgets/{widget}/options{suffix}")

    def get_widget_choices(
        widget: str, option: str, q: str = "", limit: int = 100, offset: int = 0
    ) -> Any:
        """Page through the choice rows for one of a widget's options (kept out of
        get_widget_options so a picker with hundreds of entries doesn't bloat the
        schema). "q" filters by case-insensitive substring on value/label."""
        path = f"/widgets/{widget}/choices?option={option}&limit={limit}&offset={offset}"
        if q:
            path += f"&q={q}"
        return transport._json("GET", path)

    def probe_widget_data(
        widget: str,
        options: dict[str, Any] | None = None,
        max_items: int = 20,
        full: bool = False,
    ) -> Any:
        """Return a widget's data as JSON to pick "field" paths before binding a data
        primitive. Returns {data, data_source, reason, fields}: "data_source" is
        "live" (real fetch), "sample" (demo fallback because nothing was configured),
        or "error" (fetch failed) so you never mistake a placeholder for a real
        result; "fields" lists the bindable dot-paths with sample values (a wrong key
        simply isn't in the list; an empty payload has fields with null values).

        Long lists in "data" are truncated to "max_items" entries, each trimmed
        list carrying a sibling "<name>__truncated" note with the real length, so
        a big payload (a 24h Home Assistant history runs to hundreds of KB) stays
        readable instead of blowing the result limit and being unusable. "fields"
        is never truncated: it is the reason to call this tool. Pass full=True for
        the whole payload, or raise max_items, when you genuinely need every row.
        """
        out = transport._json("POST", f"/widgets/{widget}/data", {"options": options or {}})
        if full or not isinstance(out, dict):
            return out
        data = out.get("data")
        if data is None:
            return out
        trimmed, dropped = _truncate_payload(data, max_items)
        if dropped:
            out = dict(out)
            out["data"] = trimmed
            out["truncated"] = {
                "max_items": max_items,
                "lists_trimmed": dropped,
                "note": (
                    "Long lists were shortened so the result fits. "
                    "'fields' above is complete. Re-run with full=True or a higher "
                    "max_items for the whole payload."
                ),
            }
        return out

    def list_devices() -> Any:
        """List registered display devices with panel dims AND colour capability:
        "color_mode" (e.g. "6-colour (Spectra 6)"), "colors" (the renderable palette
        as hex), "gamut", "orientation", and a "mono" flag. Match a canvas's w/h to
        the target panel. The panel dithers the full-colour render down to these inks,
        so DESIGN IN FULL COLOUR -- the palette guides fine detail (thin text/icons),
        it doesn't cap the whole layout. Honour "mono" for grayscale-only panels.

        In PicPak Chroma 16 Photo mode, "gamut" stays "bwry_4". Choose from 16
        shades in "colors" from the active "picpak_chroma" profile. These hexes
        estimate the printed shades. The photo encoder can still dither them,
        so use high contrast for small text and icons.

        "touch": true appears on panels with a touch digitizer (e.g. the Seeed
        reTerminal E1003). On those, the on_tap / on_swipe / on_slide actions you
        put on a dashboard's elements actually fire on the hardware. If a device
        has no "touch" flag it's display-only (or button-driven), so don't add
        touch actions expecting them to work there.

        Firmware capability flags ride along when the hardware reports them:
        "overlay": {schema, max_targets} means the panel repaints small regions
        locally (instant tap echo, plus data-overlay-key live value slots --
        see the LIVE VALUE SLOTS section of the server instructions for the
        guardrails). "schema": 2 additionally means frame patches: after a tap
        fires a Home Assistant action, and on periodic re-renders that only
        move small chrome (a header clock), the panel partial-paints the
        changed regions on its own instead of full-flashing, so control
        dashboards stay truthful and clock chrome is flash-free without any
        authoring tricks ("schema": 1 panels converge via a full re-push a
        few seconds after a tap burst).
        "proto": {"v": 2} means the panel speaks protocol v2: it hit-tests
        touch locally against stable region ids and gives instant feedback
        (inverts, state tiles, slider thumbs) with the server confirming by
        patch -- pin ids on interactive code-element markup with
        data-touch-id (see the STABLE REGION IDS section of the server
        instructions). "deck_cache": {capacity_bytes} means the device caches
        deck frames on local storage and navigates decks instantly with the
        radio off. "kind" is the hardware model id. All read-only facts; never
        ask the user to enable them, the firmware advertises them.

        "firmware_version" is the firmware the device last said it runs, when known.
        A device that can draw a control panel carries "native": {glass: {w, h},
        design: {w, h}, lit, enabled, firmware?, preview, drawing_primitives,
        colour_formats, grayscale_levels?, bits_per_pixel?, palette?, refresh_modes?}.
        "design" is the glass in the design
        pixels a scene is written in (at "scale": 1; a portrait scene swaps w and h).
        A 1280x800 glass is 768x480 design pixels."""
        return transport._json("GET", "/devices")

    def list_pages() -> Any:
        """List existing canvas (freeform) dashboards."""
        return transport._json("GET", "/pages")

    def create_canvas_page(name: str, w: int = 800, h: int = 480) -> Any:
        """Create a new, empty canvas dashboard and return its id. Size it to your
        target panel (see list_devices), then call bind_devices(page_id, [device_ids])
        RIGHT AWAY so the artboard and Send/schedule target the real hardware from the
        start. Then build the layout (add an empty code element + append_code, or
        set_canvas)."""
        return transport._json("POST", "/pages", {"name": name, "w": w, "h": h})

    def delete_canvas_page(page_id: str, remove_from_lineups: bool = False) -> Any:
        """Delete a canvas dashboard by id (e.g. a throwaway QA page). Returns
        {ok: true} on success, or 404 if it isn't a canvas page. If a lineup uses
        the page it is NOT deleted: you get HTTP 409 {error: "page_in_lineups",
        lineups: [...names]}. Repeat with remove_from_lineups=true to delete it
        and take it out of those lineups (a lineup left with no other dashboard
        is deleted too)."""
        suffix = "?remove_from_lineups=true" if remove_from_lineups else ""
        return transport._json("DELETE", f"/pages/{page_id}{suffix}")

    def get_canvas(page_id: str) -> Any:
        """Get the full canvas document (size, appearance, and every element) for a
        page, plus "rev" / "updated_at" / "updated_by". Keep the "rev" and pass it as
        base_rev on your next write to be warned (HTTP 409) if the page drifted."""
        return transport._json("GET", f"/pages/{page_id}/canvas")

    def _rev_suffix(base_rev: str) -> str:
        return f"?base_rev={base_rev}" if base_rev else ""

    def set_canvas(page_id: str, canvas: dict[str, Any], base_rev: str = "") -> Any:
        """Replace a canvas dashboard's document. Returns a compact {ok,id,rev,elements}
        ack (not the full document), or an error with field-level "details" (HTTP 422) if
        the document is invalid, so you can correct it and retry. Pass base_rev (the rev
        from get_canvas) to be warned with HTTP 409 if the page changed under you. For a
        one-field change prefer update_element / patch_canvas. After setting, call
        render_preview() (or render_report()) to check the result."""
        return transport._json("PUT", f"/pages/{page_id}/canvas{_rev_suffix(base_rev)}", canvas)

    def set_canvas_background(
        page_id: str,
        prompt: str,
        model: str = "",
        style: str = "",
        fit: str = "",
    ) -> Any:
        """Generate an AI background image (fal.ai) from "prompt" and set it as the
        canvas' full-bleed background; the data elements composite crisply ON TOP,
        so the data never passes through the image model. Sized to the canvas'
        aspect. Optional "model" (default flux/schnell), "style" (e.g. watercolor,
        bauhaus, risograph), and "fit" (cover|contain|stretch).
        The fal.ai API key lives on the "AI image" widget (the fal-image widget) --
        that's the primary place it's configured, so if this returns a 400 about a
        missing key, tell the user to paste their fal.ai key into that widget's
        settings (Settings -> Plugins -> Fal Image). It also falls back to
        app.fal.api_key or the FAL_KEY env var. Returns the ack plus the stored
        "bg_image" URL; 502 if generation fails."""
        body: dict[str, Any] = {"prompt": prompt}
        if model:
            body["model"] = model
        if style:
            body["style"] = style
        if fit:
            body["fit"] = fit
        return transport._json("POST", f"/pages/{page_id}/background", body)

    def add_element(page_id: str, element: dict[str, Any], base_rev: str = "") -> Any:
        """Append ONE element to a canvas and save (each call is a separate save, so an
        open editor updates live as you build). "element" is a single element object
        (same shapes as set_canvas's "els"); returns {ok,id,rev,elements,element_id}.
        Prefer this when building incrementally; use set_canvas to replace the whole
        layout at once.

        The element's type goes in "kind", NOT "type": {"kind": "code", "x": 0,
        "y": 0, "w": 480, "h": 800, ...}. Unknown fields are refused with a 422
        naming them rather than silently ignored, so "type" fails outright."""
        return transport._json("POST", f"/pages/{page_id}/elements{_rev_suffix(base_rev)}", element)

    def add_elements_bulk(page_id: str, elements: list[dict[str, Any]], base_rev: str = "") -> Any:
        """Append MANY elements to a canvas in one save (max 500). Built for a large
        primitive board that won't fit in a single set_canvas body: chunk the elements
        across a few calls instead of inlining a 20k+ document. All-or-nothing: if any
        element is invalid (unknown field / schema error) nothing is appended and the
        offending index is named, so a bad chunk never half-lands. Returns the ack plus
        "element_ids" (in order) and "appended" (the count)."""
        return transport._json(
            "POST",
            f"/pages/{page_id}/elements/bulk{_rev_suffix(base_rev)}",
            {"elements": elements},
        )

    def update_element(
        page_id: str, element_id: str, patch: dict[str, Any], base_rev: str = ""
    ) -> Any:
        """Change ONE element in place without re-sending the whole document. "patch"
        is a partial element ({field: value, ...}) merged over the existing one (a
        provided "options"/"parts" replaces wholesale). The cheap edit path for a big
        canvas: change a precision, a colour, a location, one box. Returns the ack."""
        return transport._json(
            "PATCH", f"/pages/{page_id}/elements/{element_id}{_rev_suffix(base_rev)}", patch
        )

    def append_code(page_id: str, element_id: str, field: str, text: str) -> Any:
        """Append "text" to a code element's "field" ("html" | "css" | "js") and save.
        Each call is a separate save, which pushes a live update to an editor open on
        the page, so you can STREAM a code element in (chunk by chunk / line by line)
        and watch it build up, instead of posting the whole blob at once. Typical flow:
        add_element an empty code element (with its sources), then append_code repeatedly
        for html, then css, then js. Returns the ack plus the field's new "length".
        Don't thread base_rev while streaming (the rev changes every append)."""
        return transport._json(
            "POST",
            f"/pages/{page_id}/elements/{element_id}/append",
            {"field": field, "text": text},
        )

    def delete_element(page_id: str, element_id: str, base_rev: str = "") -> Any:
        """Remove ONE element from a canvas by id. Returns the compact ack."""
        return transport._json(
            "DELETE", f"/pages/{page_id}/elements/{element_id}{_rev_suffix(base_rev)}"
        )

    def patch_canvas(page_id: str, patch: dict[str, Any], base_rev: str = "") -> Any:
        """Change document-level fields (any of name, w, h, theme, style, font, bg,
        bg_image, bg_fit) without touching the elements.
        How often a display wakes is set on the display, not here: a
        "sleep_interval_s" in the patch is ignored. Use
        update_element / set_canvas for elements. Returns the ack."""
        return transport._json("PATCH", f"/pages/{page_id}/canvas{_rev_suffix(base_rev)}", patch)

    def arrange(
        box: dict[str, int],
        count: int,
        layout: str = "grid",
        gap: int = 0,
        pad: int = 0,
        cols: int = 0,
    ) -> Any:
        """Compute "count" aligned child boxes inside "box" ({x,y,w,h}) for a
        "grid" / "row" / "column" layout, so you place cells by intent instead of
        hand-computing pixels. "gap" is the space between cells, "pad" the inset from
        the box edge, "cols" forces a grid column count (default ~sqrt). Returns
        {boxes:[{x,y,w,h}, ...]}; spread them across your elements' geometry (bake
        them in as normal elements — they stay individually editable)."""
        return transport._json(
            "POST",
            "/layout",
            {"box": box, "count": count, "layout": layout, "gap": gap, "pad": pad, "cols": cols},
        )

    def measure_text(items: list[dict[str, Any]]) -> Any:
        """Measure how wide/tall text renders in a widget font, so a box fits its
        content (prevents clipping). "items" is a list of {text, font?, size?, weight?,
        max_width?}. Returns {items:[{text,width,height,fits}]} where "fits" is whether
        the text is within max_width. Font names come from
        list_widgets(section="appearance").fonts."""
        return transport._json("POST", "/measure-text", {"items": items})

    def render_report(
        page_id: str, view: str = "", fields: str = "", debug: bool = False, fresh: bool = False
    ) -> Any:
        """Read back what a canvas actually rendered, as JSON (a companion to
        render_preview's image). Per element: the resolved box, the text that
        rendered, overflow/clip flags (overflow_x when content is wider than its box),
        "data_source" (live | sample | error | static), and computed colours; plus the
        board's resolved background / theme. Also "tap_regions" (every touch region that
        rendered: box + resolved on_tap/on_swipe/on_slide action), "tap_dangling" (code
        element @name refs with no matching entry), and "tap_invalid" (regions whose action
        would NOT dispatch: box + gesture + reason). A region in tap_regions was only
        STORED -- it fires only if it is NOT in tap_invalid, so check tap_invalid == [] to
        trust a touch dashboard. Use it to verify a render — catch clipping, confirm live
        data, read the real colours, check touch targets fire — without parsing a PNG.
        (Widget cells render into shadow DOM, so their "text" may be empty; data
        primitives and decorations report their text.)

        "icon_invalid" (always on, same spirit as tap_invalid): icon references that
        resolve to NO glyph and render a blank box -- an icon element's unknown slug or
        weight, a bind icon-table value, or a ph-<name> class in code/html markup that
        isn't a real Phosphor name -- each with the element id and reason. Check it
        whenever you placed icons; fix with a slug from list_icons(q).

        "injected_libs" (always on): the vendored bundles each code element's sandbox
        inlined -- Chart.js, a Phosphor weight, a bundled font. The choice is INFERRED
        from the element's own html/css/js, so each entry carries "inferred" and the
        "matched" token behind it; an element that ended up carrying a stylesheet it
        never asked for is named here instead of deduced from pixels. Set an element's
        "autolibs": false to inject nothing at all.

        On a large board the full report can be big. Pass view="touch" for just the
        touch-wiring sections (tap_regions / tap_invalid / tap_dangling), or
        fields="tap_invalid,tap_dangling" (any of board / elements / tap_regions /
        tap_invalid / tap_dangling / injected_libs) to trim it. id + rev always ride
        along.

        debug=True adds a "diagnostics" section -- reach for it whenever a render
        looks wrong and the cause isn't visible: "console" (error/warn output from
        every frame; a throwing code-element script lands here tagged
        [code-el <id>]), "page_errors" (uncaught exceptions), "network" (failed and
        4xx/5xx requests -- a 404 font names its URL), "settle" (what gated the
        capture: goto / compose-signal / image-wait / font-wait outcome + ms),
        "fonts" (every face: loaded | pending-at-capture | failed | never-requested,
        with src), "css" (CSS the browser silently dropped: invalid authored
        declarations, plus any rule missing from the stylesheet a code element's
        sandbox actually composed), "libraries" (the same record as injected_libs,
        with per-element detail). Diagnose from this instead of pixel-hunting.

        fresh=True re-fetches widget data (bypasses the last-good fallback and
        widget caches), so a stale cached result can't mislead a debugging pass."""
        params = []
        if view:
            params.append(f"view={view}")
        if fields:
            params.append(f"fields={fields}")
        if debug:
            params.append("debug=1")
        if fresh:
            params.append("fresh=1")
        suffix = ("?" + "&".join(params)) if params else ""
        return transport._json("GET", f"/pages/{page_id}/render_report{suffix}")

    def describe_actions() -> Any:
        """The authoritative touch-action vocabulary for canvas elements, so you don't
        have to reverse-engineer it: the element fields (on_tap / on_swipe / on_slide /
        actions), the string grammar (refresh / rotate_next / rotate_prev / step:<n> /
        page:<id> / webhook:<url>), the Home Assistant object form and every input
        variation that normalises to it, the slider {value} placeholder, the provenance
        rule (webhook/HA fire only from config, not raw markup), and how to verify wiring.
        Element-level actions are NOT part of get_widget_options (that's cell data)."""
        return transport._json("GET", "/actions/describe")

    def render_preview(page_id: str, fresh: bool = False) -> Any:
        """Render the canvas to a PNG at its authored size and return the image, so you
        can visually check the layout and iterate. This is your feedback loop: place →
        render_preview → adjust → set_canvas → render_preview again. For a
        machine-readable check (values, overflow, colours), use render_report().
        fresh=True re-fetches widget data (bypasses the last-good fallback and widget
        caches) -- use it while debugging so a stale cached result can't mislead you."""
        suffix = "?fresh=1" if fresh else ""
        status, raw, ctype = transport._request("GET", f"/pages/{page_id}/preview.png{suffix}")
        if status >= 400 or not ctype.startswith("image/"):
            raise RuntimeError(
                f"preview failed (HTTP {status}): {raw.decode('utf-8', 'replace')[:300]}"
            )
        return Image(data=raw, format="png")

    def push_to_device(page_id: str, device_ids: list[str]) -> Any:
        """Render the canvas ONCE and fan it out to the given devices (ids from
        list_devices), each fitted/quantised to its own panel by the server.
        device_ids is required and may list many panels -- pushing is always
        explicit. This is a one-off; use bind_devices to remember the target set
        for scheduling. Returns {sent: [...], errors: [...], delivery: [...]};
        each delivery entry says whether that device shows it now (mode "live")
        or only at its next check-in (a sleeping frame: mode "queued", with
        expected_at and a plain-words text to relay to the user)."""
        return transport._json("POST", f"/pages/{page_id}/push", {"device_ids": device_ids})

    def bind_devices(page_id: str, device_ids: list[str]) -> Any:
        """Persistently bind a canvas to a set of devices (replaces the set; []
        unbinds). Call this EARLY -- right after create_canvas_page -- not just before
        a push: it SAVES the target set on the page so the artboard, a later schedule /
        rotation, and the visual editor's Send all hit the same panels. Unlike
        push_to_device (a one-off fan-out), it doesn't render. Ids not matching a
        registered device (list_devices) are dropped and returned under "unknown".
        Returns {bound, unknown}."""
        return transport._json("POST", f"/pages/{page_id}/devices", {"device_ids": device_ids})

    # -- rotations / schedules / decks -------------------------------------

    def list_rotations() -> Any:
        """List rotations: ordered page cycles that advance on a wall-clock
        anchor (and via prev/next buttons). Each has steps [{page_id,
        dwell_minutes}] and device_ids."""
        return transport._json("GET", "/rotations")

    def create_rotation(rotation: dict[str, Any]) -> Any:
        """Create or replace a rotation. 'rotation' is a full object:
        {id, name, device_ids, steps:[{page_id, dwell_minutes}], anchor?
        ("HH:MM"), days_of_week?}. Bind the step pages to the devices first
        (bind_devices). Returns {ok, id}, or 422 with "details" on a bad shape."""
        return transport._json("POST", "/rotations", rotation)

    def delete_rotation(rotation_id: str) -> Any:
        """Delete a rotation by id."""
        return transport._json("DELETE", f"/rotations/{rotation_id}")

    def list_schedules() -> Any:
        """List schedules: time-driven pushes of a page to its devices (interval
        or daily, with day-of-week + time-window filters)."""
        return transport._json("GET", "/schedules")

    def create_schedule(schedule: dict[str, Any]) -> Any:
        """Create or replace a schedule. 'schedule' is a full object:
        {id, name, page_id, type ("interval"|"daily"), interval_minutes? or
        fires_at?, days_of_week?, priority?}. Returns {ok, id}, or 422 with
        "details" on a bad shape.

        'name' is REQUIRED alongside 'id' and must be non-empty; omitting it
        422s. A daily schedule's 'fires_at' is a FULL datetime, not "HH:MM":
        only the time-of-day is used, so the date is a placeholder and
        "2000-01-01T06:00:00" is the conventional way to write 6am."""
        return transport._json("POST", "/schedules", schedule)

    def delete_schedule(schedule_id: str) -> Any:
        """Delete a schedule by id."""
        return transport._json("DELETE", f"/schedules/{schedule_id}")

    def list_decks() -> Any:
        """List decks: groups of pages kept pre-rendered per device so a button
        press or touch that moves between them is instant. Each page links to
        others by a button name or a touch zone."""
        return transport._json("GET", "/decks")

    def suggest_decks() -> Any:
        """Suggest decks derived from the page:<id> tap/swipe links you set on
        page elements (on_tap / on_swipe): connected clusters of linked pages,
        each a ready-to-create Deck with its graph + touch zones filled in. Use
        this after wiring inter-page navigation to offer the user a deck."""
        return transport._json("GET", "/decks/suggest")

    def native_scene_guide() -> Any:
        """The scene format of a NATIVE SCREEN (experimental): a touch screen that
        draws its own page on the device from one JSON document instead of showing a
        rendered dashboard. Read this before get_native_scene / set_native_scene: it
        lists the layout nodes, the parts a card is composed from, the whole cards,
        and how values, Home Assistant sources and actions are named."""
        return transport._json("GET", "/native/guide")

    def get_native_scene(device_id: str, panel: str = "", save_path: str = "") -> Any:
        """Read a device's native scene. Returns {scene, capabilities, enabled, firmware, panel,
        panels, shown}: "enabled" says whether the screen is set to draw it,
        "firmware" what the screen's firmware last said of itself (native: false
        means it cannot draw one). A screen can have several control panels, each a
        scene with a name: "panels" lists them ({id, name}), "shown" is the id of
        the one the screen draws, and "panel" the one this scene is. Pass "panel"
        (an id) to read another; without it you get the one shown. 404 when native
        screens are turned off on this server.

        A large scene (a free-drawn panel runs to 150 KB) is past what a tool result
        holds. "save_path" (a local file) writes the scene there as JSON and returns
        the rest with "scene_path" and the scene's size in its place; edit the file
        and hand it back with set_native_scene(scene_path=...)."""
        path = f"/native/{urllib.parse.quote(device_id, safe='')}/scene"
        if panel:
            path += "?panel=" + urllib.parse.quote(panel, safe="")
        got = transport._json("GET", path)
        if save_path and isinstance(got, dict) and isinstance(got.get("scene"), dict):
            target = Path(save_path).expanduser()
            text = json.dumps(got.pop("scene"), ensure_ascii=False, indent=2)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text + "\n", encoding="utf-8")
            except OSError as exc:
                raise RuntimeError(
                    f"cannot write save_path {str(target)!r}: {exc.strerror or exc}"
                ) from exc
            got["scene_path"] = str(target)
            got["scene_bytes"] = len(text.encode("utf-8"))
        return got

    def set_native_scene(
        device_id: str,
        scene: dict[str, Any] | None = None,
        enabled: bool | None = None,
        panel: str = "",
        new_panel: str = "",
        scene_path: str = "",
    ) -> Any:
        """Save a device's native scene (the whole document; see native_scene_guide)
        and send it to the screen at once if it is connected. Start from
        get_native_scene and keep the keys you did not mean to change. A custom
        layout is composed here from parts (text, icon, key, bar, space in rows,
        cols and cards): it needs no firmware or server release.

        The screen only draws a native scene while the device is set to; until
        then it keeps showing its dashboards. Pass enabled=True to set it (the
        result's "enabled" says how it stands); the device changes over at its
        next check-in. enabled=False sends it back to dashboards.

        A screen can have several control panels. Without "panel" the scene is
        saved as the one the screen draws. "panel" (an id from get_native_scene)
        saves over that one; "new_panel" (a name) makes another and saves the
        scene as it. Only the panel the screen draws is sent to the screen:
        enabled=True also makes the saved panel that one. The result names the
        panel saved ("panel") and the one shown ("shown").

        The result's "warnings" lists what will not draw or work as written, each
        with its page and node path: an unknown icon, type or key, a bind or an
        action that names nothing, an "opens" that names no page. The scene is saved
        all the same; fix them and save again.

        "scene_path" (a local JSON file, read by this bridge) stands in for "scene".
        Use it for a large scene: the server takes any size, but a scene passed
        inline is written out in full by you on every call. To change one page or
        one node, patch_native_scene is cheaper still."""
        scene = _scene_from(scene, scene_path)
        if scene is None:
            raise RuntimeError('give "scene" (the document) or "scene_path" (a JSON file)')
        body: dict[str, Any] = {"scene": scene}
        if enabled is not None:
            body["enabled"] = enabled
        if new_panel:
            body["new_panel"] = new_panel
        elif panel:
            body["panel"] = panel
        return transport._json(
            "PUT", f"/native/{urllib.parse.quote(device_id, safe='')}/scene", body
        )

    def say(text: str, asked: str = "") -> Any:
        """Keep a line in the log on Tesserae's Agent page. The server never sees your conversation with
        the person, only your tool calls, so this is how your side of a build is on record for them:
        what they asked for and what you are doing about it. Call it at the start of a piece of work
        with "asked" (their request, in a sentence, in your words) and "text" (what you are about to
        do), again when you change course or decide something they would want to know (why this
        layout, what you could not do), and at the end with what you made. A sentence or two each
        time, plain words, nothing private that they did not put on a dashboard themselves. It
        changes nothing and costs one small call."""
        body: dict[str, Any] = {"text": text}
        if asked:
            body["asked"] = asked
        return transport._json("POST", "/say", body)

    def patch_native_scene(
        device_id: str,
        page: int | str | None = None,
        node_id: str = "",
        replace: dict[str, Any] | None = None,
        merge: dict[str, Any] | None = None,
        panel: str = "",
        enabled: bool | None = None,
    ) -> Any:
        """Change one page or one node of a device's saved native scene, and save it
        as set_native_scene would (sent to the screen, the same "warnings"). Nothing
        else in the document is touched, so a large scene need not be sent whole.

        Name what to change with "page" (its index, its "id" or its "title"), with
        "node_id" (the "id" a node carries, looked for on every page and in the
        alerts), or both (the node on that page). Then give exactly one of
        "replace" (the whole new page or node) or "merge" (keys to set on it; a key
        set to null is taken out; an object given replaces the one there whole).
        An id on no node, or on more than one, is an error naming where it looked
        or where it is; nothing is saved then. "panel" picks a control panel as in
        get_native_scene. The result also names what was changed ("patched")."""
        body: dict[str, Any] = {}
        if page is not None:
            body["page"] = page
        if node_id:
            body["node_id"] = node_id
        if replace is not None:
            body["replace"] = replace
        if merge is not None:
            body["merge"] = merge
        if panel:
            body["panel"] = panel
        if enabled is not None:
            body["enabled"] = enabled
        return transport._json(
            "PATCH", f"/native/{urllib.parse.quote(device_id, safe='')}/scene", body
        )

    def render_native_preview(
        device_id: str,
        scene: dict[str, Any] | None = None,
        page: int = 0,
        glass: str = "",
        panel: str = "",
        frames: int = 1,
        span_ms: int = 0,
        animated: bool = False,
        mark: bool = True,
        scene_path: str = "",
    ) -> Any:
        """A picture of a native scene exactly as the device would draw it: the same renderer,
        the values its sources say right now, its pictures. This is the feedback loop for a
        native page: set or draft a scene, render_native_preview, LOOK at it, fix what is off
        (clipped text, overlaps, weak contrast, a blank where an icon name was wrong), and
        render again. Do this after every meaningful change; do not hand a page over unseen.

        Pass "scene" to see a draft before saving it (nothing is saved or sent to the screen);
        leave it out for the saved scene ("panel", an id, picks which of the screen's control
        panels; without it the one the screen draws). "page" is the page's index. "glass" overrides the
        device's own. Choose "lcd" (lit, colour), "ink16" (E1003, 16 greys), "ink4" (four
        greys), "ink2" (black and white) or "ink6" (six colours).

        MOTION: one picture shows one moment, and blink, drift, motion, spin and roll
        cannot be judged from it. "frames" (2 to 12) draws the page at that many moments
        spread evenly over "span_ms" (1 to 10000, default 2000), on the renderer's own
        clock, and returns one contact sheet: the frames in a grid, each labelled with its
        time, the parts that moved outlined in magenta ("mark": false leaves the outlines
        off), and a line saying where they are. Use it whenever a page moves: a pulse is
        a small swell, easy to miss by eye, and "nothing moved" says a motion is not
        running. "animated": true returns an animated GIF of the frames instead (for a
        person; an agent sees only its first frame). Paper never moves, so check motion
        on a lit glass ("glass": "lcd").

        Text beside the picture lists the scene's warnings (as set_native_scene gives
        them), when there are any. "scene_path" (a local JSON file, read by this bridge)
        stands in for "scene"."""
        scene = _scene_from(scene, scene_path)
        body: dict[str, Any] = {"page": page}
        if scene is not None:
            body["scene"] = scene
        if glass:
            body["glass"] = glass
        if panel:
            body["panel"] = panel
        if frames != 1:
            body["frames"] = frames
        if span_ms:
            body["span_ms"] = span_ms
        if animated:
            body["animated"] = True
        if not mark:
            body["mark"] = False
        status, raw, headers = transport._open(
            "POST", f"/native/{urllib.parse.quote(device_id, safe='')}/preview.png", body
        )
        ctype = headers.get("Content-Type", "") or ""
        if status >= 400 or not ctype.startswith("image/"):
            raise RuntimeError(
                f"preview failed (HTTP {status}): {raw.decode('utf-8', 'replace')[:300]}"
            )
        picture = Image(data=raw, format="gif" if ctype.startswith("image/gif") else "png")
        notes = _native_notes(headers)
        return [picture, notes] if notes else picture

    def create_deck(deck: dict[str, Any]) -> Any:
        """Create or replace a deck. 'deck' is a full object: {id, name,
        device_ids, pages:[{page_id, refresh_interval_minutes? (per-page
        override of the deck default; 0 = warm only on first visit), links:
        [{target_page_id, and exactly one of button:"left"/"right"/... OR
        zone:{x,y,w,h in 0..1}}]}], entry_page_id?, refresh_interval_minutes?}.
        Link targets must be pages in the deck. Prefer suggest_decks() to build
        one from existing page links. Omitting links entirely is also fine: the
        server derives the graph from the pages' page:<id> tap/swipe links, and
        pages still link-less after that get default prev/next (left/right)
        navigation on-device, so a plain {id, name, device_ids, pages:[{page_id}]}
        deck navigates out of the box. Returns {ok, id, links_derived}, or 422
        on a bad shape."""
        return transport._json("POST", "/decks", deck)

    def delete_deck(deck_id: str) -> Any:
        """Delete a deck by id."""
        return transport._json("DELETE", f"/decks/{deck_id}")

    return (
        list_widgets,
        add_font,
        list_fonts,
        delete_font,
        list_icons,
        list_services,
        get_widget_options,
        get_widget_choices,
        probe_widget_data,
        list_devices,
        list_pages,
        create_canvas_page,
        delete_canvas_page,
        get_canvas,
        set_canvas,
        set_canvas_background,
        add_element,
        add_elements_bulk,
        update_element,
        append_code,
        delete_element,
        patch_canvas,
        arrange,
        measure_text,
        describe_actions,
        render_report,
        render_preview,
        push_to_device,
        bind_devices,
        list_rotations,
        create_rotation,
        delete_rotation,
        list_schedules,
        create_schedule,
        delete_schedule,
        list_decks,
        suggest_decks,
        create_deck,
        delete_deck,
        native_scene_guide,
        get_native_scene,
        set_native_scene,
        patch_native_scene,
        render_native_preview,
        say,
    )


def build_server() -> Any:
    """Construct the FastMCP server with all tools registered.

    Tools are registered via ``add_tool`` (not the ``@tool`` decorator) so the
    optional, untyped ``mcp`` SDK doesn't strip the type info off our functions.
    """
    from mcp.server.fastmcp import FastMCP, Image

    # Prefer the running server's docs (so a Tesserae-side copy change needs no
    # bridge republish); fall back to the embedded copy per key when it's
    # unreachable, agent access is switched off, or the server predates the endpoint.
    docs = _fetch_docs()
    instructions = docs.get("instructions") or _INSTRUCTIONS
    doc_shape = docs.get("doc_shape") or _DOC_SHAPE
    tool_docs = docs.get("tool_docs") or {}

    mcp = FastMCP("tesserae", instructions=instructions + _upgrade_note(docs.get("bridge")))
    for fn in tool_functions(sys.modules[__name__], Image):
        # The server's copy wins when it has one, so a description fix reaches an
        # installed bridge the same way an instructions fix already does; this
        # function's own docstring is the offline fallback. The two document-writing
        # tools carry the canvas doc-shape either way, so the shape stays attached
        # to the call that needs it without the served text having to repeat it.
        description = tool_docs.get(fn.__name__) or (fn.__doc__ or "").strip()
        if fn.__name__ in _DOC_SHAPE_TOOLS:
            description = f"{description}\n\n{doc_shape}"
        mcp.add_tool(_off_loop(fn), description=description)
    return mcp


def main() -> None:
    try:
        server = build_server()
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.split(".")[0] == "mcp":
            raise SystemExit(
                "The MCP SDK isn't installed. Reinstall the bridge with its dependency:\n\n"
                "    pipx install tesserae-mcp\n"
            ) from exc
        raise
    server.run()
