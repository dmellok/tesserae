"""Native screens: what a touch does, worked out for the person.

Two things live here. ``sheet`` builds the page a tile opens when a finger
stays on it: a lamp's brightness, colour and warmth, a blind's position, a
thermostat's modes. Which controls it has follows from what Home Assistant
says the entity can do, so nobody composes it by hand. ``touch_map`` reads a
scene and says, node by node, what a tap and a hold do,
for the editor's list.

Nothing here talks to Home Assistant: a state comes in, scene parts go out.
"""

from __future__ import annotations

from typing import Any

# Colour modes that mean a lamp takes a hue.
_HUE_MODES = {"hs", "rgb", "xy", "rgbw", "rgbww"}

# Paper cannot show a strip of hues, so it offers colours by name.
_NAMED_HUES: list[tuple[str, list[int]]] = [
    ("Red", [0, 100]),
    ("Amber", [35, 100]),
    ("Green", [120, 100]),
    ("Blue", [225, 100]),
    ("Violet", [280, 90]),
    ("Pink", [330, 70]),
]

_SUFFIX = "_more"


def sheet_id(node_id: str) -> str:
    """The id of the page a node's hold opens, and the prefix of its keys."""
    return f"{node_id}{_SUFFIX}"


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class _Sheet:
    """A page being put together: its cards, and the sources, actions and
    first values they need."""

    def __init__(self, node_id: str, entity_id: str) -> None:
        self.prefix = sheet_id(node_id)
        self.entity_id = entity_id
        self.cards: list[dict[str, Any]] = []
        self.sources: dict[str, Any] = {}
        self.actions: dict[str, Any] = {}
        self.data: dict[str, Any] = {}
        self.says: list[str] = []

    def key(self, name: str, first: Any, source: dict[str, Any] | None = None) -> str:
        key = f"{self.prefix}_{name}"
        self.data[key] = first
        if source is not None:
            self.sources[key] = source
        return key

    def ha(self, name: str, first: Any, **spec: Any) -> str:
        return self.key(name, first, {"ha": self.entity_id, **spec})

    def action(self, name: str, service: str, **spec: Any) -> str:
        action = f"{self.prefix}.{name}"
        self.actions[action] = {"ha": service, "entity_id": self.entity_id, **spec}
        return action

    def add(self, card: dict[str, Any], says: str | None = None) -> None:
        self.cards.append(card)
        if says:
            self.says.append(says)


def _chips(
    s: _Sheet,
    attrs: dict[str, Any],
    *,
    label: str,
    icon: str,
    name: str,
    options_attribute: str,
    current_attribute: str | None,
    service: str,
    value_key: str,
    says: str,
) -> None:
    options = attrs.get(options_attribute)
    if not isinstance(options, list) or len(options) < 2:
        return
    current = attrs.get(current_attribute) if current_attribute else None
    s.add(
        {
            "type": "chips",
            "label": label,
            "icon": icon,
            "bind": s.ha(
                name,
                current if current is not None else options[0],
                **({"attribute": current_attribute} if current_attribute else {}),
            ),
            "options_bind": s.ha(f"{name}_options", options, attribute=options_attribute),
            "action": s.action(name, service, value_key=value_key),
        },
        says,
    )


def capabilities(attrs: dict[str, Any]) -> dict[str, Any]:
    """The small subset of state attributes used to design a control."""
    modes = {str(m) for m in attrs.get("supported_color_modes") or []}
    result = {
        k: attrs[k]
        for k in (
            "min",
            "max",
            "step",
            "min_temp",
            "max_temp",
            "target_temp_step",
            "min_humidity",
            "max_humidity",
            "supported_features",
        )
        if type(attrs.get(k)) in (int, float)
    }
    result["dimmable"] = bool(modes - {"onoff", "unknown"}) or (
        not modes and attrs.get("brightness") is not None
    )
    result["has_percentage"] = "percentage" in attrs
    result["has_presets"] = bool(attrs.get("preset_modes"))
    result["has_position"] = "current_position" in attrs
    return result


def _light(s: _Sheet, state: dict[str, Any], ink: bool) -> None:
    attrs = state.get("attributes") or {}
    modes = {str(m) for m in attrs.get("supported_color_modes") or []}
    dims = capabilities(attrs)["dimmable"]
    card: dict[str, Any] = {
        "type": "light",
        "label": "Brightness" if dims else "Power",
        "icon": "lightbulb",
        "bind": s.ha("on", state.get("state") == "on"),
        "action": s.action("tap", "light.toggle", on="light.turn_on", off="light.turn_off"),
    }
    if dims:
        card["level"] = s.ha(
            "level",
            round(float(attrs.get("brightness") or 0) * 100 / 255),
            attribute="brightness",
            percent_of=255,
        )
        card["action_level"] = s.action("level", "light.turn_on", value_key="brightness_pct")
    s.add(card, "brightness" if dims else None)

    if modes & _HUE_MODES:
        set_hue = s.action("hue", "light.turn_on", value_key="hs_color")
        if ink:
            # Three to a row: six side by side do not fit their names.
            controls: list[dict[str, Any]] = [
                {
                    "type": "segments",
                    "action": set_hue,
                    "size": 48,
                    "options": [
                        {"label": name, "value": hs} for name, hs in _NAMED_HUES[at : at + 3]
                    ],
                }
                for at in (0, 3)
            ]
        else:
            controls = [
                {
                    "type": "hue",
                    "bind": s.ha("hue", attrs.get("hs_color") or [30, 100], attribute="hs_color"),
                    "action": set_hue,
                }
            ]
        s.add(
            {
                "type": "card",
                "label": "Colour",
                "icon": "lightbulb-filament",
                "align": "center",
                "children": controls,
            },
            "colour",
        )

    if "color_temp" in modes:
        low = float(attrs.get("min_color_temp_kelvin") or 2000)
        high = float(attrs.get("max_color_temp_kelvin") or 6500)
        set_warmth = s.action("warmth", "light.turn_on", value_key="color_temp_kelvin")
        control: dict[str, Any]
        if ink:
            control = {
                "type": "segments",
                "action": set_warmth,
                "options": [
                    {"label": "Warm", "value": int(_clamp(2700, low, high))},
                    {"label": "Neutral", "value": int(_clamp(4000, low, high))},
                    {"label": "Cool", "value": int(_clamp(6000, low, high))},
                ],
            }
        else:
            control = {
                "type": "hue",
                "kind": "warmth",
                "min": low,
                "max": high,
                "bind": s.ha(
                    "warmth",
                    attrs.get("color_temp_kelvin") or int((low + high) / 2),
                    attribute="color_temp_kelvin",
                ),
                "action": set_warmth,
            }
        s.add(
            {
                "type": "card",
                "label": "Warmth",
                "icon": "sun-horizon",
                "align": "center",
                "children": [control],
            },
            "warmth",
        )

    _chips(
        s,
        attrs,
        label="Effect",
        icon="star",
        name="effect",
        options_attribute="effect_list",
        current_attribute="effect",
        service="light.turn_on",
        value_key="effect",
        says="effect",
    )


def _cover(s: _Sheet, state: dict[str, Any], ink: bool) -> None:
    attrs = state.get("attributes") or {}
    s.add(
        {
            "type": "actions",
            "label": str(attrs.get("friendly_name") or s.entity_id),
            "icon": "sliders",
            "bind": s.ha("state", state.get("state") or "closed"),
            "keys": [
                {"icon": "arrow-up", "action": s.action("open", "cover.open_cover")},
                {"icon": "pause", "action": s.action("stop", "cover.stop_cover")},
                {"icon": "arrow-down", "action": s.action("close", "cover.close_cover")},
            ],
        },
        "open, stop and close",
    )
    if attrs.get("current_position") is not None:
        s.add(
            {
                "type": "slider",
                "label": "Position",
                "icon": "sliders",
                "unit": "%",
                "min": 0,
                "max": 100,
                "step": 5,
                "bind": s.ha(
                    "position", attrs.get("current_position"), attribute="current_position"
                ),
                "action": s.action("position", "cover.set_cover_position", value_key="position"),
            },
            "position",
        )
    if attrs.get("current_tilt_position") is not None:
        s.add(
            {
                "type": "slider",
                "label": "Tilt",
                "icon": "sliders",
                "unit": "%",
                "min": 0,
                "max": 100,
                "step": 5,
                "bind": s.ha(
                    "tilt", attrs.get("current_tilt_position"), attribute="current_tilt_position"
                ),
                "action": s.action(
                    "tilt", "cover.set_cover_tilt_position", value_key="tilt_position"
                ),
            },
            "tilt",
        )


def _climate(s: _Sheet, state: dict[str, Any], ink: bool) -> None:
    attrs = state.get("attributes") or {}
    s.add(
        {
            "type": "climate",
            "label": str(attrs.get("friendly_name") or s.entity_id),
            "icon": "thermometer",
            "unit": "°",
            "step": float(attrs.get("target_temp_step") or 0.5),
            "min": float(attrs.get("min_temp") or 7),
            "max": float(attrs.get("max_temp") or 35),
            "bind": s.ha(
                "now", attrs.get("current_temperature") or 20, attribute="current_temperature"
            ),
            "target": s.ha("target", attrs.get("temperature") or 20, attribute="temperature"),
            "action": s.action("target", "climate.set_temperature", value_key="temperature"),
        },
        "setpoint",
    )
    modes = attrs.get("hvac_modes")
    if isinstance(modes, list) and len(modes) > 1:
        s.add(
            {
                "type": "chips",
                "label": "Mode",
                "icon": "power",
                "bind": s.ha("mode", state.get("state") or modes[0]),
                "options_bind": s.ha("mode_options", modes, attribute="hvac_modes"),
                "action": s.action("mode", "climate.set_hvac_mode", value_key="hvac_mode"),
            },
            "mode",
        )
    _chips(
        s,
        attrs,
        label="Fan",
        icon="fan",
        name="fan",
        options_attribute="fan_modes",
        current_attribute="fan_mode",
        service="climate.set_fan_mode",
        value_key="fan_mode",
        says="fan",
    )
    _chips(
        s,
        attrs,
        label="Preset",
        icon="star",
        name="preset",
        options_attribute="preset_modes",
        current_attribute="preset_mode",
        service="climate.set_preset_mode",
        value_key="preset_mode",
        says="preset",
    )


def _fan(s: _Sheet, state: dict[str, Any], ink: bool) -> None:
    attrs = state.get("attributes") or {}
    card: dict[str, Any] = {
        "type": "light",
        "label": str(attrs.get("friendly_name") or s.entity_id),
        "icon": "fan",
        "bind": s.ha("on", state.get("state") == "on"),
        "action": s.action("tap", "fan.toggle", on="fan.turn_on", off="fan.turn_off"),
    }
    if attrs.get("percentage") is not None:
        card["level"] = s.ha("level", attrs.get("percentage") or 0, attribute="percentage")
        card["action_level"] = s.action("level", "fan.set_percentage", value_key="percentage")
    s.add(card, "speed" if "level" in card else None)
    _chips(
        s,
        attrs,
        label="Preset",
        icon="star",
        name="preset",
        options_attribute="preset_modes",
        current_attribute="preset_mode",
        service="fan.set_preset_mode",
        value_key="preset_mode",
        says="preset",
    )


def _media(s: _Sheet, state: dict[str, Any], ink: bool) -> None:
    attrs = state.get("attributes") or {}
    # The cover is a picture, named by a key that holds no value of its own.
    art = f"{s.prefix}_art"
    s.sources[art] = {"picture": {"ha": s.entity_id}}
    s.add(
        {
            "type": "media",
            "label": str(attrs.get("friendly_name") or s.entity_id),
            "icon": "music-notes",
            "bind": s.ha("state", state.get("state") or "idle"),
            "title": s.ha("title", attrs.get("media_title") or "", attribute="media_title"),
            "artist": s.ha("artist", attrs.get("media_artist") or "", attribute="media_artist"),
            "art": art,
            "action": s.action("tap", "media_player.media_play_pause"),
            "action_next": s.action("next", "media_player.media_next_track"),
            "action_previous": s.action("previous", "media_player.media_previous_track"),
        }
    )
    if attrs.get("volume_level") is not None:
        s.add(
            {
                "type": "slider",
                "label": "Volume",
                "icon": "speaker-high",
                "unit": "%",
                "min": 0,
                "max": 100,
                "step": 2,
                "bind": s.ha(
                    "volume",
                    round(float(attrs.get("volume_level") or 0) * 100),
                    attribute="volume_level",
                    percent_of=1,
                ),
                # Home Assistant takes a volume from 0 to 1.
                "action": s.action(
                    "volume", "media_player.volume_set", value_key="volume_level", scale=0.01
                ),
            },
            "volume",
        )
    _chips(
        s,
        attrs,
        label="Source",
        icon="speaker-high",
        name="source",
        options_attribute="source_list",
        current_attribute="source",
        service="media_player.select_source",
        value_key="source",
        says="source",
    )


def _humidifier(s: _Sheet, state: dict[str, Any], ink: bool) -> None:
    attrs = state.get("attributes") or {}
    s.add(
        {
            "type": "slider",
            "label": "Humidity",
            "icon": "drop",
            "unit": "%",
            "min": float(attrs.get("min_humidity") or 0),
            "max": float(attrs.get("max_humidity") or 100),
            "step": 5,
            "bind": s.ha("humidity", attrs.get("humidity") or 50, attribute="humidity"),
            "action": s.action("humidity", "humidifier.set_humidity", value_key="humidity"),
        },
        "target humidity",
    )
    _chips(
        s,
        attrs,
        label="Mode",
        icon="star",
        name="mode",
        options_attribute="available_modes",
        current_attribute="mode",
        service="humidifier.set_mode",
        value_key="mode",
        says="mode",
    )


def _history(s: _Sheet, state: dict[str, Any], ink: bool) -> None:
    attrs = state.get("attributes") or {}
    try:
        now = float(str(state.get("state")))
    except ValueError:
        return  # a word has no line to draw
    unit = str(attrs.get("unit_of_measurement") or "")
    domain = s.entity_id.partition(".")[0]
    if domain in ("number", "input_number") and "min" in attrs and "max" in attrs:
        s.add(
            {
                "type": "slider",
                "label": "Set value",
                "icon": "sliders",
                "unit": unit,
                "min": attrs["min"],
                "max": attrs["max"],
                "step": attrs.get("step") or 1,
                "bind": s.ha("target", now),
                "action": s.action("set", f"{domain}.set_value", value_key="value"),
            },
            "value",
        )
    for name, label, hours, points in (
        ("day", "Last 24 hours", 24, 48),
        ("week", "Last 7 days", 168, 56),
    ):
        s.add(
            {
                "type": "chart",
                "label": label,
                "icon": "chart-line",
                "unit": unit,
                "range": True,
                "bind": s.ha(f"{name}_now", now),
                "history": s.key(
                    f"{name}_history",
                    [now] * 8,
                    {"history": s.entity_id, "hours": hours, "points": points},
                ),
            }
        )
    s.says.append("a day and a week of history")


_BUILDERS = {
    "light": _light,
    "cover": _cover,
    "climate": _climate,
    "fan": _fan,
    "media_player": _media,
    "humidifier": _humidifier,
    "sensor": _history,
    "number": _history,
    "input_number": _history,
}


def sheet(
    state: dict[str, Any],
    node_id: str,
    *,
    landscape: bool = True,
    ink: bool = False,
    related: tuple[dict[str, Any], ...] = (),
) -> dict[str, Any] | None:
    """Build a device window, with a read-only fallback for unfamiliar entities."""
    entity_id = str(state.get("entity_id") or "")
    if not entity_id or "." not in entity_id:
        return None
    # No guessed services for a missing entity. A later successful discovery
    # can replace the read-only window with the real controls.
    domain = (
        entity_id.split(".", 1)[0]
        if state.get("state") not in (None, "unavailable", "unknown")
        else ""
    )
    s = _Sheet(node_id, entity_id)
    builder = _BUILDERS.get(domain)
    if builder:
        builder(s, state, ink)
    if not s.cards and domain in ("switch", "input_boolean"):
        s.add(
            {
                "type": "toggle",
                "label": "Power",
                "icon": "power",
                "bind": s.ha("power", False),
                "action": s.action(
                    "tap", f"{domain}.toggle", on=f"{domain}.turn_on", off=f"{domain}.turn_off"
                ),
            },
            "power",
        )
    if not s.cards and domain in ("select", "input_select"):
        _chips(
            s,
            state.get("attributes") or {},
            label="Choose",
            icon="list",
            name="option",
            options_attribute="options",
            current_attribute=None,
            service=f"{domain}.select_option",
            value_key="option",
            says="available choices",
        )
    if not s.cards and domain in ("scene", "script", "button", "input_button"):
        press = domain in ("button", "input_button")
        label = "Press" if press else "Activate" if domain == "scene" else "Run"
        s.add(
            {
                "type": "button",
                "label": label,
                "icon": "play",
                "guard": "confirm",
                "action": s.action("run", f"{domain}.press" if press else f"{domain}.turn_on"),
            },
            label.lower(),
        )
    if not s.cards:
        s.add(
            {
                "type": "state",
                "label": "Current state",
                "icon": {"lock": "lock", "alarm_control_panel": "shield-check"}.get(
                    entity_id.partition(".")[0], "info"
                ),
                "bind": s.ha("status", "unavailable", lock_status=True),
            },
            "current state",
        )
    if not s.says:
        s.says.append("power" if domain in ("light", "fan") else "controls")
    # Meter readings on a plug belong in its detail window. Related sources
    # are always read-only, including when importing an edited scene.
    for i, reading in enumerate(related[:2]):
        eid = reading.get("entity_id")
        if (
            len(s.cards) >= 4
            or not isinstance(eid, str)
            or not eid.startswith(("sensor.", "binary_sensor."))
        ):
            continue
        attrs = reading.get("attributes") or {}
        label = str(attrs.get("friendly_name") or eid)
        unit = attrs.get("unit_of_measurement")
        s.add(
            {
                "type": "value" if unit else "state",
                "label": label,
                **({"unit": str(unit)} if unit else {}),
                "icon": "info",
                "bind": s.key(f"related_{i}", "—", {"ha": eid, "lock_status": True}),
            },
            label,
        )
    if len(s.cards) == 1 and state.get("last_changed"):
        s.add(
            {
                "type": "state",
                "label": "Last changed",
                "icon": "clock",
                "bind": s.ha("changed", "—", elapsed=True),
            },
            "last change",
        )
    count = len(s.cards)
    cols = 2 if landscape and count > 1 else 1
    rows = (count + cols - 1) // cols
    children: list[dict[str, Any]] = []
    for index, card in enumerate(s.cards):
        placed = dict(card)
        # An odd one out takes the whole first row, so no cell stands empty.
        if cols == 2 and count % 2 == 1:
            placed["at"] = [0, 0] if index == 0 else [(index - 1) % 2, 1 + (index - 1) // 2]
            if index == 0:
                placed["span"] = [2, 1]
        else:
            placed["at"] = [index % cols, index // cols]
        children.append(placed)
    name = str((state.get("attributes") or {}).get("friendly_name") or entity_id)
    page = {
        "id": s.prefix,
        "title": name,
        "detail": True,
        "modal": True,
        "says": _sentence(s.says),  # for the map of touches; the renderer does not read it
        "root": {"type": "grid", "cols": cols, "rows": rows, "gap": 12, "children": children},
    }
    return {
        "page": page,
        "sources": s.sources,
        "actions": s.actions,
        "data": s.data,
        "hold": {"opens": s.prefix, "mark": True},
        "says": _sentence(s.says),
    }


def _sentence(parts: list[str]) -> str:
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return text[:1].upper() + text[1:]


# -- the map of touches ---------------------------------------------------------

_TAPS = {
    "toggle": "Switches it on or off",
    "light": "Switches it on or off",
    "button": "Presses it",
    "key": "Presses it",
    "media": "Plays or pauses",
    "climate": "The keys change the setpoint",
    "stepper": "The keys change the number",
    "slider": "Drag to set",
    "hue": "Drag to set",
    "dial": "Turn to set",
    "segments": "Picks one",
    "chips": "Picks one",
    "actions": "Each key does its own thing",
}


def _page_names(scene: dict[str, Any]) -> dict[str, str]:
    return {
        str(p.get("id")): str(p.get("title") or p.get("id"))
        for p in scene.get("pages") or []
        if isinstance(p, dict)
    }


def _does(spec: Any) -> str:
    """An action, as a person would say it."""
    if not isinstance(spec, dict):
        return "Nothing: the scene does not say what this action does"
    if "set" in spec:
        return f"Sets {spec['set']}"
    if "todo" in spec:
        return "Ticks the item"
    service = str(spec.get("ha") or "")
    entity = spec.get("entity_id")
    if spec.get("on") and spec.get("off"):
        return f"Switches {entity} on or off" if entity else "Switches on or off"
    words = service.split(".", 1)[-1].replace("_", " ")
    return f"{words.capitalize()}: {entity}" if entity else words.capitalize()


def _deed(deed: Any, scene: dict[str, Any], pages: dict[str, str]) -> str | None:
    if not isinstance(deed, dict):
        return None
    said: list[str] = []
    if deed.get("action"):
        said.append(_does((scene.get("actions") or {}).get(deed["action"])))
    if deed.get("opens"):
        # A page worked out here is named by what is on it, not by the tile again.
        about = next(
            (
                p.get("says")
                for p in scene.get("pages") or []
                if isinstance(p, dict) and p.get("id") == deed["opens"] and p.get("says")
            ),
            None,
        )
        said.append(
            f"Opens its controls: {str(about)[:1].lower()}{str(about)[1:]}"
            if about
            else f"Opens {pages.get(str(deed['opens']), deed['opens'])}"
        )
    if not said and deed.get("put"):
        said.append(f"Picks it as {deed['put']}")
    return ", then ".join(said) if said else None


def _tap(node: dict[str, Any], scene: dict[str, Any], pages: dict[str, str]) -> str | None:
    kind = str(node.get("type") or "")
    actions = scene.get("actions") or {}
    if node.get("hold") is True:
        return None  # its action waits for a long press
    said: str | None = None
    if kind == "box":
        if node.get("action"):
            said = (
                "Switches it on or off"
                if node.get("toggle")
                else _does(actions.get(node["action"]))
            )
    elif kind == "bar":
        said = "Drag to set" if node.get("action") else None
    elif kind == "list":
        said = "Ticks an item" if node.get("action") else None
    elif kind == "button":
        said = (
            _does(actions.get(node["action"]))
            if node.get("action")
            else "Turns to another page"
            if node.get("page") is not None
            else None
        )
    elif kind == "key":
        said = _does(actions.get(node["action"])) if node.get("action") else None
    elif kind in _TAPS:
        said = _TAPS[kind]
    if kind == "polygon" and node.get("action"):
        said = _does(actions.get(node["action"]))
    if said is None and node.get("do"):
        said = _done(node["do"])
    if node.get("opens"):
        opens = f"Opens {pages.get(str(node['opens']), node['opens'])}"
        said = f"{said}, then {opens.lower()}" if said else opens
    return said


def _done(do: Any) -> str | None:
    """What a node's ``do`` changes on the glass itself, in a few words."""
    said: list[str] = []
    for one in do if isinstance(do, list) else [do]:
        if not isinstance(one, dict) or not one.get("set"):
            continue
        key = one["set"]
        if "to" in one:
            said.append(f"Sets {key} to {one['to']}")
        elif "by" in one:
            said.append(f"Steps {key} by {one['by']}")
        elif "cycle" in one:
            said.append(f"Turns {key} to the next of {len(one['cycle'])}")
        else:
            said.append(f"Switches {key}")
    return ", ".join(said) if said else None


def _name(node: dict[str, Any]) -> str:
    for key in ("label", "text"):
        if isinstance(node.get(key), str) and node[key]:
            return str(node[key])
    for child in node.get("children") or []:
        if isinstance(child, dict) and isinstance(child.get("text"), str):
            return str(child["text"])
    for key in ("entity", "id", "icon"):
        if isinstance(node.get(key), str) and node[key]:
            return str(node[key])
    return str(node.get("type") or "node")


def touch_map(scene: dict[str, Any]) -> list[dict[str, Any]]:
    """Every node of a scene that answers a touch, and what each touch does.

    One row a node: ``{"page", "page_title", "path", "id", "name", "type",
    "entity", "tap", "hold"}``. Pages a
    hold opens are not walked themselves when they were built here: their
    controls are what the hold's words already say."""
    pages = _page_names(scene)
    rows: list[dict[str, Any]] = []

    def walk(node: Any, page: dict[str, Any], path: list[int]) -> None:
        if not isinstance(node, dict):
            return
        hold = node.get("hold")
        held: str | None
        if hold is True:
            held = _does((scene.get("actions") or {}).get(node.get("action")))
        else:
            held = _deed(hold, scene, pages)
        row = {
            "page": str(page.get("id")),
            "page_title": pages.get(str(page.get("id")), ""),
            "path": "/".join(str(i) for i in path),
            "id": node.get("id"),
            "name": _name(node),
            "type": node.get("type"),
            "entity": node.get("entity"),
            "tap": _tap(node, scene, pages),
            "hold": held,
        }
        if row["tap"] or row["hold"]:
            rows.append(row)
        for index, child in enumerate(node.get("children") or []):
            walk(child, page, [*path, index])
        if isinstance(node.get("item"), dict):
            walk(node["item"], page, [*path, 0])

    for page in scene.get("pages") or []:
        if not isinstance(page, dict) or str(page.get("id", "")).endswith(_SUFFIX):
            continue
        walk(page.get("root"), page, [])
    return rows


def _nodes(scene: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        found.append(node)
        for child in node.get("children") or []:
            walk(child)

    for page in scene.get("pages") or []:
        if isinstance(page, dict) and not str(page.get("id", "")).endswith(_SUFFIX):
            walk(page.get("root"))
    return found


def drop_sheet(scene: dict[str, Any], node_id: str) -> None:
    """Take a node's hold page out of a scene, with everything it owned."""
    prefix = sheet_id(node_id)
    scene["pages"] = [
        p for p in scene.get("pages") or [] if not (isinstance(p, dict) and p.get("id") == prefix)
    ]
    for part in ("sources", "actions", "data"):
        held = scene.get(part)
        if isinstance(held, dict):
            for key in [
                k for k in held if k == prefix or k.startswith((prefix + "_", prefix + "."))
            ]:
                del held[key]


def guard_lock_tiles(scene: dict[str, Any]) -> None:
    """Prepare legacy lock switches for the glass, leaving the saved scene alone.

    A toggle paints null as false ("Unlocked"). Only show the switch while
    there is a definite state. Otherwise the status card takes its place.
    """
    sources = scene.get("sources")
    if not isinstance(sources, dict):
        return
    for node in _nodes(scene):
        key = node.get("bind")
        source = sources.get(key) if isinstance(key, str) else None
        if not (
            node.get("type") == "toggle"
            and isinstance(source, dict)
            and source.get("on_state") == "locked"
            and str(source.get("ha")).startswith("lock.")
        ):
            continue
        ready, status = f"_ready_{key}", f"_status_{key}"
        sources[ready] = {
            "ha": source["ha"],
            "on_states": ["locked", "unlocked"],
            "lock_ready": True,
        }
        sources[status] = {"ha": source["ha"], "lock_status": True}
        data = scene.setdefault("data", {})
        data[ready], data[status] = False, "unavailable"
        switch = dict(node)
        label = node.get("label") or source["ha"]
        switch["guard"] = switch.get("guard") or {"title": f"Change {label}?"}
        wrapper: dict[str, Any] = {
            k: switch.pop(k)
            for k in (
                "id",
                "at",
                "span",
                "x",
                "y",
                "w",
                "h",
                "anchor",
                "while",
                "when",
                "unless",
                "is",
            )
            if k in switch
        }
        switch["while"] = ready
        fallback = {"type": "state", "bind": status, "label": label, "icon": "lock"}
        node.clear()
        node.update(wrapper, type="stack", settle=0, children=[switch, fallback])


def auto_map(
    scene: dict[str, Any],
    states: dict[str, dict[str, Any]],
    *,
    landscape: bool = True,
    ink: bool = False,
) -> list[str]:
    """Give every tile that names its entity the hold its kind deserves.

    A node qualifies when it carries ``"entity"`` and ``"id"`` and either has
    no ``hold`` or one this function made earlier (``"hold_auto": true``), so
    a hold someone chose by hand is never overwritten and ``"hold": false``
    opts a tile out. Pages made earlier are rebuilt, so a lamp that has since
    learned colours gets its strip. Returns the ids of the nodes it gave a
    page to. The scene is changed in place."""
    given: list[str] = []
    for node in _nodes(scene):
        node_id, entity_id = node.get("id"), node.get("entity")
        if not isinstance(node_id, str) or not isinstance(entity_id, str):
            continue
        if "hold" in node and not node.get("hold_auto"):
            continue
        state = states.get(entity_id)
        if state is None:
            if node.get("hold_auto"):
                continue  # Keep the previous controls if discovery is offline.
            state = {"entity_id": entity_id, "attributes": {"friendly_name": node.get("label")}}
        drop_sheet(scene, node_id)
        node.pop("hold", None)
        node.pop("hold_auto", None)
        links = node.get("related")
        readings = tuple(
            states.get(link["entity"], {"entity_id": link["entity"]})
            for link in (links[:2] if isinstance(links, list) else [])
            if isinstance(link, dict) and isinstance(link.get("entity"), str)
        )
        made = sheet(state, node_id, landscape=landscape, ink=ink, related=readings)
        if made is None:
            continue
        if isinstance(node.get("accent"), str):
            # The page a tile opens is in the tile's own colour, a lamp's included.
            made["page"]["root"]["accent"] = node["accent"]
        scene.setdefault("pages", []).append(made["page"])
        for part in ("sources", "actions"):
            scene.setdefault(part, {}).update(made[part])
        for key, value in made["data"].items():
            scene.setdefault("data", {}).setdefault(key, value)
        node["hold"] = made["hold"]
        node["hold_auto"] = True
        given.append(node_id)
    return given
