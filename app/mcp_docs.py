"""Canonical agent-facing MCP docs, served to the tesserae-mcp bridge.

The bridge (``tesserae-mcp`` on PyPI) is a thin HTTP proxy; the only thing that
churns in it is this agent-facing copy — the FastMCP handshake ``instructions``
and the canvas ``DOC_SHAPE`` embedded in the set_canvas / add_element tool
descriptions. Keeping the canonical text HERE and serving it at
``GET /api/mcp/instructions`` means a capability / copy change goes live on the
next agent connection, no bridge republish. The bridge ships an embedded copy of
this same text as a fallback for when it can't reach (or is newer than) Tesserae.

``DOCS_SCHEMA`` bumps if the response *shape* changes so an older bridge can tell
whether it understands the payload; the text itself can change freely without a
bump.
"""

from __future__ import annotations

DOCS_SCHEMA = 1

# The canvas-document shape, embedded in the set_canvas / add_element tool
# descriptions so the agent knows exactly what to write.
DOC_SHAPE = """A canvas document is JSON:
{
  "w": int, "h": int,                 # artboard size in px (match the target panel)
  "theme": str, "style": str,         # ids from list_widgets(section="appearance")
  "font": str, "bg": str,             # optional font id (bundled, or a webfont cached with add_font) and background colour override
  "els": [ <element>, ... ],          # painted in list order: first = back, last = front
  "inputs": [ <config input>, ... ]   # optional; the settings this dashboard asks for
}
An <element> is {"kind": ..., "x","y","w","h", ...}. The type goes in "kind",
NOT "type": {"kind":"code","x":0,"y":0,"w":480,"h":800,"html":"","css":"","js":""}.
Unknown fields are refused with a 422 naming them rather than silently ignored,
so "type" fails outright instead of drawing nothing. Kinds: widget, code, data,
text, icon, shape, line, html, svg, hotspot, and the touch primitives
(button, switch, slider, stepper).
"inputs" is the dashboard's own config surface, shown at /pages/canvas/c/<id>/configure
and offered as the install questions when it's shared to the catalog. Declare one for
every value the operator will plausibly want to change later -- an API endpoint, a
postcode, an entity id, a city -- so they can edit it on a settings page instead of
hunting through element options. Skip it for values that are structural to the design.
  {"name":"trash_api", "label":"Bin collection API URL", "type":"string",
   "help":"", "default":"", "required":false, "secret":false, "mask":null,
   "targets":[{"el":"<element id>","slot":"source_options","index":0,"key":"url"}]}
"name" is lowercase a-z0-9_ (max 32) and unique; "type" is string|textarea|number|
boolean|select|location_search ("select" needs "choices":[{"value","label"}]).
"secret" true keeps the value out of the render context and redacts it on share;
"mask" decides whether the settings field is a password box and defaults to "secret",
so set it false on a secret the operator still has to read back, a URL being the usual
case. A "target" says where the answer lands; list several to have one answer fill
several elements. "slot" is one of:
  options        -- the element's own options; "key" names the option
  source_options -- options of sources[index] on a code element; "key" names the option
  source_url     -- the url of sources[index]
  source_header  -- headers of sources[index]; "key" names one header, or omit "key"
                    to let the answer be the whole header map as JSON
  bind_options   -- options of bind[index]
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
           1500+ Phosphor names; don't guess, search them with GET /api/mcp/icons?q=<term>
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
               A Sankey chart type (chartjs-chart-sankey) is registered too, for flow diagrams
               (type:'sankey'). The full toolkit is enumerated in list_widgets().libraries.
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
               class appears in your code. Search the 1500+ valid names with GET /api/mcp/icons?q=<term>
               rather than guessing slugs. Two traps: regular weight needs BOTH classes
               (class="ph ph-heart" -- ph-heart alone renders nothing), and a wrong slug renders a
               BLANK BOX with no error; render_report().icon_invalid names bad icon refs, check it
               whenever you placed icons.
             - Fonts: any bundled font (list_widgets(section="appearance").fonts) works in the
               sandbox by family name, e.g. `font-family: "Fira Code"` or `"Press Start 2P"`. Only
               fonts your code actually names are inlined, so there's a broad programming + pixel set
               available at no cost until used. Any OTHER webfont: cache it once with
               add_font("Shippori Mincho", weights=[400,700]) (Google Fonts by name, or url= for a
               direct .woff2) and then name it the same way; it is inlined from the server's cache,
               never fetched at render time. A <link> or @import to fonts.googleapis.com is blocked
               by the sandbox and silently falls back. Always write a fallback stack after the
               family (`'Shippori Mincho', serif`): that is what renders if the cache entry is gone.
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
    Settings -> Widgets -> Home Assistant Core), a POST to /api/services/<domain>/<service>. This is
    NOT the read-only ha_service data source; you do NOT need a "callable" service source.
  On-device requirement: the target panel must be touch-capable (list_devices() shows "touch": true,
    e.g. the reTerminal E1003) AND running firmware that reports touch. On a display-only panel these
    fields render but never fire.

TOUCH PRIMITIVES (button / switch / slider / stepper -- the DEFAULT for interactive controls):
  Typed controls a touch panel's firmware draws + owns: it hit-tests locally and reports the action,
  and the render reserves a blank rect for it. On every other target -- a display-only panel, a
  preview, an unbound page -- the server paints the control instead, so it is always visible
  somewhere. Reach for these whenever the user asks for a button/switch/slider/stepper:
    {"kind":"button",  <box>, "label":"Movie", "icon":"<phosphor>"?, "on_tap":<action spec>,
      "value_key":"ha:<entity>"?} -- fires on_tap; with value_key it also reflects that entity's
      state, drawn filled (inverted) while on. Use it for a "light is on" tile whose tap toggles.
    {"kind":"switch",  <box>, "label":"Desk", "value_key":"ha:<entity>", "state":"on"|"off"?} -- taps
      toggle the bound entity and reflect its live state (no on_tap; the toggle is derived).
    {"kind":"slider",  <box>, "axis":"x"|"y", "value_key":"ha:<entity>[:<attr>]",
      "value_min":0, "value_max":100, "value_step":5} -- drag sets the bound value. A bare
      "ha:light.<x>" reads the light's brightness scaled to value_min..value_max (value_min while
      off); fan / cover / media_player read percentage / position / volume the same way. For any
      other entity give the attribute, unscaled: "ha:climate.den:attributes.temperature". The drag's
      action is on_slide, e.g. {"axis":"x","action":{"action":"ha","domain":"light",
      "service":"turn_on","data":{"entity_id":"light.<x>","brightness_pct":"{value}"}}}.
    {"kind":"stepper", <box>, "value_key":"ha:<entity>", "value_min":0, "value_max":30, "value_step":1}.
  On-device: a touch panel running the touch-v3 firmware draws the control itself (and only there is
  the rect blank in the frame); anywhere else the composition carries a painted control that simply
  never fires. render_report().touch_primitives lists each one with the bound devices that draw it
  on-device. The action spec forms (HA object, etc.) match TAP ACTIONS above.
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
  interactive code-element markup. On protocol v2, data-touch-feedback="none" on a tap or
  swipe target skips its temporary colour inversion. The action still runs. Slider feedback
  is unchanged. Omit the attribute for the usual feedback.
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
    2. Configure it with get_widget_options(key) -> set "options". An option with "show_if"
       only matters while the named options match (e.g. {"layout":"cluster"}); skip it otherwise.
       An option with "advanced": true is fine-tuning (refresh, title, text size, sort order...):
       its default is normally right, so leave it out unless the request is about it.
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
  patch_canvas also takes "inputs" (the dashboard's config surface, see the doc shape), so once
  the elements are placed you declare what the finished dashboard asks its operator in one more
  call without resending the layout.

BEFORE YOU CALL IT DONE, DECLARE THE SETTINGS:
  A dashboard usually has a few values whose owner will want to change them later -- an API
  endpoint, a postcode, an entity id, a city. Left as raw element options, changing one means
  opening the composer and finding the right drawer. Declare those as "inputs" (see the doc shape)
  and Tesserae serves the dashboard its own settings page, linked from the Dashboards list, and
  asks the same questions if it is ever shared to the catalog. Declare the values an operator
  would plausibly retune; leave the ones that are structural to the design alone.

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


# Sent to the connecting agent at handshake (FastMCP ``instructions``) so it drives
# the compose loop the way the canvas surface expects, the operator prompt lives with
# the tools instead of being pasted in by hand.
INSTRUCTIONS = """\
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
- DO NOT read the operator's other dashboards on the way in. A request for a new dashboard is a
  request for that dashboard: list_pages / get_canvas on somebody else's page tells you nothing
  about the one being asked for, and spending the first part of a build reading old work reads as
  hesitation. The panel came from list_devices and the design comes from the request. Go and
  build it. Read another page only when the request actually points at one ("like my weather
  one", "add this to the kitchen page", "replace what's on the study panel"), or when you need to
  avoid colliding with a name.
- Then add an EMPTY code element and build it up with append_code (streams the html/css/js in a
  chunk at a time; an open editor re-renders after each chunk). Do NOT compose the whole design
  silently and post one giant set_canvas at the end -- that reads as a long pause then a blob.
  Build incrementally and render_preview early and often so the work stays visible and responsive.


THE OPERATOR CAN INTERRUPT. Any tool result may carry an "operator_note": a message typed by
the person watching the build in the editor. Treat it exactly as if they had said it to you
directly, and act on it before continuing the step you were on. It is delivered once, on the
first result after they send it, so do not expect to see it again.

KEEP THE LOG. If you have a "say" tool, use it: Tesserae keeps a log of each build on its
Agent page, and your tool calls alone do not tell the person reading it what was asked or
why you did what you did. say(asked=..., text=...) when you start, say(text=...) when you
change course or decide something worth knowing, and once more at the end. A bridge without
the tool is an older one; carry on without it.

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

MAKE IT LOOK DESIGNED. A code element starts from almost nothing: a three-line reset, and no
theme tokens at all. Its sandbox is an isolated frame, so the page's theme / style and every
var(--accent-N) stop at its edge (those are for the native text / icon / shape / data elements,
which live in the document and do inherit them). Inside a code element the type, the palette and
the rhythm are all yours to set, and a dashboard that sets none of them is exactly the one that
comes out looking unfinished. Set all four:

- NAME A FONT, ALWAYS. Ship nothing on the default stack: it resolves to whatever generic face
  the render box happens to have, which is the single biggest reason a dashboard looks cheap.
  Any bundled family works by writing its exact display name in the CSS, because autolibs spots
  the name and inlines the woff2 as a data: URL. Keep a fallback after it:
  font-family: "Space Grotesk", sans-serif. A <link> or @import to a font CDN never works here.
  Choose for the job rather than by habit:
    headline / editorial   Bodoni Moda, DM Serif Display, Archivo Black, Anton, Bebas Neue
    clean UI, dense data   Inter, IBM Plex Sans, Manrope, Outfit, Jost, Archivo Narrow
    warmth / character     Space Grotesk, Lora, Crimson Pro, Atkinson Hyperlegible
    numerals, code, time   JetBrains Mono, IBM Plex Mono, Martian Mono, Spline Sans Mono
    deliberately retro     VT323, Silkscreen, Press Start 2P, Handjet, Micro 5, Jersey 10
  Two families is a design, four is a mess: pair one display face with one text face and let
  weight and size do the rest. list_widgets(section="appearance").fonts is the full list;
  add_font caches any Google family that is not bundled.
- DEFAULT TO DUOTONE OR FILL ICONS. ph-duotone and ph-fill keep their shape through the dither;
  the regular and thin weights break into speckle at the sizes a panel is read from. ph-bold is
  the one to reach for when the design wants line icons. Only the weights you actually reference
  are inlined, so using one costs nothing for the other five.
- DECLARE A TYPE SCALE BEFORE YOU WRITE MARKUP. No tokens reach the sandbox, so put your own
  :root block at the top of the CSS and work from it: a base size taken from the panel (a 480px
  panel wants roughly a 17px base, a 1872px one roughly 40px), sizes in em off that base, and
  three or four steps only. One headline per page at the top of the scale, labels small and
  uppercase with letter-spacing, nothing below the base size. Sizes scattered through the markup
  in raw px is what makes a page look assembled rather than designed.
- BUILD THE PALETTE FROM THE PANEL, AND USE MORE OF IT THAN THE INKS. list_devices reports
  "colors" (the inks, printed flat) AND "blends" (what the panel makes by dithering two inks
  together, each with a real hex). A Spectra 6 panel has six of the first and eighteen of the
  second, so designing out of the six primaries throws away three quarters of the panel and is
  the most common reason a dashboard looks poster-flat. Reach for the blends first on every
  large area -- backgrounds, card fills, headers, chart bands -- and keep the pure inks for type,
  hairlines and icons, which are the only places a dither shows as speckle. Anything between two
  of the listed colours also renders; the named ones are simply the mixes that land predictably.
  For PicPak Chroma 16 Photo mode, use the 16 profile shades in "colors" for fills even
  though "gamut" remains "bwry_4" and "blends" is empty. Keep text high contrast.
  Give a page one accent doing one job, and check any colour you are unsure of with
  render_preview. On a "mono" panel drop colour entirely and carry hierarchy with weight, size
  and space.

E-INK IS READ ACROSS A ROOM, not at desk distance. Fewer and bigger things beats more and
smaller every time. Strong weights over light ones, solid blocks over outlines, generous space
over dense packing, and real contrast rather than mid greys. No gradients, no photographic
backgrounds and no animation. Whitespace is free and is most of what separates a designed panel
from a crowded one, so when in doubt cut an element rather than shrink the type.

IF THE DATA HAS SHAPE, DRAW IT. The sandbox ships a real graphics toolkit and the common
failure is not reaching for it: a page that had a week of readings to show prints today's number
in big type, or hand-rolls a row of divs with inline widths, which is a bar chart with no scale,
no axis and no labels. Read what you probed and pick the form from the data:
    a series over time            line or area chart (Chart.js)
    categories compared           bar chart, horizontal when the labels are words
    parts of a whole              stacked bar, or a doughnut when there are three or four parts
    a value inside a range        RadialGauge / LinearGauge (canvas-gauges), or an SVG.js arc
    progress toward a target      a single thick bar or ring, labelled with the number
    one number with no history    big type is correct. Do not chart a scalar.
Only the libraries your code names are inlined, so an unused one costs nothing and there is no
reason to avoid them. After the render, render_report().injected_libs must name the library you
meant to use; if it does not, your code never referenced the global and the chart is empty.

CHART FOR E-INK, NOT FOR A SCREEN. Chart.js defaults are tuned for a backlit display and look
muddy on a panel, which is the other reason agents quietly stop using it. Override them every
time:
- Thicken everything. borderWidth 3 or 4 on lines, and no hairlines anywhere: a 1px stroke
  dithers into a dotted line. Solid fills, never translucent ones.
- Turn the grid off, or keep one axis line at full ink. A field of light grey gridlines is the
  fastest way to turn a chart into noise.
- Bake the values in. There is no hover on a panel, so reference ChartDataLabels by name (that
  is what inlines it) and switch datalabels on, or label the points directly. The legend is
  already off by default: name the series next to it instead.
- Size the text off your type scale. Chart.js defaults to roughly 12px, which is unreadable at
  panel reading distance; set options.font.size from the same base the rest of the page uses.
- Colour from the panel. Take fills from the blends list_devices reports and axis lines, ticks
  and labels from the pure inks, so the chart keeps its edges where the fills can afford the
  dither.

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
- Everything timed is stored as a Deck now (#167): create_deck accepts timer advance
  ("advance": "timer" with advance_interval_minutes / advance_anchor for a page cycle, or
  advance_trigger "interval" / "daily" with advance_fires_at for schedule-style fires, plus
  advance_fallback_page_id). Prefer create_deck for new timed content.
- rotations (list_rotations / create_rotation / delete_rotation): DEPRECATED views over plain
  timer decks (a rotation IS a deck with advance "timer" on the cycle trigger); they keep
  working and edit the same records list_decks shows. Steps are [{page_id, dwell_minutes}].
- schedules (list_schedules / create_schedule / delete_schedule): DEPRECATED views over
  interval / daily trigger decks; they keep working and edit the same records list_decks
  shows. Push a page to its devices on an interval or at a daily time.
- decks (list_decks / create_deck / delete_deck, and suggest_decks): group pages a user navigates
  between (button / touch) and keep them PRE-RENDERED per device so a press or tap is instant. A
  deck is exactly the graph of page:<id> tap/swipe links between pages, so once you have wired
  those links (on_tap:"page:<id>" / on_swipe), call suggest_decks() to get a ready-made deck (graph
  + touch zones filled in) and create_deck() it instead of hand-building the graph. Offer this when
  several pages link to each other. Devices whose list_devices entry carries "deck_cache" go one
  better: they store the deck's frames on local storage (SD) and navigate with the radio off, so
  decks are the single snappiest navigation you can give those panels.
"""


# Per-tool descriptions, keyed by the bridge's tool name. Served alongside
# INSTRUCTIONS / DOC_SHAPE so a corrected contract (create_schedule's fires_at
# taking a full datetime, say) reaches an INSTALLED bridge instead of waiting for
# a PyPI release. The bridge keeps its own docstrings as the offline fallback and
# lets them lag, exactly as it does for the text above.
#
# What still needs a bridge release: a NEW tool (the tool list is code, not text)
# and any change to how the bridge handles a result client-side.
#
# set_canvas / add_element are deliberately stated WITHOUT the canvas doc-shape;
# the bridge appends DOC_SHAPE to those two itself, so it is written once.

TOOL_DOCS: dict[str, str] = {
    "add_font": """\
Cache a webfont on the server so pages and code elements can use it by name
with no network at render time. family + weights (default [400, 700]) +
styles (default ["normal"]) fetches it from Google Fonts once; family + url
stores one face from a direct .woff2 / .ttf / .otf URL (repeat per weight).
Only the latin subset is kept unless "subsets" says otherwise, which keeps a
CJK family like Shippori Mincho small. Returns {id, name, weights, styles,
bytes, usage}. Afterwards `font-family: 'Shippori Mincho', serif` in a code
element's CSS renders the cached face (autolibs inlines it like a bundled
font), and "font": "<id>" on the page sets it canvas-wide. Keep the fallback
stack: a deleted cache entry degrades to it rather than failing. A <link>
or @import to a font CDN never works in the sandbox; this is the way.""",
    "list_fonts": """\
The cached webfonts (id, name, weights, styles, subsets, bytes). Bundled
families are in list_widgets(section="appearance").fonts, where cached ones
also appear with "source": "cached".""",
    "delete_font": """\
Remove a cached webfont by id or family name. Pages that named it fall back
to the default font; code elements to their CSS fallback stack.""",
    "list_widgets": """\
List every widget that can be placed on a canvas (with its fragments), the
vendored code-element libraries (Chart.js, canvas-gauges, dayjs, qrcode,
marked, chroma, SVG.js, Phosphor), and descriptors for the icon set and the
appearance options. Search icon names with list_icons().

The whole catalog runs to ~95k characters, past the tool-result cap, so by
default each widget is summarised to {key, name, desc, fragments} and the
library block is returned in full. "desc" is the first sentence of the
widget's description only. That is enough to answer "which widget do I want";
follow with get_widget_options(key) for one widget's full description and
option schema, which is the call that actually matters before placing it.

When you already know roughly what you want, ask for less. "q" keeps only the
widgets whose key, name or full description contains every word
(case-insensitive, punctuation ignored): list_widgets(q="weather") is a few
widgets instead of forty. "fields" names the per-widget fields to return, e.g.
["name", "desc"]; "key" is always included so the entry can still be passed to
get_widget_options. Valid fields are key, name, icon, desc, fragments,
updates_on_change, updates_on_schedule and strings; an unknown one is an error
listing them. A filtered result carries a "filter" block with how many of the
catalog's widgets matched, so an empty list means nothing matched, not that
there are no widgets.

The theme / style / font lists are not in the default response: "appearance"
carries only a count of each. Call list_widgets(section="appearance") to get
the full lists when you are setting a page's theme or style, or when you want
the whole font catalogue before choosing a face. Placing a widget never needs
them. A code element does not need this call either if you already know the
family you want: naming it in the CSS is enough to have it inlined.

"section" narrows to one top-level block ("widgets", "appearance",
"libraries", "icons"). "full" returns the unsummarised catalog for the rare
case that needs it, and will likely overflow the cap.""",
    "list_icons": """\
Search the vendored Phosphor icon set (all six weights) by case-insensitive
substring, so you pick a real slug instead of guessing. The query is
normalised to slug form first (a "ph-" prefix is stripped, underscores become
dashes), so q="ph-heart" and q="calendar_heart" both match. Use a returned
slug as an icon element's "icon" value, or in code-element markup as ph-<slug>
(weight via ph / ph-bold / ph-thin / ph-light / ph-fill / ph-duotone; regular
weight needs BOTH classes, class="ph ph-heart" -- ph-heart alone renders
nothing). An icon name that isn't in this set renders a BLANK BOX with no
error; render_report().icon_invalid names such references after the fact.
Empty "q" returns a capped sample plus the total; "limit" caps results
(max 500).""",
    "list_services": """\
List SERVICE data sources (kind "service") -- non-placeable plugins that
expose a whole external service's API (e.g. Home Assistant, a weather API, a
generic REST endpoint) as data for a code element. They don't appear in
list_widgets (they can't be placed), but you use one exactly like a widget
source: its "key" is a valid "source"/"sources[].key" for a code or data
element. Workflow: list_services() -> get_widget_options(key) to see its
scope options -> probe_widget_data(key, {}) with EMPTY options first (a
service returns a self-describing map of the scopes/endpoints it offers) ->
probe_widget_data(key, {scope...}) to see a specific slice -> use it as a
source. Returns {services: [{key, name, description, options}]}.""",
    "get_widget_options": """\
Get the configurable options for one widget, so you can fill an element's
"options" correctly (e.g. a weather widget's location). Also returns the
widget's full "desc" (list_widgets carries only its first sentence). Each
option carries a "format" hint for its type. An option with "show_if" only
applies while the named options match; one with "advanced": true is
fine-tuning the editor folds under "More options", normally fine at its
default. Big choice lists (HA entity
pickers) are omitted by default (the option shows "choices_count" + a
"choices_endpoint"); pass include_choices=True to inline them, or call
get_widget_choices() to page.""",
    "get_widget_choices": """\
Page through the choice rows for one of a widget's options (kept out of
get_widget_options so a picker with hundreds of entries doesn't bloat the
schema). "q" filters by case-insensitive substring on value/label.""",
    "probe_widget_data": """\
Return a widget's data as JSON to pick "field" paths before binding a data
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
the whole payload, or raise max_items, when you genuinely need every row.""",
    "list_devices": """\
List registered display devices with panel dims AND colour capability:
"color_mode" (e.g. "6-colour (Spectra 6)"), "colors" (the inks the panel
prints flat), "blends" (what it prints by dithering two of those together),
"gamut", "orientation", and a "mono" flag. Match a canvas's w/h to the target
panel. Honour "mono" for grayscale-only panels.

"colors" is NOT the palette to design from, it is the subset that stays crisp
at any size. A Spectra 6 panel reports 6 inks and 18 blends, so its real
vocabulary is two dozen colours, not six; building a dashboard out of the six
flat primaries is the single most common way to make one look cheap. Each
blend carries its own hex (computed from this panel's palette, so a calibrated
panel reports what it will really print), the two inks it mixes, and
"safe_on". Pure inks for type, hairlines and icons; blends for the large
areas -- card and panel fills, headers, chart bands, backgrounds -- where the
dither averages out and reads as the colour rather than as speckle. A colour
that is neither still renders, dithered to whatever is nearest, so use one
deliberately and check it with render_preview.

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

"firmware_version" is the firmware the device last said it runs, when it has
said. A device that can draw a control panel (a native screen) carries
"native": {glass: {w, h}, design: {w, h}, lit, enabled, firmware?, preview, drawing_primitives,
colour_formats, grayscale_levels?, bits_per_pixel?, palette?, refresh_modes?}.
"glass" is
the screen as it hangs in its own pixels, "design" the same in the design
pixels a scene's sizes are written in (at the scene's "scale": 1; a portrait
scene swaps w and h). A 1280x800 glass is 768x480 design pixels, so lay a
free-drawn page out in 768x480, not 1280x800. "lit" is false on paper.""",
    "list_pages": """\
List existing canvas (freeform) dashboards. For finding a page the operator has
referred to, or checking a name is free. Building a NEW dashboard does not need
this call: the target panel comes from list_devices and the design comes from
the request, so go straight to create_canvas_page rather than surveying what is
already there.""",
    "create_canvas_page": """\
Create a new, empty canvas dashboard and return its id. Size it to your
target panel (see list_devices), then call bind_devices(page_id, [device_ids])
RIGHT AWAY so the artboard and Send/schedule target the real hardware from the
start. Then build the layout (add an empty code element + append_code, or
set_canvas).""",
    "delete_canvas_page": """\
Delete a canvas dashboard by id (e.g. a throwaway QA page). Returns
{ok: true} on success, or 404 if it isn't a canvas page. If a lineup uses the
page it is NOT deleted: you get HTTP 409 {error: "page_in_lineups", lineups:
[...names]}. Repeat with remove_from_lineups=true to delete it and take it out
of those lineups (a lineup left with no other dashboard is deleted too).""",
    "get_canvas": """\
Get the full canvas document (size, appearance, and every element) for a
page, plus "rev" / "updated_at" / "updated_by". Keep the "rev" and pass it as
base_rev on your next write to be warned (HTTP 409) if the page drifted.
For the page you are editing. Reading an unrelated page to study its layout
before building a new one is wasted work and is not how house style is
carried: theme / style / font on the new document do that.""",
    "set_canvas": """\
Replace a canvas dashboard's document. Returns a compact {ok,id,rev,elements}
ack (not the full document), or an error with field-level "details" (HTTP 422) if
the document is invalid, so you can correct it and retry. Pass base_rev (the rev
from get_canvas) to be warned with HTTP 409 if the page changed under you. For a
one-field change prefer update_element / patch_canvas. After setting, call
render_preview() (or render_report()) to check the result.""",
    "set_canvas_background": """\
Generate an AI background image (fal.ai) from "prompt" and set it as the
canvas' full-bleed background; the data elements composite crisply ON TOP,
so the data never passes through the image model. Sized to the canvas'
aspect. Optional "model" (default flux/schnell), "style" (e.g. watercolor,
bauhaus, risograph), and "fit" (cover|contain|stretch).
The fal.ai API key lives on the "AI image" widget (the fal-image widget) --
that's the primary place it's configured, so if this returns a 400 about a
missing key, tell the user to paste their fal.ai key into that widget's
settings (Settings -> Widgets -> Fal Image). It also falls back to
app.fal.api_key or the FAL_KEY env var. Returns the ack plus the stored
"bg_image" URL; 502 if generation fails.""",
    "add_element": """\
Append ONE element to a canvas and save (each call is a separate save, so an
open editor updates live as you build). "element" is a single element object
(same shapes as set_canvas's "els"); returns {ok,id,rev,elements,element_id}.
Prefer this when building incrementally; use set_canvas to replace the whole
layout at once.

The element's type goes in "kind", NOT "type": {"kind": "code", "x": 0,
"y": 0, "w": 480, "h": 800, ...}. Unknown fields are refused with a 422
naming them rather than silently ignored, so "type" fails outright.""",
    "add_elements_bulk": """\
Append MANY elements to a canvas in one save (max 500). Built for a large
primitive board that won't fit in a single set_canvas body: chunk the elements
across a few calls instead of inlining a 20k+ document. All-or-nothing: if any
element is invalid (unknown field / schema error) nothing is appended and the
offending index is named, so a bad chunk never half-lands. Returns the ack plus
"element_ids" (in order) and "appended" (the count).""",
    "update_element": """\
Change ONE element in place without re-sending the whole document. "patch"
is a partial element ({field: value, ...}) merged over the existing one (a
provided "options"/"parts" replaces wholesale). The cheap edit path for a big
canvas: change a precision, a colour, a location, one box. Returns the ack.""",
    "append_code": """\
Append "text" to a code element's "field" ("html" | "css" | "js") and save.
Each call is a separate save, which pushes a live update to an editor open on
the page, so you can STREAM a code element in (chunk by chunk / line by line)
and watch it build up, instead of posting the whole blob at once. Typical flow:
add_element an empty code element (with its sources), then append_code repeatedly
for html, then css, then js. Returns the ack plus the field's new "length".
Don't thread base_rev while streaming (the rev changes every append).""",
    "delete_element": """\
Remove ONE element from a canvas by id. Returns the compact ack.""",
    "patch_canvas": """\
Change document-level fields (any of name, w, h, theme, style, font, bg,
bg_image, bg_fit) without touching the elements.
How often a display wakes is set on the display, not here: a
"sleep_interval_s" in the patch is ignored. Use
update_element / set_canvas for elements. Returns the ack.""",
    "arrange": """\
Compute "count" aligned child boxes inside "box" ({x,y,w,h}) for a
"grid" / "row" / "column" layout, so you place cells by intent instead of
hand-computing pixels. "gap" is the space between cells, "pad" the inset from
the box edge, "cols" forces a grid column count (default ~sqrt). Returns
{boxes:[{x,y,w,h}, ...]}; spread them across your elements' geometry (bake
them in as normal elements — they stay individually editable).""",
    "measure_text": """\
Measure how wide/tall text renders in a widget font, so a box fits its
content (prevents clipping). "items" is a list of {text, font?, size?, weight?,
max_width?}. Returns {items:[{text,width,height,fits}]} where "fits" is whether
the text is within max_width. Font names come from
list_widgets(section="appearance").fonts.""",
    "describe_actions": """\
The authoritative touch-action vocabulary for canvas elements, so you don't
have to reverse-engineer it: the element fields (on_tap / on_swipe / on_slide /
actions), the string grammar (refresh / rotate_next / rotate_prev / step:<n> /
page:<id> / webhook:<url>), the Home Assistant object form and every input
variation that normalises to it, the slider {value} placeholder, the provenance
rule (webhook/HA fire only from config, not raw markup), and how to verify wiring.
Element-level actions are NOT part of get_widget_options (that's cell data).""",
    "render_report": """\
Read back what a canvas actually rendered, as JSON (a companion to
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
widget caches), so a stale cached result can't mislead a debugging pass.""",
    "render_preview": """\
Render the canvas to a PNG at its authored size and return the image, so you
can visually check the layout and iterate. This is your feedback loop: place →
render_preview → adjust → set_canvas → render_preview again. For a
machine-readable check (values, overflow, colours), use render_report().
fresh=True re-fetches widget data (bypasses the last-good fallback and widget
caches) -- use it while debugging so a stale cached result can't mislead you.""",
    "push_to_device": """\
Render the canvas ONCE and fan it out to the given devices (ids from
list_devices), each fitted/quantised to its own panel by the server.
device_ids is required and may list many panels -- pushing is always
explicit. This is a one-off; use bind_devices to remember the target set
for scheduling. Returns {sent: [...], errors: [...]}.""",
    "bind_devices": """\
Persistently bind a canvas to a set of devices (replaces the set; []
unbinds). Call this EARLY -- right after create_canvas_page -- not just before
a push: it SAVES the target set on the page so the artboard, a later schedule /
rotation, and the visual editor's Send all hit the same panels. Unlike
push_to_device (a one-off fan-out), it doesn't render. Ids not matching a
registered device (list_devices) are dropped and returned under "unknown".
Returns {bound, unknown}.""",
    "list_rotations": """\
List rotations: ordered page cycles that advance on a wall-clock
anchor (and via prev/next buttons). Each has steps [{page_id,
dwell_minutes}] and device_ids.""",
    "create_rotation": """\
Create or replace a rotation. 'rotation' is a full object:
{id, name, device_ids, steps:[{page_id, dwell_minutes}], anchor?
("HH:MM"), days_of_week?}. Bind the step pages to the devices first
(bind_devices). Returns {ok, id}, or 422 with "details" on a bad shape.

A dashboard bound only to OTHER displays cannot show on this record's
display_ids, so it is refused with 409 {code:"pages_not_bound",
unbound_pages:[{id, name, bound_to}], fix:{bind_pages:[ids]}} and nothing
is saved or bound. To proceed, either bind the dashboards to the display
first (bind_devices), or repeat the call with consent in the same object:
"bind_pages": [ids] moves them to this display, and "bind_also": [ids]
binds them to it while keeping their other displays. "bind_remove":
{id: [display ids]} removes only the named bindings and preserves ones added
since you loaded the record. Legacy "bind_keep": {id: [display ids]} keeps
only those. Never bind a
dashboard on your own initiative: it may belong to another lineup, so ask
the user (or pick a dashboard already on this display). A dashboard bound
to no display is allowed as before.""",
    "delete_rotation": """\
Delete a rotation by id.""",
    "list_schedules": """\
List schedules: time-driven pushes of a page to its devices (interval
or daily, with day-of-week + time-window filters).""",
    "create_schedule": """\
Create or replace a schedule. 'schedule' is a full object:
{id, name, page_id, type ("interval"|"daily"), interval_minutes? or
fires_at?, days_of_week?, priority?}. Returns {ok, id}, or 422 with
"details" on a bad shape.

'name' is REQUIRED alongside 'id' and must be non-empty; omitting it
422s. A daily schedule's 'fires_at' is a FULL datetime, not "HH:MM":
only the time-of-day is used, so the date is a placeholder and
"2000-01-01T06:00:00" is the conventional way to write 6am.

A dashboard bound only to OTHER displays cannot show on this record's
display_ids, so it is refused with 409 {code:"pages_not_bound",
unbound_pages:[{id, name, bound_to}], fix:{bind_pages:[ids]}} and nothing
is saved or bound. To proceed, either bind the dashboards to the display
first (bind_devices), or repeat the call with consent in the same object:
"bind_pages": [ids] moves them to this display, and "bind_also": [ids]
binds them to it while keeping their other displays. "bind_remove":
{id: [display ids]} removes only the named bindings and preserves ones added
since you loaded the record. Legacy "bind_keep": {id: [display ids]} keeps
only those. Never bind a
dashboard on your own initiative: it may belong to another lineup, so ask
the user (or pick a dashboard already on this display). A dashboard bound
to no display is allowed as before.""",
    "delete_schedule": """\
Delete a schedule by id.""",
    "list_decks": """\
List decks: groups of pages kept pre-rendered per device so a button
press or touch that moves between them is instant. Each page links to
others by a button name or a touch zone.""",
    "suggest_decks": """\
Suggest decks derived from the page:<id> tap/swipe links you set on
page elements (on_tap / on_swipe): connected clusters of linked pages,
each a ready-to-create Deck with its graph + touch zones filled in. Use
this after wiring inter-page navigation to offer the user a deck.""",
    "create_deck": """\
Create or replace a deck. 'deck' is a full object: {id, name,
device_ids, pages:[{page_id, refresh_interval_minutes? (per-page
override of the deck default; 0 = warm only on first visit),
render_on_request? (with 0: never warmed, rendered when a press asks
for the page), links:
[{target_page_id, and exactly one of button:"left"/"right"/... OR
zone:{x,y,w,h in 0..1}}]}], entry_page_id?, refresh_interval_minutes?,
render_on_request? (with refresh_interval_minutes 0: nothing is
rendered ahead, each page is rendered when a press asks for it)}.
Link targets must be pages in the deck. Prefer suggest_decks() to build
one from existing page links. Omitting links entirely is also fine: the
server derives the graph from the pages' page:<id> tap/swipe links, and
pages still link-less after that get default prev/next (left/right)
navigation on-device, so a plain {id, name, device_ids, pages:[{page_id}]}
deck navigates out of the box. Returns {ok, id, links_derived}, or 422
on a bad shape.

A dashboard bound only to OTHER displays cannot show on this record's
display_ids, so it is refused with 409 {code:"pages_not_bound",
unbound_pages:[{id, name, bound_to}], fix:{bind_pages:[ids]}} and nothing
is saved or bound. To proceed, either bind the dashboards to the display
first (bind_devices), or repeat the call with consent in the same object:
"bind_pages": [ids] moves them to this display, and "bind_also": [ids]
binds them to it while keeping their other displays. "bind_remove":
{id: [display ids]} removes only the named bindings and preserves ones added
since you loaded the record. Legacy "bind_keep": {id: [display ids]} keeps
only those. Never bind a
dashboard on your own initiative: it may belong to another lineup, so ask
the user (or pick a dashboard already on this display). A dashboard bound
to no display is allowed as before.""",
    "delete_deck": """\
Delete a deck by id.""",
    "native_scene_guide": """\
The scene format of a NATIVE SCREEN (experimental): a touch screen that draws its own
page on the device from one JSON document instead of showing a rendered dashboard. Read
this before get_native_scene / set_native_scene: it lists the layout nodes, the parts a
card is composed from, the whole cards, and how values, Home Assistant sources and
actions are named.""",
    "get_native_scene": """\
Read a device's native scene. Returns {scene, capabilities, enabled, firmware, panel, panels, shown}:
"enabled" says whether the screen is set to draw it, "firmware" what the screen's firmware
last said of itself (native: false means it cannot draw one). A screen can have several
control panels, each a scene with a name: "panels" lists them ({id, name}), "shown" is the
id of the one the screen draws, "panel" the one this scene is. Pass "panel" (an id) to read
another; without it you get the one shown. 404 when native screens are turned off on this
server.

A large scene (a free-drawn panel runs past 150 KB) is more than a tool result holds.
"save_path" (a local file) has the bridge write the scene there as JSON and return the rest
with "scene_path" and "scene_bytes" in its place; edit the file and hand it back with
set_native_scene(scene_path=...), or change a part with patch_native_scene.""",
    "set_native_scene": """\
Save a device's native scene (the whole document; see native_scene_guide) and send it to
the screen at once if it is connected. Start from get_native_scene and keep the keys you
did not mean to change. A custom layout is composed here from parts (text, icon, key,
bar, space in rows, cols and cards): it needs no firmware or server release.

The screen only draws a native scene while the device is set to; until then it keeps
showing its dashboards. Pass enabled=True to set it (the result's "enabled" says how it
stands), and say so to the operator: the device changes over at its next check-in, and
enabled=False sends it back to dashboards. An open Native screen editor follows each
save, so the operator watches the page come together.

A screen can have several control panels. Without "panel" the scene is saved as the one
the screen draws. "panel" (an id from get_native_scene) saves over that one; "new_panel"
(a name) makes another and saves the scene as it, which is how to add a panel without
replacing the operator's. Only the panel the screen draws is sent to the screen:
enabled=True also makes the saved panel that one.

The result's "warnings" lists what will not draw or work as written, each with its page
and node path, e.g. page[1] "Music" > card[0] > row[1] > icon[2]: unknown icon "speeker":
an unknown icon, type or key, a bind or an action that names nothing in data, sources or
actions, an "opens" that names no page, a spin with no bind. The scene is saved all the
same; fix them and save again.

SIZE: neither the server nor the bridge caps a scene (52 MB was measured to save; the web
server's own cap is 1 GiB). The real cost is yours: a scene passed inline is written out in
full on every call. "scene_path" (a local JSON file the bridge reads) stands in for "scene";
patch_native_scene changes one page or one node without sending the rest.""",
    "render_native_preview": """\
A picture of a native scene exactly as the device would draw it: the same renderer,
the values its sources say right now, its pictures. This is the feedback loop for a
native page: set or draft a scene, render_native_preview, LOOK at it, fix what is off
(clipped text, overlaps, weak contrast, a blank where an icon name was wrong), and
render again. Do this after every meaningful change; do not hand a page over unseen.

Pass "scene" to see a draft before saving it (nothing is saved or sent to the screen);
leave it out for the saved scene. "page" is the page's index. "glass" overrides the
device's own. Choose "lcd" (lit, colour), "ink16" (E1003, 16 greys), "ink4" (four
greys), "ink2" (black and white) or "ink6" (six colours). "scene_path" (a local JSON file the bridge
reads) stands in for "scene".

MOTION: one picture is one moment, and blink, drift, motion, spin and roll cannot be judged
from it. "frames" (2 to 12) draws the page at that many moments spread evenly over "span_ms"
(1 to 10000, default 2000) on the renderer's own clock, and returns one contact sheet: the
frames in a grid, each labelled with its time, what moved outlined in magenta ("mark": false
leaves the outlines off), and a line of text saying where it is. Use it whenever a page
moves: a pulse swells only 14%, and "Nothing moved" says a motion is not running. "animated":
true returns an animated GIF instead (for a person: an agent sees its first frame). Paper
never moves: check motion with "glass": "lcd".

Text beside the picture lists the scene's warnings, as set_native_scene gives them.""",
    "patch_native_scene": """\
Change one page or one node of a device's saved native scene and save it as set_native_scene
would (sent to the screen, the same "warnings"). Nothing else in the document is touched, so
a large scene need not be sent whole.

Name what to change with "page" (its index, its "id" or its "title"), with "node_id" (the
"id" a node carries; looked for on every page and in the alerts), or both (that node on that
page). Then give exactly one of "replace" (the whole new page or node) or "merge" (keys to
set on it; a key set to null is taken out; an object given replaces the one there whole).
An id on no node, or on more than one, is an error that says where it looked or where the
ids are, and nothing is saved. "panel" picks a control panel as in get_native_scene;
"enabled" is as in set_native_scene. The result names what changed ("patched"). A node's
"id" is for tools only: the renderer never reads it, so give one to every node you will
come back to.""",
    "say": """\
Keep a line in the log on Tesserae's Agent page. The server never sees your conversation with
the person, only your tool calls, so this is how your side of a build is on record for them:
what they asked for and what you are doing about it. Call it at the start of a piece of work
with "asked" (their request, in a sentence, in your words) and "text" (what you are about to
do), again when you change course or decide something they would want to know (why this
layout, what you could not do), and at the end with what you made. A sentence or two each
time, plain words, nothing private that they did not put on a dashboard themselves. It
changes nothing and costs one small call.""",
}
