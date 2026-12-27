"""A control panel as a file somebody else can use (experimental).

A canvas dashboard travels as a bundle (:mod:`app.bundle`) and mostly works
where it lands: its widgets read the weather, a calendar, a feed. A control
panel is wired to one home. Every tile names a thing in somebody's Home
Assistant, and a file that carried those names would tell a stranger what the
house has and still do nothing on their wall.

So a shared panel names no thing. On the way out each entity id is replaced
by a stand-in of the same kind (``light.shared_1``) and listed under
``things`` with what it is used for; on the way in the person is asked, for
each, which of their own things it is. The file is one JSON document::

    {
      "tesserae_control_panel": 1,
      "exported_from": "0.529.0",
      "name": "Printer cam",
      "glass": {"w": 480, "h": 480, "kind": 0},
      "things": [{"id": "light.shared_1", "domain": "light", "used_for": ["lamp", "lamp.toggle"]}],
      "scene": {...},
      "pictures": {"<name>": "<base64>"},
      "left_out": ["<name>"]
    }

Also left out, because they belong to one install: the options a widget's
manifest marks secret, and the pictures uploaded for the panel unless the
person sharing it says to send them. A source that shows one of the sender's
dashboards as a picture is kept as written and reported on the way in: there
is no such dashboard at the other end.
"""

from __future__ import annotations

import base64
import binascii
import copy
import json
import re
from typing import Any

from app import bundle

FORMAT_KEY = "tesserae_control_panel"
FORMAT_VERSION = 1
MAX_BYTES = 12 * 1024 * 1024
_PICTURES_MAX_BYTES = 8 * 1024 * 1024

_ENTITY = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_STAND_IN = re.compile(r"^[a-z0-9_]+\.shared_\d+$")
# Where a scene names a thing. "ha" names one in a source and a service in an
# action (light.toggle), so it only counts outside "actions".
_ENTITY_KEYS = ("entity_id", "entity")


class ShareError(ValueError):
    """The file is not a control panel this server can read. The message is
    for the person who chose it."""


def _walk(
    node: Any, swap: Any, *, in_actions: bool = False, binding: bool = False, where: str = ""
) -> Any:
    """The scene with every thing it names passed through ``swap(id, where)``.
    ``where`` is the source key or action id the name was found under, or the
    words on the tile, which is what a person knows it by."""
    if isinstance(node, list):
        return [_walk(item, swap, in_actions=in_actions, where=where) for item in node]
    if not isinstance(node, dict):
        return node
    label = node.get("label") if isinstance(node.get("label"), str) else node.get("text")
    here = str(label).strip()[:40] if isinstance(label, str) and label.strip() else where
    out: dict[str, Any] = {}
    for key, value in node.items():
        names = (
            key in _ENTITY_KEYS
            or (not in_actions and key == "ha")
            # Elsewhere these can be names of local data keys or widget settings.
            or (binding and key == "todo")
            or (binding and not in_actions and key in ("forecast", "calendar", "history"))
        )
        if names and isinstance(value, str) and _ENTITY.match(value):
            out[key] = swap(value, here)
        elif names and isinstance(value, list):
            out[key] = [
                swap(v, here) if isinstance(v, str) and _ENTITY.match(v) else v for v in value
            ]
        else:
            out[key] = _walk(value, swap, in_actions=in_actions, where=here)
    return out


def _walk_scene(scene: dict[str, Any], swap: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in scene.items():
        if key in ("sources", "actions") and isinstance(value, dict):
            # Each source and action is known by its own key.
            out[key] = {
                name: _walk(body, swap, in_actions=key == "actions", binding=True, where=str(name))
                for name, body in value.items()
            }
        else:
            out[key] = _walk(value, swap)
    return out


def _widget_sources(scene: dict[str, Any]) -> list[dict[str, Any]]:
    """Every part of the scene that reads a Tesserae widget."""
    found: list[dict[str, Any]] = []

    def look(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                look(item)
        elif isinstance(node, dict):
            if isinstance(node.get("widget"), str):
                found.append(node)
            for value in node.values():
                look(value)

    look(scene)
    return found


def _dashboards(scene: dict[str, Any]) -> int:
    count = 0

    def look(node: Any) -> None:
        nonlocal count
        if isinstance(node, list):
            for item in node:
                look(item)
        elif isinstance(node, dict):
            picture = node.get("picture")
            if isinstance(picture, dict) and isinstance(picture.get("page"), str):
                count += 1
            for value in node.values():
                look(value)

    look(scene)
    return count


def export_panel(
    scene: dict[str, Any],
    *,
    name: str,
    glass: tuple[int, int, int],
    version: str,
    assets: dict[str, bytes],
    with_pictures: bool,
    plugin_registry: Any = None,
) -> dict[str, Any]:
    """The panel as a document to hand on. ``assets`` is every picture
    uploaded for the screen, by name; the ones the scene names are sent or
    listed as left out."""
    stand_ins: dict[str, str] = {}
    used: dict[str, list[str]] = {}
    counts: dict[str, int] = {}

    def swap(entity_id: str, where: str) -> str:
        if entity_id not in stand_ins:
            domain = entity_id.split(".", 1)[0]
            counts[domain] = counts.get(domain, 0) + 1
            stand_ins[entity_id] = f"{domain}.shared_{counts[domain]}"
        stand_in = stand_ins[entity_id]
        if where and where not in used.setdefault(stand_in, []):
            used[stand_in].append(where)
        return stand_in

    shared = _walk_scene(copy.deepcopy(scene), swap)
    notes: list[str] = []
    for source in _widget_sources(shared):
        bundle._blank_secrets(
            plugin_registry, source.get("widget"), source.get("options"), "widget", notes
        )
    text = json.dumps(shared)
    named = sorted(n for n in assets if n in text)
    pictures: dict[str, str] = {}
    left_out: list[str] = []
    size = 0
    for asset in named:
        size += len(assets[asset])
        if with_pictures and size <= _PICTURES_MAX_BYTES:
            pictures[asset] = base64.b64encode(assets[asset]).decode("ascii")
        else:
            left_out.append(asset)
    return {
        FORMAT_KEY: FORMAT_VERSION,
        "exported_from": version,
        "name": name,
        "glass": {"w": glass[0], "h": glass[1], "kind": glass[2]},
        "things": [
            {
                "id": stand_in,
                "domain": stand_in.split(".", 1)[0],
                "used_for": used.get(stand_in, [])[:6],
            }
            for stand_in in sorted(
                stand_ins.values(), key=lambda s: (s.split(".")[0], int(s.rsplit("_", 1)[1]))
            )
        ],
        "scene": shared,
        "pictures": pictures,
        "left_out": left_out,
    }


def read_shared(raw: bytes) -> dict[str, Any]:
    """The document in a file somebody chose, checked for shape."""
    if len(raw) > MAX_BYTES:
        raise ShareError("That file is larger than 12 MB.")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ShareError("That file is not a shared control panel.") from None
    if not isinstance(doc, dict) or FORMAT_KEY not in doc:
        if isinstance(doc, dict) and "tesserae_bundle" in doc:
            raise ShareError("That file holds dashboards. Import it from the Dashboards page.")
        raise ShareError("That file is not a shared control panel.")
    if doc.get(FORMAT_KEY) != FORMAT_VERSION:
        raise ShareError(
            "That control panel was shared by a newer Tesserae. Update this one to use it."
        )
    if not isinstance(doc.get("scene"), dict):
        raise ShareError("That file has no control panel in it.")
    things = doc.get("things")
    doc["things"] = [
        {
            "id": t["id"],
            "domain": t["id"].split(".", 1)[0],
            "used_for": [str(u)[:40] for u in t.get("used_for") or [] if isinstance(u, str)][:6],
        }
        for t in (things if isinstance(things, list) else [])
        if isinstance(t, dict) and isinstance(t.get("id"), str) and _STAND_IN.match(t["id"])
    ]
    pictures = doc.get("pictures")
    doc["pictures"] = {
        str(k): v
        for k, v in (pictures if isinstance(pictures, dict) else {}).items()
        if isinstance(v, str)
    }
    doc["name"] = str(doc.get("name") or "").strip()[:60] or "Shared panel"
    return doc


def describe(
    doc: dict[str, Any], *, glass: tuple[int, int, int], plugin_registry: Any = None
) -> dict[str, Any]:
    """What the person is told before anything is saved: what it was made
    for, what it needs of them, and what will not come with it."""
    glass_said = doc.get("glass")
    made: dict[str, Any] = glass_said if isinstance(glass_said, dict) else {}
    kinds = {0: "lit screen", 1: "paper screen", 2: "paper screen", 3: "colour paper screen"}
    made_for = ""
    fits = True
    if made.get("w") and made.get("h"):
        fits = (made.get("w"), made.get("h")) == (glass[0], glass[1])
        made_for = f"{made['w']} × {made['h']} {kinds.get(int(made.get('kind') or 0), 'screen')}"
    widgets = sorted({str(s["widget"]) for s in _widget_sources(doc["scene"])})
    missing = [w for w in widgets if plugin_registry is not None and plugin_registry.get(w) is None]
    left_said = doc.get("left_out")
    left_out: list[Any] = left_said if isinstance(left_said, list) else []
    return {
        "name": doc["name"],
        "made_for": made_for,
        "fits": fits,
        "this_screen": f"{glass[0]} × {glass[1]}",
        "things": doc["things"],
        "pictures": len(doc["pictures"]),
        "left_out": len(left_out),
        "widgets_missing": missing,
        "dashboards": _dashboards(doc["scene"]),
    }


def connect(doc: dict[str, Any], picks: dict[str, Any]) -> dict[str, Any]:
    """The scene with each stand-in the person answered for replaced by their
    own thing. One left unanswered stays a stand-in: its tile shows nothing
    and does nothing until it is given a thing in the editor."""
    known = {t["id"] for t in doc["things"]}
    chosen = {
        stand_in: entity
        for stand_in, entity in picks.items()
        if stand_in in known
        and isinstance(entity, str)
        and _ENTITY.match(entity)
        and stand_in.partition(".")[0] == entity.partition(".")[0]
    }
    return _walk_scene(
        copy.deepcopy(doc["scene"]), lambda entity_id, _where: chosen.get(entity_id, entity_id)
    )


def pictures_of(doc: dict[str, Any]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for name, encoded in doc["pictures"].items():
        try:
            out[name] = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            continue
    return out
