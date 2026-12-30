"""Read-only widget faces. Expand to ordinary scene nodes and widget sources."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app import native_lint
from app.native_scene_keys import ACTION_FIELDS, VALUE_KEY_FIELDS

# Leave space for a key and the event envelope on a 4 KiB reader.
MAX_BYTES = 3584
NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,23}")
COLOURS = {"accent", "color", "fill", "fill_to", "border", "shadow", "glow", "track", "knob"}
FORBIDDEN = {*ACTION_FIELDS, "id", "do", "put", "opens", "hold", "guard", "entity", "live", "keys"}


SETTING_TYPES = {
    "string",
    "textarea",
    "location_search",
    "select",
    "boolean",
    "number",
    "slider",
    "color",
    "multiselect",
}
SETTING_KEYS = {"name", "type", "label", "placeholder", "default", "min", "max", "step", "choices"}


def _settings(
    widget: str, block: dict[str, Any], options: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Only copy public controls. Face options travel with the saved scene."""
    by_name = {o["name"]: o for o in options}
    fixed = block.get("options", {})
    if any(by_name.get(k, {}).get("secret") for k in fixed):
        raise ValueError("native options cannot contain secrets")
    # The closed 0.586 schema permits extension data only under options.
    declared = block.get("settings", fixed.get("_face_settings"))
    if declared is None and widget == "overhead_cluster" and "location" in by_name:
        # The original 0.16 face shipped before it could ask for a place.
        declared = {
            k: k == "location"
            for k in ("location", "radius_km", "order", "include_ground", "empty_sky", "period")
            if k in by_name
        }
    if declared is None:
        declared = {}
    if not isinstance(declared, dict) or not all(type(v) is bool for v in declared.values()):
        raise ValueError("native settings must map option names to required flags")
    settings = []
    for name, required in {**dict.fromkeys(block.get("ask", []), False), **declared}.items():
        opt = by_name.get(name)
        if (
            not opt
            or opt.get("secret")
            or not opt.get("label")
            or opt.get("type") not in SETTING_TYPES
            or name in ("__proto__", "constructor", "prototype", "_face_settings")
        ):
            raise ValueError(f"{name} is not a supported public option")
        if opt["type"] in ("select", "multiselect") and not opt.get("choices"):
            raise ValueError(f"{name} needs choices")
        settings.append(
            {**{k: v for k, v in opt.items() if k in SETTING_KEYS}, "required": required}
        )
    return settings


def _sources(widget: str, block: dict[str, Any]) -> dict[str, Any]:
    sources: dict[str, Any] = {}
    fixed = {k: v for k, v in block.get("options", {}).items() if k != "_face_settings"}
    total = 0
    for name, spec in block["fields"].items():
        if not NAME.fullmatch(name) or not spec["field"].strip():
            raise ValueError(f"bad native field {name}")
        common = {"widget": widget, "options": fixed}
        every = block.get("every", 300)
        if spec.get("picture"):
            if set(spec) - {"field", "picture", "over"}:
                raise ValueError(f"{name}: a picture takes only field, picture and over")
            sources[name] = {
                "picture": {
                    **common,
                    "field": spec["field"],
                    "native_every": every,
                    **({"over": spec["over"]} if "over" in spec else {}),
                },
                "every": every,
            }
            total += 16
            continue
        if "over" in spec:
            raise ValueError(f"{name}: only a picture takes over")
        rows = spec.get("rows", {})
        if rows and spec.get("count"):
            raise ValueError(f"{name}: choose count or rows")
        if any(not NAME.fullmatch(col) for col in rows):
            raise ValueError(f"{name}: bad row name")
        budget = spec.get("bytes", 128)
        total += budget
        sources[name] = {
            **common,
            "every": every,
            "native_bytes": budget,
            **{k: v for k, v in spec.items() if k in ("field", "convert", "rows", "count")},
        }
    if total > MAX_BYTES:
        raise ValueError(f"native fields need {total} bytes, limit is {MAX_BYTES}")
    return sources


def _wire(root: dict[str, Any], sources: dict[str, Any]) -> dict[str, Any]:
    """Check even item paths, which ordinary lint cannot know. Reserve a
    prefix so the editor can copy the result like any other tile."""
    used: dict[str, Any] = {}

    def name(path: str, row: dict[str, Any] | None, image: bool = False) -> str:
        if not isinstance(path, str):
            raise ValueError("expected a field name")
        if path.startswith("$.") and row and path[2:] in row and not image:
            return path
        key, *tail = path.split(".")
        source = sources.get(key)
        if not source or image != ("picture" in source):
            raise ValueError(f"undeclared or wrong kind of field {path}")
        if tail and not (
            len(tail) == 2 and tail[0].isdigit() and tail[1] in source.get("rows", {})
        ):
            raise ValueError(f"undeclared row field {path}")
        used["face_nw_" + key] = source
        return "face_nw_" + path

    def visit(obj: Any, row: dict[str, Any] | None = None) -> None:
        if isinstance(obj, list):
            for part in obj:
                visit(part, row)
            return
        if not isinstance(obj, dict):
            return
        kind = obj.get("type", "")
        if kind in ("entry", "timer", "picker", "actions") or FORBIDDEN.intersection(obj):
            raise ValueError("a native face can only display data")
        reads = VALUE_KEY_FIELDS["*"] + VALUE_KEY_FIELDS.get(kind, ()) + ("speed_key",)
        item = None
        if kind == "each":
            item = sources.get(obj.get("bind", ""), {}).get("rows")
            if not item:
                raise ValueError("each needs a field with rows")
            place = obj.get("place")
            if place is not None:
                axes = ("bearing", "distance", "range") if "bearing" in place else ("x", "y")
                for axis in (*axes, "by"):
                    if axis == "by" and axis not in place:
                        continue
                    values = place.get(axis)
                    for value in values if isinstance(values, list) and axis != "by" else [values]:
                        if axis != "by" and type(value) in (float, int):
                            continue
                        if (
                            not isinstance(value, str)
                            or not value.startswith("$.")
                            or value[2:] not in item
                        ):
                            raise ValueError(f"undeclared place field {value}")
        if kind == "image" and "bind" in obj:
            over = sources.get(obj["bind"], {}).get("picture", {}).get("over")
            if over:
                obj["cutout"] = over
        for field, value in obj.items():
            if field in reads:
                obj[field] = name(
                    value, row, (kind == "image" and field == "bind") or field == "art"
                )
            elif field in COLOURS and isinstance(value, str) and value.startswith("@"):
                obj[field] = "@" + name(value[1:], row)
            else:
                visit(value, item if field in ("item", "following", "layouts") else row)

    visit(root)
    root["id"] = "face"
    return used


def load(
    folder: Path,
    widget: str,
    block: dict[str, Any],
    cell_options: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The manifest schema checks the shape. Only read JSON within this plugin."""
    if "data:image" in json.dumps(block).lower():
        raise ValueError("use a picture source")
    public = {
        opt["name"]: opt["label"]
        for opt in cell_options or []
        if opt.get("type") == "string" and not opt.get("secret") and opt.get("label")
    }
    ask = {}
    for key in block.get("ask", []):
        if key not in public:
            raise ValueError(f"{key} is not a public text option")
        ask[key] = public[key]
    settings = _settings(widget, block, cell_options or [])
    sources = _sources(widget, block)
    faces = []
    for face in block["faces"]:
        path = (folder / face["file"]).resolve()
        if (
            not path.is_relative_to(folder.resolve())
            or not path.is_file()
            or path.suffix != ".json"
            or path.stat().st_size > 65536
        ):
            raise ValueError("expected a local JSON face up to 64 KiB")
        raw = path.read_text(encoding="utf-8")
        root = json.loads(raw)
        if not isinstance(root, dict) or root.get("type") != "box":
            raise ValueError("a face starts with a box")
        if "data:image" in json.dumps(root).lower():
            raise ValueError("use a picture source")
        scene = {"pages": [{"id": "face", "root": root}], "sources": sources}
        warnings = native_lint.scene_warnings(scene)
        if warnings:
            raise ValueError(warnings[0])
        used = _wire(root, sources)
        faces.append({**face, "root": root, "sources": used, "ask": ask, "settings": settings})
    return faces


def library(widgets: list[Any], *, summary: bool = False) -> list[dict[str, Any]]:
    return [
        {
            "widget": w.id,
            "name": w.name,
            **{k: v for k, v in f.items() if not summary or k not in ("root", "sources")},
        }
        for w in widgets
        for f in w.native_faces
    ]
