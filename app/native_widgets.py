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


def _sources(widget: str, block: dict[str, Any]) -> dict[str, Any]:
    sources: dict[str, Any] = {}
    total = 0
    for name, spec in block["fields"].items():
        if not NAME.fullmatch(name) or not spec["field"].strip():
            raise ValueError(f"bad native field {name}")
        common = {"widget": widget, "options": block.get("options", {})}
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
        faces.append({**face, "root": root, "sources": used, "ask": ask})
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
