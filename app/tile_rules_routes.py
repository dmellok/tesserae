"""JSON routes for a grid tile's "show when" rules (app.tile_rules).

``GET  /pages/<page_id>/cells/<cell_id>/rules``   the cell's rules, its
    alternative, and what the rules say right now.
``POST /pages/<page_id>/cells/<cell_id>/rules``   replace them. Body:
    ``{"show_when": {"match": "all"|"any", "rules": [...]} | null,
       "otherwise": {"plugin": "...", "options": {...}} | null}``.
    A missing key keeps what is stored; null (or no rules) clears it.
``GET  /pages/rules/choices.json``  the displays a device rule can name and
    the widgets an "otherwise" can show, each with its simple options.

Home Assistant entities for the picker come from the existing
``GET /api/conditions/ha-entities``. Auth and CSRF are the app-wide gates
every /pages route goes through.

mypy --strict applies, see pyproject.toml.
"""

from __future__ import annotations

from typing import Any

from flask import Blueprint, Flask, abort, current_app, jsonify, request
from flask.wrappers import Response
from pydantic import ValidationError

from app import tile_rules
from app.state.page_store import Cell, Page, PageStore
from app.state.tile_rules import MAX_RULES, RULE_KINDS, ShowWhen, TileContent

bp = Blueprint("tile_rules", __name__, url_prefix="/pages")

# Option types the rules panel can edit for an "otherwise" widget. Anything
# else keeps the widget's default.
_SIMPLE_TYPES = frozenset({"select", "boolean", "string", "number", "slider"})


def _store() -> PageStore:
    return current_app.config["PAGE_STORE"]  # type: ignore[no-any-return]


def _registry() -> Any:
    return current_app.config.get("PLUGIN_REGISTRY")


def _devices() -> list[dict[str, str]]:
    registry = current_app.config.get("DEVICE_REGISTRY")
    if registry is None:
        return []
    out = [
        {"id": dev.id, "name": dev.name}
        for dev in registry.devices.values()
        if dev.kind_of is not None
    ]
    out.sort(key=lambda d: d["name"].lower())
    return out


def _simple_options(plugin: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for spec in plugin.manifest.get("cell_options", []) or []:
        if not isinstance(spec, dict) or spec.get("secret") or spec.get("advanced"):
            continue
        kind = spec.get("type")
        if kind not in _SIMPLE_TYPES:
            continue
        if kind == "select" and not isinstance(spec.get("choices"), list):
            continue  # choices from a provider: keep the default
        entry: dict[str, Any] = {
            "name": str(spec.get("name")),
            "type": "number" if kind == "slider" else kind,
            "label": str(spec.get("label") or spec.get("name")),
            "default": spec.get("default"),
        }
        for key in ("min", "max", "step", "unit", "placeholder"):
            if key in spec:
                entry[key] = spec[key]
        if kind == "select":
            entry["choices"] = [
                {"value": c.get("value"), "label": str(c.get("label") or c.get("value"))}
                for c in spec["choices"]
                if isinstance(c, dict)
            ]
        out.append(entry)
    return out


def _widgets() -> list[dict[str, Any]]:
    registry = _registry()
    if registry is None:
        return []
    rows = [
        {
            "id": p.id,
            "name": str(p.manifest.get("name") or p.id),
            "icon": str(p.manifest.get("icon") or ""),
            "options": _simple_options(p),
        }
        for p in registry.widgets()
    ]
    rows.sort(key=lambda r: r["name"].lower())
    return rows


def _find(page_id: str, cell_id: str) -> tuple[Page, Cell]:
    page = _store().get(page_id)
    if page is None:
        abort(404)
    cell = next((c for c in page.cells if c.id == cell_id), None)
    if cell is None:
        abort(404)
    return page, cell


def _now_state(page: Page, cell: Cell) -> dict[str, Any]:
    """What the rules say right now, for the page's first display."""
    if cell.show_when is None:
        return {"state": "always", "rules": []}
    device_id = page.device_ids[0] if page.device_ids else ""
    ctx = tile_rules.context_from_app(current_app._get_current_object(), device_id)  # type: ignore[attr-defined]
    results = [tile_rules.rule_passes(r, ctx) for r in cell.show_when.rules]
    passed = tile_rules.show_when_passes(cell.show_when, ctx)
    state = "shown" if passed else ("otherwise" if cell.otherwise else "hidden")
    return {"state": state, "rules": results, "device_id": device_id}


def _payload(page: Page, cell: Cell) -> dict[str, Any]:
    return {
        "ok": True,
        "page_id": page.id,
        "cell_id": cell.id,
        "status_bar": page.status_bar_cell_id == cell.id,
        "show_when": cell.show_when.model_dump(mode="json") if cell.show_when else None,
        "otherwise": cell.otherwise.model_dump(mode="json") if cell.otherwise else None,
        "now": _now_state(page, cell),
    }


def _error(message: str, details: list[dict[str, Any]] | None = None) -> tuple[Response, int]:
    return jsonify({"ok": False, "message": message, "errors": details or []}), 400


def validate_show_when(
    raw: Any, known_devices: set[str]
) -> tuple[ShowWhen | None, list[dict[str, Any]]]:
    """The strict check the API applies. Returns the parsed rules (None for
    "always") and a list of ``{index, message}`` problems."""
    if raw is None:
        return None, []
    if not isinstance(raw, dict):
        return None, [{"index": None, "message": "show_when must be an object or null"}]
    match = raw.get("match", "all")
    if match not in ("all", "any"):
        return None, [{"index": None, "message": "match must be 'all' or 'any'"}]
    rules = raw.get("rules")
    if rules is None:
        rules = []
    if not isinstance(rules, list):
        return None, [{"index": None, "message": "rules must be a list"}]
    if len(rules) > MAX_RULES:
        return None, [{"index": None, "message": f"at most {MAX_RULES} rules on one tile"}]
    errors: list[dict[str, Any]] = []
    parsed: list[Any] = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or rule.get("kind") not in RULE_KINDS:
            errors.append(
                {"index": index, "message": "unknown rule kind; use entity, time, days or device"}
            )
            continue
        try:
            one = ShowWhen.model_validate({"rules": [rule]}).rules[0]
        except ValidationError as err:
            first = err.errors()[0]
            msg = str(first.get("msg") or "invalid rule").removeprefix("Value error, ")
            errors.append({"index": index, "message": msg})
            continue
        if one.kind == "device":
            unknown = [d for d in one.device_ids if d not in known_devices]
            if unknown:
                errors.append(
                    {"index": index, "message": f"no display with id {', '.join(unknown)}"}
                )
                continue
        parsed.append(one)
    if errors:
        return None, errors
    if not parsed:
        return None, []
    return ShowWhen(match=match, rules=parsed), []


def _coerce_option(spec: dict[str, Any], value: Any) -> Any:
    kind = spec.get("type")
    if kind == "boolean":
        return value in (True, "true", "1", "on", 1)
    if kind in ("number", "slider"):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return spec.get("default")
        return int(number) if number.is_integer() else number
    if kind == "select":
        allowed = {c.get("value") for c in spec.get("choices") or [] if isinstance(c, dict)}
        return value if value in allowed else spec.get("default")
    return "" if value is None else str(value)[:2000]


def validate_otherwise(raw: Any) -> tuple[TileContent | None, str]:
    if raw is None:
        return None, ""
    if not isinstance(raw, dict):
        return None, "otherwise must be an object or null"
    plugin_id = str(raw.get("plugin") or "").strip()
    if not plugin_id:
        return None, ""
    registry = _registry()
    plugin = registry.get(plugin_id) if registry is not None else None
    if plugin is None or plugin.kind != "widget":
        return None, f"no widget called {plugin_id}"
    raw_options = raw.get("options")
    given: dict[str, Any] = raw_options if isinstance(raw_options, dict) else {}
    specs = {
        str(s.get("name")): s
        for s in plugin.manifest.get("cell_options", []) or []
        if isinstance(s, dict) and s.get("name")
    }
    options = dict(plugin.cell_option_defaults())
    for name, value in given.items():
        if name in specs and not specs[name].get("secret"):
            options[name] = _coerce_option(specs[name], value)
    try:
        content = TileContent(
            plugin=plugin_id,
            options=options,
            theme=raw.get("theme") or None,
            style=raw.get("style") or None,
            font=raw.get("font") or None,
            zoom=raw.get("zoom", 1.0) or 1.0,
        )
    except ValidationError as err:
        return None, str(err.errors()[0].get("msg") or "invalid otherwise")
    return content, ""


@bp.get("/rules/choices.json")
def rule_choices() -> Response:
    return jsonify({"devices": _devices(), "widgets": _widgets()})


@bp.get("/<page_id>/cells/<cell_id>/rules")
def get_rules(page_id: str, cell_id: str) -> Response:
    page, cell = _find(page_id, cell_id)
    return jsonify(_payload(page, cell))


@bp.post("/<page_id>/cells/<cell_id>/rules")
def set_rules(page_id: str, cell_id: str) -> Response | tuple[Response, int]:
    page, cell = _find(page_id, cell_id)
    if page.layout_kind != "grid":
        return _error("Rules are for grid dashboards.")
    if page.status_bar_cell_id == cell.id:
        return _error("The status bar can't have rules.")
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error("Send a JSON object.")
    update: dict[str, Any] = {}
    if "show_when" in body:
        known = {d["id"] for d in _devices()}
        show_when, errors = validate_show_when(body["show_when"], known)
        if errors:
            return _error("Some rules can't be used.", errors)
        update["show_when"] = show_when
    if "otherwise" in body:
        otherwise, problem = validate_otherwise(body["otherwise"])
        if problem:
            return _error(problem)
        update["otherwise"] = otherwise
    if not update:
        return jsonify(_payload(page, cell))
    new_cell = cell.model_copy(update=update)
    new_cells = [new_cell if c.id == cell.id else c for c in page.cells]
    _store().save(page.model_copy(update={"cells": new_cells}))
    current_app.config.get("PREVIEW_CACHE", {}).pop(page_id, None)
    saved = _store().get(page_id) or page
    saved_cell = next((c for c in saved.cells if c.id == cell.id), new_cell)
    return jsonify({**_payload(saved, saved_cell), "message": "Rules saved."})


def register(app: Flask) -> None:
    app.register_blueprint(bp)
