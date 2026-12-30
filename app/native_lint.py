"""Native screens: warnings about a scene, for whoever wrote it.

A scene with a misspelt icon, a key the renderer does not read or a bind that
names nothing still draws: the renderer leaves out what it does not know, so an
older device keeps drawing a newer scene. That is right for the glass and bad
for an author, who sees a blank where something was meant to be and has to
guess why. These warnings say why, each naming the page, the node and the
problem::

    page[1] "Music" > card[0] > row[1] > icon[2]: unknown icon "speeker" (did you mean "speaker"?)

They are advice only. Nothing here refuses a scene: ``set_native_scene`` saves
it and the preview draws it, and the warnings ride along.

Which keys each type reads is the table in ``native_scene_keys``, kept apart so
the renderer's own table can replace it whole.
"""

from __future__ import annotations

import contextlib
import difflib
import json
import re
from pathlib import Path
from typing import Any

from app.native_convert import field_problems
from app.native_convert import problems as convert_problems
from app.native_scene_keys import (
    ACTION_FIELDS,
    ANY_NODE_KEYS,
    DOCUMENT_KEYS,
    NODE_KEYS,
    PAGE_KEYS,
    VALUE_KEY_FIELDS,
)

_ICON_MANIFEST = (
    Path(__file__).resolve().parents[1] / "static" / "icons" / "phosphor" / "manifest.json"
)
_ICONS: frozenset[str] | None = None

# The motion kinds the renderer knows (tn_components.c, lively()).
MOTION_KINDS = ("spin", "pulse", "beat", "swing", "shake", "bounce", "float")

# Keys whose string value may be a colour held as a value ("@key").
_COLOUR_KEYS = ("accent", "color", "fill", "fill_to", "border", "shadow", "glow", "track", "knob")

# What a document's "keys" may turn to without naming a page.
_PAGE_WORDS = ("prev", "next", "home")

# What to do instead, for keys that are often put where they do nothing.
_HINTS: dict[tuple[str, str], str] = {
    ("bar", "radius"): '; a bar\'s ends are always round ("ends": "square" on a newer renderer)',
    ("image", "radius"): "; to round a picture, put it in a box with radius and clip: true",
}

# The tokens of a text's "format" (clock_of), longest first, as the renderer reads them.
_CLOCK_TOKENS = re.compile(r"HH|H|h|mm|a|ddd|D|MMM")

# Past this many the list is cut short: the first are the ones to fix.
MAX_WARNINGS = 200


def known_icons() -> frozenset[str]:
    """The icon names a native screen draws: the Phosphor set the renderer
    carries (tesserae-native core/fonts/tn_icons.c), the same 1,530 names as
    the server's own manifest."""
    global _ICONS
    if _ICONS is None:
        try:
            raw = json.loads(_ICON_MANIFEST.read_text(encoding="utf-8"))
            _ICONS = (
                frozenset(s for s in raw if isinstance(s, str))
                if isinstance(raw, list)
                else frozenset()
            )
        except (OSError, ValueError):
            _ICONS = frozenset()
    return _ICONS


def _near(word: str, choices: Any) -> str:
    match = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.75)
    return f' (did you mean "{match[0]}"?)' if match else ""


def _root(key: str) -> str:
    """The value key a path starts from: "picked.title" is under "picked"."""
    return key.split(".", 1)[0].split("[", 1)[0]


class _Lint:
    def __init__(self, scene: dict[str, Any], icons: frozenset[str]) -> None:
        self.scene = scene
        self.icons = icons
        self.out: list[str] = []
        self.page_ids = {
            str(p.get("id"))
            for p in scene.get("pages") or []
            if isinstance(p, dict) and p.get("id") is not None
        }
        actions = scene.get("actions")
        self.actions = set(actions) if isinstance(actions, dict) else set()
        self.values = self._defined_values()

    # -- what the scene defines -------------------------------------------------

    def _defined_values(self) -> set[str]:
        """Every value key something in the scene gives a value: "data",
        "sources", an action that sets one, and what the glass writes itself
        (a "do", a "put", a timer's key, a field's text)."""
        found: set[str] = set()
        for block in ("data", "sources"):
            held = self.scene.get(block)
            if isinstance(held, dict):
                found.update(str(k) for k in held)
        for spec in (
            (self.scene.get("actions") or {}).values()
            if isinstance(self.scene.get("actions"), dict)
            else ()
        ):
            if isinstance(spec, dict) and isinstance(spec.get("set"), str):
                found.add(_root(spec["set"]))

        def sets(do: Any) -> None:
            for one in do if isinstance(do, list) else [do]:
                if isinstance(one, dict) and isinstance(one.get("set"), str):
                    found.add(_root(one["set"]))

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item)
                return
            if not isinstance(node, dict):
                return
            sets(node.get("do"))
            hold = node.get("hold")
            if isinstance(hold, dict):
                sets(hold.get("do"))
                if isinstance(hold.get("put"), str):
                    found.add(_root(hold["put"]))
            if isinstance(node.get("put"), str):
                found.add(_root(node["put"]))
            if node.get("type") == "timer" and isinstance(node.get("key"), str):
                found.add(_root(node["key"]))
            if node.get("type") == "entry" and isinstance(node.get("bind"), str):
                found.add(_root(node["bind"]))
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)

        walk(self.scene.get("pages"))
        walk(self.scene.get("alerts"))
        keys = self.scene.get("keys")
        if isinstance(keys, dict):
            for spec in keys.values():
                if isinstance(spec, dict):
                    sets(spec.get("do"))
        return found

    # -- the checks ----------------------------------------------------------------

    def warn(self, where: str, problem: str) -> None:
        self.out.append(f"{where}: {problem}")

    def value(self, where: str, field: str, key: Any) -> None:
        if not isinstance(key, str) or not key or key.startswith(("$", "_")):
            return
        root = _root(key)
        if root.startswith("_") or root in self.values:
            return
        self.warn(
            where,
            f'{field} "{key}" names no value: it is in neither "data" nor "sources", '
            f"and nothing in the scene sets it{_near(root, self.values)}",
        )

    def action(self, where: str, field: str, name: Any) -> None:
        if not isinstance(name, str) or not name or name.startswith("_"):
            return
        if name not in self.actions:
            self.warn(
                where, f'{field} "{name}" names no action in "actions"{_near(name, self.actions)}'
            )

    def page(self, where: str, field: str, target: Any) -> None:
        if not isinstance(target, str) or not target:
            return
        if target not in self.page_ids:
            self.warn(where, f'{field} "{target}" names no page{_near(target, self.page_ids)}')

    def icon(self, where: str, field: str, name: Any) -> None:
        if not self.icons or not isinstance(name, str) or not name:
            return
        if name.startswith(("@", "$")) or "{" in name:
            return
        if name not in self.icons:
            said = "" if field == "icon" else f"{field}: "
            self.warn(where, f'{said}unknown icon "{name}"{_near(name, self.icons)}')

    def colour(self, where: str, key: str, colour: Any) -> None:
        if not isinstance(colour, str):
            return
        if colour.startswith("#") and not re.fullmatch(
            r"#[a-fA-F0-9]{3}(?:[a-fA-F0-9]{3})?", colour
        ):
            self.warn(where, f'invalid {key} "{colour}", expected #RGB or #RRGGBB')
        if colour.startswith("@") and not colour.startswith("@$"):
            self.value(where, key, colour[1:])

    def paint(self, where: str, paint: dict[str, Any]) -> None:
        for key in _COLOUR_KEYS:
            self.colour(where, key, paint.get(key))
        for field in (
            "on",
            "down",
            "disabled_style",
            "track_style",
            "thumb_style",
            "fill_style",
            "thumb",
        ):
            style = paint.get(field)
            if isinstance(style, dict):
                self.paint(f"{where} > {field}", style)

    def node(self, node: Any, where: str) -> None:
        if not isinstance(node, dict):
            self.warn(where, 'not a node: a node is an object with a "type"')
            return
        kind = node.get("type")
        known = NODE_KEYS.get(kind) if isinstance(kind, str) else None
        if not isinstance(kind, str) or not kind:
            self.warn(where, 'no "type": the node is left out')
        elif known is None:
            self.warn(where, f'unknown type "{kind}": the node is left out{_near(kind, NODE_KEYS)}')
        else:
            allowed = known | ANY_NODE_KEYS | {"hold_auto"}  # generated by native_kit
            for key in node:
                if key.startswith("_") or key in allowed:
                    continue
                hint = _HINTS.get((kind, key)) or _near(key, allowed)
                article = "an" if kind[0] in "aeiou" else "a"
                self.warn(where, f'unknown key "{key}" on {article} {kind}: it is ignored{hint}')
        kind = kind if isinstance(kind, str) else ""

        # Icons, wherever a node names one.
        self.icon(where, "icon", node.get("icon"))
        self.icon(where, "icon_on", node.get("icon_on"))
        mapped = node.get("map")
        if isinstance(mapped, dict):
            icons = mapped.get("icon")
            if isinstance(icons, dict):
                for name in icons.values():
                    self.icon(where, "map.icon", name)
            self.value(where, "map.bind", mapped.get("bind"))
        for listed in ("keys", "options"):
            items = node.get(listed)
            if isinstance(items, list):
                for i, item in enumerate(items):
                    if isinstance(item, dict):
                        self.icon(where, f"{listed}[{i}].icon", item.get("icon"))
                        if listed == "keys":
                            self.action(where, f"{listed}[{i}].action", item.get("action"))

        # Values it reads.
        for field in VALUE_KEY_FIELDS["*"] + VALUE_KEY_FIELDS.get(kind, ()):
            if kind == "entry" and field == "bind":
                continue  # a field writes what is typed under its bind
            self.value(where, field, node.get(field))
        for moving in ("blink", "drift", "motion", "spin", "turn"):
            spec = node.get(moving)
            if isinstance(spec, dict):
                self.value(where, f"{moving}.bind", spec.get("bind"))
        self.value(where, "from", node.get("from"))
        self.paint(where, node)

        # A clock_of's format: a letter outside the tokens is read as one.
        fmt = node.get("format")
        if kind == "text" and isinstance(fmt, str):
            stray = sorted(set(re.findall(r"[A-Za-z]", _CLOCK_TOKENS.sub("", fmt))))
            if stray:
                self.warn(
                    where,
                    f'format "{fmt}" has letters that are no token ({", ".join(stray)}): in a word '
                    "the letters that are tokens are read as the time (the D of a word is the day); "
                    'put words in "prefix" or a text of their own',
                )

        # How it moves.
        motion = node.get("motion")
        word = (
            motion
            if isinstance(motion, str)
            else motion.get("kind")
            if isinstance(motion, dict)
            else None
        )
        if word is not None and word not in MOTION_KINDS:
            self.warn(where, f'motion "{word}" is no motion kind: one of {", ".join(MOTION_KINDS)}')
        spin = node.get("spin")
        if (
            spin is not None
            and kind in ("line", "arc")
            and not (
                isinstance(spin, dict) and isinstance(spin.get("bind"), str) and spin.get("bind")
            )
        ):
            self.warn(
                where,
                'spin has no "bind": it turns only while that value is on, so it never turns'
                + (" (and a line with such a spin is not drawn at all)" if kind == "line" else "")
                + '; for a turn that never stops use "motion": "spin"',
            )

        # What a touch does.
        for field in ACTION_FIELDS:
            self.action(where, field, node.get(field))
        self.page(where, "opens", node.get("opens"))
        hold = node.get("hold")
        if isinstance(hold, dict):
            self.action(where, "hold.action", hold.get("action"))
            self.page(where, "hold.opens", hold.get("opens"))
            self.value(where, "hold.from", hold.get("from"))

        # What it holds.
        children = node.get("children")
        if isinstance(children, list):
            for i, child in enumerate(children):
                name = child.get("type") if isinstance(child, dict) else None
                self.node(child, f"{where} > {name or 'node'}[{i}]{_tag(child)}")
        if kind == "each" and "layouts" in node:
            layouts = node["layouts"]
            if not isinstance(layouts, list) or not isinstance(node.get("place"), dict):
                self.warn(where, "layouts needs a list and place")
            else:
                for i, layout in enumerate(layouts):
                    path = f"{where} > layouts[{i}]"
                    if (
                        not isinstance(layout, dict)
                        or set(layout) - {"max", "x", "y", "items"}
                        or type(layout.get("max")) is not int
                        or not 1 <= layout["max"] <= 30
                    ):
                        self.warn(path, "expected max (1 to 30), x, y and optional items")
                        continue
                    for axis in ("x", "y"):
                        points = layout.get(axis)
                        if (
                            not isinstance(points, list)
                            or len(points) != layout["max"]
                            or any(type(v) not in (float, int) for v in points)
                        ):
                            self.warn(path, f"{axis} needs one number per place")
                    slots = layout.get("items", [])
                    if not isinstance(slots, list) or len(slots) > layout["max"]:
                        self.warn(path, "items needs a list no longer than max")
                    else:
                        for j, slot in enumerate(slots):
                            self.node(slot, f"{path} > items[{j}]")
        following = node.get("following")
        if kind == "each" and isinstance(following, list):
            for i, extra in enumerate(following):
                self.node(extra, f"{where} > following[{i}]")
        for inner in ("item", "empty"):
            if isinstance(node.get(inner), dict):
                self.node(node[inner], f"{where} > {inner}{_tag(node[inner])}")

    def document(self) -> None:
        s = self.scene
        for key in s:
            if not key.startswith("_") and key not in DOCUMENT_KEYS:
                self.warn(
                    "document", f'unknown key "{key}": it is ignored{_near(key, DOCUMENT_KEYS)}'
                )
        self.colour("document", "accent", s.get("accent"))
        palette = s.get("palette")
        if isinstance(palette, dict):
            for key, colour in palette.items():
                self.colour("palette", key, colour)
        if "glass" in s and s["glass"] not in (
            "clean",
            "quick",
            "quick-only",
            "quickest",
            "quickest-only",
        ):
            self.warn("document", 'unknown "glass" refresh setting, the E1003 will use GC16')
        pages = s.get("pages")
        for i, page in enumerate(pages if isinstance(pages, list) else []):
            if not isinstance(page, dict):
                continue
            label = page.get("title") or page.get("id") or ""
            where = f'page[{i}] "{label}"'
            for key in page:
                if not key.startswith("_") and key not in PAGE_KEYS and key != "says":
                    self.warn(
                        where,
                        f'unknown key "{key}" on a page: it is ignored{_near(key, PAGE_KEYS)}',
                    )
            self.value(where, "title_bind", page.get("title_bind"))
            self.value(where, "background", page.get("background"))
            root = page.get("root")
            if root is None:
                self.warn(where, 'no "root": the page is empty')
                continue
            kind = root.get("type") if isinstance(root, dict) else None
            self.node(root, f"{where} > {kind or 'root'}{_tag(root)}")
        self.value("document", "background", s.get("background"))
        self.value("document", "palette_bind", s.get("palette_bind"))

        bound = s.get("page_bind")
        if isinstance(bound, str):
            self.value("document", "page_bind", bound)
        elif isinstance(bound, dict):
            self.value("document", "page_bind.bind", bound.get("bind"))
            for value, target in (bound.get("pages") or {}).items():
                self.page("document", f"page_bind.pages.{value}", target)

        rest = s.get("rest")
        if isinstance(rest, dict):
            for part, spec in (("rest", rest), ("rest.night", rest.get("night"))):
                if not isinstance(spec, dict):
                    continue
                for field in ("wake", "switch", "now", "bind"):
                    self.value("document", f"{part}.{field}", spec.get(field))
                self.page("document", f"{part}.page", spec.get("page"))
                for target in (
                    spec.get("pages") or [] if isinstance(spec.get("pages"), list) else []
                ):
                    self.page("document", f"{part}.pages", target)

        lock = s.get("lock")
        if isinstance(lock, dict):
            self.value("document", "lock.bind", lock.get("bind"))
        alarm = s.get("alarm")
        if isinstance(alarm, dict):
            self.value("document", "alarm.at", alarm.get("at"))
            self.value("document", "alarm.on", alarm.get("on"))
            self.action("document", "alarm.action", alarm.get("action"))

        alerts = s.get("alerts")
        for i, alert in enumerate(alerts if isinstance(alerts, list) else []):
            if not isinstance(alert, dict):
                continue
            where = f"alerts[{i}]"
            self.value(where, "while", alert.get("while"))
            self.value(where, "text_bind", alert.get("text_bind"))
            self.action(where, "action", alert.get("action"))
            self.page(where, "opens", alert.get("opens"))
            self.icon(where, "icon", alert.get("icon"))
            if isinstance(alert.get("node"), dict):
                self.node(alert["node"], f"{where} > node{_tag(alert['node'])}")

        sources = s.get("sources")
        if isinstance(sources, dict):
            for name, source in sources.items():
                if not isinstance(source, dict):
                    continue
                where = f"sources.{name}"
                if "convert" in source:
                    for at, problem in convert_problems(source["convert"]):
                        self.warn(f"{where} > convert{at}", problem)
                rows = source.get("rows")
                if isinstance(rows, dict):
                    for row, spec in rows.items():
                        if isinstance(spec, dict):
                            for at, problem in field_problems(spec):
                                self.warn(f"{where} > rows.{row}{at}", problem)

        keys = s.get("keys")
        if isinstance(keys, dict):
            for name, spec in keys.items():
                if not isinstance(spec, dict):
                    continue
                where = f"keys.{name}"
                self.action(where, "action", spec.get("action"))
                target = spec.get("page")
                if isinstance(target, str) and target not in _PAGE_WORDS:
                    self.page(where, "page", target)


def _tag(node: Any) -> str:
    """A node's own id in its path, when it has one: card[0]#lamp."""
    if isinstance(node, dict) and isinstance(node.get("id"), str) and node["id"]:
        return f"#{node['id']}"
    return ""


def scene_warnings(scene: Any, icons: frozenset[str] | None = None) -> list[str]:
    """Everything in `scene` that will not draw or work as it reads, one line
    each, in document order. Empty for a scene with nothing to say. Never
    raises on a scene of any shape: what it cannot read it passes over."""
    if not isinstance(scene, dict):
        return []
    lint = _Lint(scene, known_icons() if icons is None else icons)
    # Advice only: a scene this cannot read to the end is not refused for it.
    with contextlib.suppress(Exception):
        lint.document()
    out = lint.out
    if len(out) > MAX_WARNINGS:
        out = [*out[:MAX_WARNINGS], f"... and {len(out) - MAX_WARNINGS} more warnings"]
    return out
