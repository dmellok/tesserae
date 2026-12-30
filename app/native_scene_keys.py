"""Native screens: which keys each node type reads, for the scene warnings.

THIS TABLE IS MEANT TO BE REPLACED WHOLE. It is the renderer's own type ->
keys table as checked against ``core/tn_components.c`` (tesserae-native, after
6971397), including keys of renderer changes still on their way to a release
(a bar's "ends", a clock's "style" and its text keys, the graph contract's
"series", "stacked", "axes", "grid", "legend", "scrub"), so a scene written for
them is not warned about. When the renderer publishes a new table, paste it
over ``NODE_KEYS``, ``ANY_NODE_KEYS``, ``DOCUMENT_KEYS`` and ``PAGE_KEYS`` and
run ``tests/test_native_lint.py``.

A key missing here only costs a false warning ("unknown key"), never a refused
scene: the warnings are advice and the scene still saves.
"""

from __future__ import annotations

# Keys any node takes, whatever its type (SCENE.md, "Any node, anywhere"), and
# the keys a node carries for the container it stands in: a grid's "at" and
# "span", a row's or a card's "grow", a free box's "x", "y", "w", "h" and
# "anchor", a live stack's "while" and "is".
ANY_NODE_KEYS: frozenset[str] = frozenset(
    {
        "type",
        # never read by the renderer: it names a node for tools (patch_native_scene)
        "id",
        # what it looks like, and whether it is there
        "font",
        "font_size",
        "paper",
        "letter_space",
        "color",
        "text_opa",
        "accent",
        "when",
        "unless",
        "is",
        # what a touch does
        "opens",
        "put",
        "from",
        "hold",
        "do",
        "guard",
        "map",
        # how it moves
        "blink",
        "drift",
        "motion",
        "turn",
        # where it stands in its container
        "x",
        "y",
        "w",
        "h",
        "anchor",
        "at",
        "span",
        "grow",
        "while",
        # the server's: "touches": "auto" reads a tile's entity (native_kit)
        "entity",
        "related",  # additional read-only entities on the generated detail page
    }
)

NODE_KEYS: dict[str, frozenset[str]] = {
    "actions": frozenset({"action", "bind", "caption_bind", "icon", "keys", "label"}),
    "arc": frozenset(
        {"bind", "color", "end", "max", "min", "rounded", "spin", "start", "track", "width"}
    ),
    "bar": frozenset(
        {
            "action",
            "bind",
            "color",
            "ends",
            "max",
            "min",
            "of",
            "power_key",
            "preview",
            "running",
            "since",
            "size",
            "step",
            "thumb",
            "times",
            "track",
        }
    ),
    "box": frozenset(
        {
            "action",
            "align",
            "bind",
            "border",
            "border_opa",
            "border_width",
            "children",
            "clip",
            "cross",
            "cut",
            "down",
            "ease",
            "fill",
            "fill_opa",
            "fill_to",
            "gap",
            "glow",
            "glow_opa",
            "glow_size",
            "glow_spread",
            "grad",
            "grad_at",
            "grad_size",
            "layout",
            "move",
            "on",
            "pad",
            "radius",
            "scroll",
            "shadow",
            "shadow_blur",
            "shadow_opa",
            "shadow_x",
            "shadow_y",
            "snap",
            "toggle",
            "value",
            "fill_to_opa",
        }
    ),
    "button": frozenset({"action", "icon", "label", "page"}),
    "card": frozenset({"align", "children", "cross", "gap", "icon", "label"}),
    "chart": frozenset(
        {
            "base",
            "bind",
            "history",
            "history2",
            "icon",
            "kind",
            "label",
            "max",
            "min",
            "precision",
            "range",
            "unit",
        }
    ),
    "chips": frozenset({"action", "bind", "icon", "label", "options", "options_bind"}),
    "climate": frozenset(
        {
            "action",
            "bind",
            "icon",
            "label",
            "max",
            "min",
            "precision",
            "step",
            "target",
            "target_label",
            "unit",
        }
    ),
    "clock": frozenset(
        {
            "align",
            "caption_bind",
            "date",
            "flip",
            "flip_start",
            "hours",
            "icon",
            "label",
            "muted",
            "style",
        }
    ),
    "col": frozenset({"align", "children", "cross", "gap", "scroll", "snap"}),
    "dial": frozenset(
        {
            "action",
            "bind",
            "color",
            "end",
            "knob",
            "max",
            "min",
            "precision",
            "start",
            "step",
            "track",
            "width",
        }
    ),
    "each": frozenset(
        {
            "align",
            "bind",
            "cross",
            "empty",
            "gap",
            "item",
            "following",
            "layouts",
            "layout",
            "max",
            "place",
            "scroll",
            "snap",
        }
    ),
    "entry": frozenset({"action", "bind", "hint", "icon", "kind", "max", "size", "title"}),
    "gauge": frozenset({"bind", "icon", "label", "max", "min", "precision", "unit"}),
    "graph": frozenset(
        {
            "axes",
            "base",
            "bind",
            "grid",
            "history",
            "history2",
            "kind",
            "legend",
            "precision",
            "range",
            "scrub",
            "series",
            "stacked",
            "unit",
        }
    ),
    "grid": frozenset({"children", "cols", "gap", "rows"}),
    "heatmap": frozenset({"bind", "color", "empty", "gap", "radius", "rows"}),
    "hue": frozenset({"action", "bind", "kind", "max", "min", "saturation", "size"}),
    "icon": frozenset({"icon", "muted", "size"}),
    "image": frozenset(
        # "quality" is the server's: how small a live picture is sent
        {"bind", "cutout", "every", "frame", "icon", "label", "live", "open", "quality"}
    ),
    "key": frozenset({"action", "bind", "icon", "icon_on", "label", "size"}),
    "light": frozenset(
        {
            "action",
            "action_level",
            "bind",
            "icon",
            "label",
            "level",
            "max",
            "min",
            "off",
            "on",
            "step",
        }
    ),
    "line": frozenset({"line_opa", "color", "points", "rounded", "spin", "width"}),
    "list": frozenset({"action", "bind", "icon", "label", "max", "scroll", "snap"}),
    "media": frozenset(
        {
            "action",
            "action_next",
            "action_previous",
            "art",
            "artist",
            "bind",
            "icon",
            "label",
            "title",
        }
    ),
    "picker": frozenset({"action", "bind", "size", "step"}),
    "polygon": frozenset(
        {
            "action",
            "bind",
            "border",
            "border_width",
            "down",
            "fill",
            "fill_opa",
            "points",
            "toggle",
            "value",
        }
    ),
    "print": frozenset(
        {
            "art",
            "bed",
            "bind",
            "icon",
            "label",
            "layer",
            "layers",
            "nozzle",
            "remaining",
            "remaining_in",
            "state",
            "title",
        }
    ),
    "row": frozenset({"align", "children", "cross", "gap", "scroll", "snap"}),
    "segments": frozenset({"action", "bind", "options", "size"}),
    "slider": frozenset(
        {"action", "bind", "icon", "label", "max", "min", "precision", "step", "unit"}
    ),
    "space": frozenset(),
    "stack": frozenset({"children", "peek", "settle"}),
    "state": frozenset({"bind", "caption_bind", "icon", "label"}),
    "stepper": frozenset(
        {"action", "bind", "max", "min", "precision", "size", "step", "style", "unit"}
    ),
    "text": frozenset(
        {
            "tabular",
            "align",
            "bind",
            "clock_of",
            "flip",
            "flip_start",
            "format",
            "muted",
            "now",
            "precision",
            "prefix",
            "roll",
            "since",
            "style",
            "suffix",
            "text",
            "time",
            "unit",
            "until",
        }
    ),
    "timer": frozenset({"action", "action_done", "icon", "key", "label", "presets"}),
    "toggle": frozenset({"action", "bind", "icon", "label", "off", "on"}),
    "value": frozenset(
        {
            "bind",
            "caption",
            "caption_bind",
            "history",
            "icon",
            "label",
            "max",
            "min",
            "precision",
            "unit",
        }
    ),
    "weather": frozenset(
        {"bind", "condition", "forecast", "icon", "label", "max", "min", "precision", "sky", "unit"}
    ),
}

# The same paint keys and states are available on custom touch regions.
_PAINT = frozenset({"fill", "fill_opa", "border", "border_width", "border_opa", "down"})
NODE_KEYS["ellipse"] = _PAINT | {"bind", "action", "value", "toggle", "on"}
NODE_KEYS["button"] |= _PAINT | {"radius", "fill_to", "grad", "fill_to_opa"}
NODE_KEYS["toggle"] |= {"track_style", "thumb_style"}
for _kind in ("slider", "bar"):
    NODE_KEYS[_kind] |= {"track_style", "fill_style"}
for _kind in ("box", "button", "bar", "toggle", "ellipse"):
    NODE_KEYS[_kind] |= {"disabled", "disabled_bind", "disabled_style"}

# Keys that name a VALUE KEY (a key of "data" or "sources", or one the scene
# sets itself), by node type. "*" applies to every type.
VALUE_KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "*": (
        "disabled_bind",
        "bind",
        "caption_bind",
        "options_bind",
        "history",
        "history2",
        "when",
        "unless",
        "while",
    ),
    "bar": ("of", "since", "running", "power_key"),
    "climate": ("target",),
    "light": ("level",),
    "media": ("title", "artist", "art"),
    "print": ("state", "remaining", "layer", "layers", "nozzle", "bed", "title", "art"),
    "text": ("until", "since", "clock_of"),
    "weather": ("condition", "forecast"),
}

# Keys that name an ACTION (a key of the scene's "actions").
ACTION_FIELDS: tuple[str, ...] = (
    "action",
    "action_next",
    "action_previous",
    "action_level",
    "action_done",
)

# Keys of the document itself, the renderer's and the server's.
DOCUMENT_KEYS: frozenset[str] = frozenset(
    {
        # the renderer's
        "scene",
        "pages",
        "theme",
        "pixel_type",
        "glass",
        "icons",
        "palette",
        "palette_bind",
        "accent",
        "look",
        "scale",
        "data",
        "light",
        "touch",
        "touch_ring",
        "sheet",
        "pad",
        "background",
        "dots",
        "slide",
        "page_bind",
        "rest",
        "pin",
        "keys",
        "lock",
        "alarm",
        "alerts",
        # the server's
        "sources",
        "actions",
        "orientation",
        "wake_every",
        "touches",
        "sent",
    }
)

# Keys of a page.
PAGE_KEYS: frozenset[str] = frozenset(
    {"id", "root", "title", "title_bind", "detail", "modal", "hidden", "pad", "background"}
)
