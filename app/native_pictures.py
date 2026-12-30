"""Native screens: pictures, and the sources that are not a plain state.

A native device draws its own page, but some things on it are not its to
draw: an album's cover, a camera's still, and anything Tesserae already
renders well itself, a dashboard or a single widget. Those reach the device
as pictures. The scene names a picture by a key, like a value; the key's
source says what the picture is of::

    "sources": {
      "cover":  {"picture": {"ha": "media_player.kitchen"}},
      "porch":  {"picture": {"ha": "camera.porch"}, "every": 30},
      "week":   {"picture": {"page": "<dashboard id>"}, "every": 300},
      "trains": {"picture": {"widget": "<widget id>", "options": {...}}}
    }

The value the device is sent for such a key is only a word for *which*
picture it is. When the word changes (a new track, or the time a rendered
picture is good for has passed) the device asks for the picture again, at
the size it draws it and in the inks it prints with.

This module also reads the three Home Assistant sources that take a call of
their own rather than a state: a to-do list, a calendar and a forecast.
"""

from __future__ import annotations

import base64
import colorsys
import hashlib
import io
import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from flask import Flask

from app import native_convert

# How long a rendered or fetched picture is good for when its source names no
# time of its own, and the bounds a device may ask within.
_DEFAULT_EVERY_S = 300
_MIN_SIDE, _MAX_SIDE = 16, 2000

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _ha(app: Flask) -> Any | None:
    registry = app.config.get("PLUGIN_REGISTRY")
    plugin = registry.get("ha_core") if registry is not None else None
    mod = getattr(plugin, "server_module", None) if plugin is not None else None
    try:
        return mod if mod is not None and mod.is_configured() else None
    except Exception:
        return None


# -- sources that take a call of their own ----------------------------------


def todo_items(app: Flask, entity_id: str) -> list[dict[str, Any]]:
    """A to-do list's items, the ones still to do first."""
    mod = _ha(app)
    if mod is None:
        return []
    payload = mod.call_service_with_response("todo", "get_items", data={"entity_id": entity_id})
    bucket = (payload.get("service_response") or {}).get(entity_id) or {}
    rows = [
        {
            "text": str(item.get("summary") or ""),
            "id": str(item.get("uid") or item.get("summary") or ""),
            "done": item.get("status") == "completed",
        }
        for item in bucket.get("items") or []
        if isinstance(item, dict)
    ]
    rows.sort(key=lambda r: r["done"])
    return rows


def calendar_events(app: Flask, entity_id: str, days: int = 2) -> list[dict[str, Any]]:
    """The next events of a calendar, each with when it starts."""
    mod = _ha(app)
    if mod is None:
        return []
    now = datetime.now(UTC)
    span = urllib.parse.urlencode(
        {"start": now.isoformat(), "end": (now + timedelta(days=max(1, days))).isoformat()}
    )
    events = mod.request_json(f"/api/calendars/{urllib.parse.quote(entity_id)}?{span}") or []
    rows: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        start = event.get("start") or {}
        end = event.get("end") or {}
        stamp = start.get("dateTime") or start.get("date") or ""
        all_day = "dateTime" not in start
        title = str(event.get("summary") or "")
        rows.append(
            {
                "text": title,
                "detail": _when(stamp, all_day=all_day),
                "icon": "calendar",
                # For a page of the scene's own drawing, and the one a tap on an event opens.
                "title": title,
                "start": "All day" if all_day else _clock(stamp),
                "end": "" if all_day else _clock(end.get("dateTime") or ""),
                "day": _day(stamp),
                "where": str(event.get("location") or ""),
                "notes": str(event.get("description") or "")[:400],
                "all_day": all_day,
                "_at": stamp,
            }
        )
    rows.sort(key=lambda r: r["_at"])
    return [{k: v for k, v in r.items() if k != "_at"} for r in rows[:8]]


def _clock(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).strftime("%H:%M")
    except ValueError:
        return ""


def _day(stamp: str) -> str:
    try:
        at = datetime.fromisoformat(stamp)
    except ValueError:
        return ""
    return f"{_WEEKDAYS[at.weekday()]} {at.day} {at.strftime('%b')}"


def _when(stamp: str, *, all_day: bool) -> str:
    try:
        at = datetime.fromisoformat(stamp)
    except ValueError:
        return ""
    today = datetime.now(at.tzinfo).date() if at.tzinfo else datetime.now().date()
    day = "" if at.date() == today else _WEEKDAYS[at.weekday()] + " "
    return (day + ("all day" if all_day else at.strftime("%H:%M"))).strip()


def forecast_days(app: Flask, entity_id: str) -> list[dict[str, Any]]:
    """A weather entity's daily forecast as the renderer's weather card takes it."""
    mod = _ha(app)
    if mod is None:
        return []
    payload = mod.call_service_with_response(
        "weather", "get_forecasts", data={"entity_id": entity_id, "type": "daily"}
    )
    bucket = (payload.get("service_response") or {}).get(entity_id) or {}
    rows = []
    for day in (bucket.get("forecast") or [])[:4]:
        if not isinstance(day, dict):
            continue
        try:
            name = _WEEKDAYS[datetime.fromisoformat(str(day.get("datetime"))).weekday()]
        except ValueError:
            name = ""
        rows.append(
            {"day": name, "condition": day.get("condition") or "", "high": day.get("temperature")}
        )
    return rows


def history_points(app: Flask, entity_id: str, hours: int = 24, points: int = 48) -> list[float]:
    """An entity's recent history as evenly spaced numbers, oldest first, for
    a graph: each point is the last reading at or before its moment, so a
    sensor that reports rarely still draws a line and not a few dots."""
    mod = _ha(app)
    if mod is None:
        return []
    hours = max(1, min(24 * 14, int(hours)))
    points = max(2, min(200, int(points)))
    samples: list[tuple[float, float]] = []
    for row in mod.history(entity_id, hours=hours) or []:
        try:
            at = datetime.fromisoformat(str(row.get("last_changed")).replace("Z", "+00:00"))
            samples.append((at.timestamp(), float(row.get("state"))))
        except (TypeError, ValueError):
            continue  # "unavailable", "unknown", or a state that is not a number
    if not samples:
        return []
    samples.sort()
    end = time.time()
    start = end - hours * 3600
    out: list[float] = []
    index = 0
    last = samples[0][1]
    for step in range(points):
        moment = start + (end - start) * step / (points - 1)
        while index < len(samples) and samples[index][0] <= moment:
            last = samples[index][1]
            index += 1
        out.append(round(last, 2))
    return out


# A history source's bounds. The plain list keeps the bounds it always had, so
# an older device is sent what it always was; the detailed form reaches further.
_LIST_HOURS, _LIST_POINTS = (1, 24 * 14), (2, 200)
_DETAIL_HOURS, _DETAIL_POINTS = (1, 24 * 90), (2, 400)
# Past this many hours a detailed history is read from Home Assistant's
# long-term statistics (a mean, a lowest and a highest each hour), when the
# entity has them: the raw states of a month are a heavy thing to ask for.
_STATISTICS_PAST_H = 48

# States that mean on or off, so a door, a switch or a presence graphs as steps.
_BINARY = {
    "on": 1.0,
    "off": 0.0,
    "open": 1.0,
    "closed": 0.0,
    "home": 1.0,
    "not_home": 0.0,
    "true": 1.0,
    "false": 0.0,
    "detected": 1.0,
    "clear": 0.0,
    "locked": 1.0,
    "unlocked": 0.0,
}


def _bounded(value: Any, fallback: int, bounds: tuple[int, int]) -> int:
    """A whole number within bounds; nothing, nought or nonsense is the fallback."""
    try:
        number = int(float(value)) if value else fallback
    except (TypeError, ValueError):
        number = fallback
    return max(bounds[0], min(bounds[1], number))


def history_window(source: dict[str, Any]) -> tuple[int, int, bool]:
    """A history source's (hours, points, detail), each held within its bounds.

    ``"detail": true`` asks for the object form (see ``history_detail``);
    without it the source gives the plain list of numbers it always did."""
    detail = source.get("detail") is True
    hours_in, points_in = (_DETAIL_HOURS, _DETAIL_POINTS) if detail else (_LIST_HOURS, _LIST_POINTS)
    return (
        _bounded(source.get("hours"), 24, hours_in),
        _bounded(source.get("points"), 48, points_in),
        detail,
    )


def _reading(state: Any) -> tuple[bool, float | None]:
    """A state as a number for a graph: (usable, number). An unavailable or
    unknown entity is usable and None (a gap); a word that is neither a number
    nor on/off is not usable at all and is passed over."""
    text = str(state).strip().lower() if state is not None else "unknown"
    if text in ("unavailable", "unknown"):
        return True, None
    if text in _BINARY:
        return True, _BINARY[text]
    try:
        number = float(text)
    except ValueError:
        return False, None
    if number != number or number in (float("inf"), float("-inf")):
        return False, None
    return True, number


def _stamp(value: Any) -> float | None:
    """A time from Home Assistant as seconds since the epoch: an ISO text, or
    a number in seconds or (as its statistics say it) milliseconds."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1000.0 if value > 1e11 else float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _from_states(
    rows: list[dict[str, Any]], start: float, end: float, points: int
) -> dict[str, list[float | None]] | None:
    """Raw states as evenly spaced points: each the last reading at or before
    its moment (None while the entity was unavailable), with the lowest and
    highest reading in the stretch since the moment before."""
    events: list[tuple[float, float | None]] = []
    for row in rows:
        at = _stamp(row.get("last_changed") or row.get("last_updated"))
        usable, value = _reading(row.get("state"))
        if at is not None and usable:
            events.append((at, value))
    if not any(value is not None for _, value in events):
        return None
    events.sort(key=lambda e: e[0])
    step = (end - start) / (points - 1)
    out: dict[str, list[float | None]] = {"points": [], "min": [], "max": []}
    index = 0
    last = events[0][1]  # before the first reading, the first reading (as the list does)
    for i in range(points):
        moment = start + step * i
        inside: list[float] = []
        while index < len(events) and events[index][0] <= moment:
            at, value = events[index]
            last = value
            if value is not None and at > moment - step:
                inside.append(value)
            index += 1
        out["points"].append(_r(last))
        out["min"].append(_r(None if last is None else min(inside, default=last)))
        out["max"].append(_r(None if last is None else max(inside, default=last)))
    return out


def _from_statistics(
    rows: list[dict[str, Any]], start: float, end: float, points: int
) -> dict[str, list[float | None]] | None:
    """Hourly statistics as evenly spaced points: the mean of the hours each
    point's stretch touches, and their lowest and highest. A stretch no hour
    touches is a gap, except at the end, where the hour not yet summed up
    holds the last one's."""
    hours: list[tuple[float, float, float, float]] = []
    for row in rows:
        at, mean = _stamp(row.get("start")), row.get("mean")
        if at is None or not isinstance(mean, (int, float)) or isinstance(mean, bool):
            continue
        low, high = row.get("min"), row.get("max")
        hours.append(
            (
                at,
                float(mean),
                float(low) if isinstance(low, (int, float)) else float(mean),
                float(high) if isinstance(high, (int, float)) else float(mean),
            )
        )
    if not hours:
        return None
    hours.sort(key=lambda h: h[0])
    step = (end - start) / (points - 1)
    out: dict[str, list[float | None]] = {"points": [], "min": [], "max": []}
    # Home Assistant sums an hour up after it is over: the last row it has
    # ends up to a couple of hours ago even when the entity never stopped.
    fresh = end - (hours[-1][0] + 3600) <= 2 * 3600
    for i in range(points):
        moment = start + step * i
        touched = [h for h in hours if h[0] <= moment and h[0] + 3600 > moment - step]
        if not touched and fresh and moment >= hours[-1][0]:
            touched = [hours[-1]]
        if not touched:
            for name in out:
                out[name].append(None)
            continue
        out["points"].append(_r(sum(h[1] for h in touched) / len(touched)))
        out["min"].append(_r(min(h[2] for h in touched)))
        out["max"].append(_r(max(h[3] for h in touched)))
    return out


def app_zone(app: Flask) -> tzinfo | None:
    """The zone set under Settings, App, Timezone. None when it is left to
    the system."""
    resolver = app.config.get("RESOLVE_TIMEZONE")
    try:
        zone = resolver() if callable(resolver) else None
    except Exception:
        return None
    return zone if isinstance(zone, tzinfo) else None


def _zone_offset(app: Flask, at: float) -> int | None:
    """Seconds east of UTC at that moment in the zone set under Settings, App,
    Timezone, for a graph's time labels. None when it is left to the system:
    a server in a container is often on UTC whatever the house is, and the
    device then works its zone out from its own clock."""
    zone = app_zone(app)
    if zone is None:
        return None
    offset = datetime.fromtimestamp(at, zone).utcoffset()
    return None if offset is None else int(offset.total_seconds())


def history_detail(app: Flask, entity_id: str, hours: int = 24, points: int = 48) -> dict[str, Any]:
    """An entity's recent history as the graph's object form::

        {"from": <epoch s>, "to": <epoch s>, "tz": <seconds east of UTC>?,
         "points": [n | None, ...], "min": [...], "max": [...]}

    Points are evenly spaced from ``from`` to ``to``. None is a gap: the entity
    was unavailable or unknown. On/off states (a door, a switch, a presence)
    are 1 and 0. Past 48 hours the entity's long-term statistics are read when
    Home Assistant keeps them, and its raw states when it does not."""
    hours = max(_DETAIL_HOURS[0], min(_DETAIL_HOURS[1], int(hours)))
    points = max(_DETAIL_POINTS[0], min(_DETAIL_POINTS[1], int(points)))
    end = time.time()
    start = end - hours * 3600
    made: dict[str, Any] = {"from": int(start), "to": int(end), "points": [], "min": [], "max": []}
    offset = _zone_offset(app, end)
    if offset is not None:
        made["tz"] = offset
    mod = _ha(app)
    if mod is None:
        return made
    shaped = None
    read_statistics = getattr(mod, "statistics", None)
    if hours > _STATISTICS_PAST_H and callable(read_statistics):
        try:
            rows = read_statistics(entity_id, hours=hours) or []
            shaped = _from_statistics(rows, start, end, points)
        except Exception:
            shaped = None  # no statistics to be had: the raw states will do
    if shaped is None:
        shaped = _from_states(list(mod.history(entity_id, hours=hours) or []), start, end, points)
    if shaped is not None:
        made.update(shaped)
    return made


def history_value(app: Flask, entity_id: str, source: dict[str, Any]) -> Any:
    """What a history source gives: the plain list, or with ``"detail": true``
    the object form."""
    hours, points, detail = history_window(source)
    if detail:
        return history_detail(app, entity_id, hours, points)
    return history_points(app, entity_id, hours, points)


def tick_todo(app: Flask, entity_id: str, value: Any) -> str | None:
    """Tick a to-do item off, or back on. Returns why it could not, or None."""
    mod = _ha(app)
    if mod is None:
        return "Home Assistant is not configured"
    if not isinstance(value, dict) or not value.get("id"):
        return "a to-do action needs the item's id"
    try:
        mod.call_service(
            "todo",
            "update_item",
            data={
                "entity_id": entity_id,
                "item": str(value["id"]),
                "status": "completed" if value.get("done") else "needs_action",
            },
        )
    except Exception as exc:
        return f"Home Assistant refused: {exc}"
    return None


# -- pictures ------------------------------------------------------------------


# -- a widget's own data ---------------------------------------------------------


def widget_probe(
    app: Flask, key: str, options: dict[str, Any] | None
) -> tuple[Any, str, str | None]:
    """What a widget's fetch returns, as a dashboard would get it: (data,
    "live" | "sample" | "error", why not live). A widget that has nothing
    configured gives its demo sample, said to be one."""
    from flask import has_request_context

    from app.composer import _fetch_plugin_data, _location_configured, _resolved_options
    from app.widget_samples import get_sample

    opts_in = options if isinstance(options, dict) else {}

    def fetch() -> Any:
        opts = _resolved_options(key, opts_in)
        return _fetch_plugin_data(key, opts, 600, 400, preview=False, cell_w=600, cell_h=400)

    try:
        # A stream's thread has no request; the composer's helpers expect one.
        if has_request_context():
            live = fetch()
        else:
            with app.test_request_context():
                live = fetch()
    except Exception as err:
        live = {"error": f"{type(err).__name__}: {err}"}
    if isinstance(live, dict) and not live.get("error"):
        return live, "live", None
    reason = (live.get("error") if isinstance(live, dict) else None) or "widget returned no data"
    sample = get_sample(key) if not _location_configured(opts_in) else None
    if isinstance(sample, dict):
        return sample, "sample", str(reason)
    return None, "error", str(reason)


def json_from(url: str) -> Any:
    """What a public web address answers, as JSON, through the guard every
    outside fetch of the server's goes through. For an API that needs no
    key: a repository's figures, a status page, a price."""
    from app import net_guard

    return net_guard.fetch_json(
        url, timeout=12, headers={"Accept": "application/json", "User-Agent": "tesserae-native"}
    )


def field_of(data: Any, path: str) -> Any:
    """One value out of a widget's data by its path: "current.temp", an index
    "days[0].high", or a pluck through a list, "hourly[].temp", which gives the
    list of that field. The same paths the canvas's data elements take."""
    return native_convert.pick(data, path)


def widget_value(
    data: Any,
    source: dict[str, Any],
    *,
    zone: tzinfo | None = None,
    now: float | None = None,
) -> Any:
    """A source's value out of a widget's data: its field, then its
    "convert" (in `zone`, the server's), and for a list of things, each as the
    row a list on the glass takes ("rows" says which of its fields are the
    text, the detail and the icon)."""
    value = _project(data, source, zone=zone, now=now)
    if "native_bytes" in source:
        from app.native_widgets import MAX_BYTES

        budget = min(MAX_BYTES, int(source["native_bytes"]))
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        if len(encoded) > budget or b"data:image" in encoded.lower():
            return None
        # A field is a scalar, or a list with explicitly named scalar columns.
        if isinstance(value, dict) or (
            isinstance(value, list)
            and (
                not source.get("rows")
                or any(
                    not isinstance(row, dict)
                    or any(
                        k not in source["rows"] or isinstance(v, (dict, list))
                        for k, v in row.items()
                    )
                    for row in value
                )
            )
        ):
            return None
    return value


def _project(data: Any, source: dict[str, Any], *, zone: tzinfo | None, now: float | None) -> Any:
    value = field_of(data, str(source.get("field") or "")) if source.get("field") else data
    if "convert" in source:
        value = native_convert.convert(value, source["convert"], zone=zone, now=now)
    if source.get("count"):  # how many, not which
        return len(value) if isinstance(value, (list, dict)) else 0
    rows = source.get("rows")
    if isinstance(rows, dict) and isinstance(value, list):
        out = []
        for item in value[:12]:
            if not isinstance(item, dict):
                out.append({"text": str(item)})
                continue
            row: dict[str, Any] = {}
            for name, path in rows.items():
                if isinstance(path, dict):
                    # {"field": path, "convert": steps}: kept as it is, a number a number.
                    row[name] = native_convert.field_value(item, path, zone=zone, now=now)
                elif path:
                    # A row is one line: a commit's message is its first.
                    row[name] = str(field_of(item, str(path)) or "").split("\n", 1)[0]
            out.append(row)
        return out
    if isinstance(value, list):
        return value[:200]
    return value


def _hls(c: tuple[int, int, int]) -> tuple[float, float, float]:
    return colorsys.rgb_to_hls(c[0] / 255, c[1] / 255, c[2] / 255)


def _rgb(h: float, lightness: float, s: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hls_to_rgb(h, max(0.0, min(1.0, lightness)), max(0.0, min(1.0, s)))
    return round(r * 255), round(g * 255), round(b * 255)


def _luminance(c: tuple[int, int, int]) -> float:
    def channel(v: int) -> float:
        x = v / 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(c[0]) + 0.7152 * channel(c[1]) + 0.0722 * channel(c[2])


def _contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def palette_of(png: bytes) -> dict[str, str]:
    """A readable dark theme from a picture, a cover as a rule.

    The ground takes the hue the picture has most of, and only as much colour
    as the picture has: a black and white cover gets a near-neutral page. The
    accent is the most vivid hue that stands apart from the ground, even when
    it is a small detail, no more saturated than it was, and lightened until
    it reads on a card. A picture with no vivid colour gets its own light tone
    as the accent rather than an invented bright one."""
    from PIL import Image

    img: Any = Image.open(io.BytesIO(png)).convert("RGB").resize((128, 128))
    px: list[tuple[int, int, int]] = [img.getpixel((x, y)) for y in range(128) for x in range(128)]
    n = len(px)

    def chroma(c: tuple[int, int, int]) -> float:
        return (max(c) - min(c)) / 255

    def gap(a: float, b: float) -> float:
        d = abs(a - b)
        return min(d, 1 - d)

    chromas = sorted(chroma(c) for c in px)
    mean_chroma = sum(chromas) / n
    peak = chromas[int(n * 0.996)]
    hues = [0.0] * 24
    for c in px:
        hues[int(_hls(c)[0] * 24) % 24] += chroma(c)
    ground_hue = (max(range(24), key=hues.__getitem__) + 0.5) / 24
    mono = peak < 0.2
    ground_sat = 0.05 if mono else min(0.42, mean_chroma * 1.7 + 0.06)
    page, card = _rgb(ground_hue, 0.08, ground_sat), _rgb(ground_hue, 0.145, ground_sat * 0.9)

    floor = max(0.16, peak * 0.55)
    by_hue: list[list[tuple[int, int, int]]] = [[] for _ in range(36)]
    for c in px:
        if chroma(c) > floor and 0.2 < _hls(c)[1] < 0.85:
            by_hue[int(_hls(c)[0] * 36) % 36].append(c)

    def score(b: int) -> float:
        group = by_hue[b]
        if len(group) < n * 0.0015:
            return 0.0
        strength = sum(chroma(c) ** 2 for c in group) / len(group)
        return float(
            (len(group) / n) ** 0.35 * strength * (0.45 + 2.2 * gap((b + 0.5) / 36, ground_hue))
        )

    best = max(range(36), key=score)
    if not mono and score(best) > 0:
        accent_hue = (best + 0.5) / 36
        sats = sorted(_hls(c)[2] for c in by_hue[best])
        accent_sat, accent_light = min(1.0, max(0.42, sats[len(sats) // 2] * 1.05)), 0.62
    else:
        lightest = max(px[:: max(1, n // 400)], key=lambda c: _hls(c)[1])
        accent_hue, _, own = _hls(lightest)
        accent_sat, accent_light = min(0.32, own), 0.86
    accent = _rgb(accent_hue, accent_light, accent_sat)
    while _contrast(accent, card) < 3.4 and _hls(accent)[1] < 0.95:
        accent = _rgb(accent_hue, _hls(accent)[1] + 0.03, accent_sat)
    dark = (20, 16, 24)
    on_accent = (
        dark if _contrast(accent, dark) >= _contrast(accent, (255, 255, 255)) else (255, 255, 255)
    )

    def hexa(c: tuple[int, int, int]) -> str:
        return f"#{c[0]:02X}{c[1]:02X}{c[2]:02X}"

    return {
        "page": hexa(page),
        "card": hexa(card),
        "card_down": hexa(_rgb(ground_hue, 0.19, ground_sat * 0.9)),
        "accent": hexa(accent),
        "accent2": hexa(_rgb((accent_hue + 0.035) % 1, _hls(accent)[1] - 0.07, accent_sat)),
        "on_accent": hexa(on_accent),
        "text": "#FAF6F0",
        "muted": hexa(_rgb(ground_hue, 0.70, min(0.14, ground_sat))),
        "line": hexa(_rgb(ground_hue, 0.24, ground_sat * 0.8)),
        "glow": hexa(_rgb(accent_hue, 0.5, min(0.7, accent_sat))),
    }


def cover_palette(app: Flask, entity_id: str) -> dict[str, str] | None:
    """The palette of an entity's picture, or None when it has none."""
    png = _fetch_ha_picture(app, entity_id)
    return palette_of(png) if png else None


def picture_word(app: Flask, source: dict[str, Any]) -> str | None:
    """The word a device is sent for a picture: it changes when the picture
    should be asked for again. None when there is no picture to have."""
    of = source.get("picture") or {}
    every = max(5, int(source.get("every") or _DEFAULT_EVERY_S))
    tick = f"t{int(time.time() // every)}"
    entity = of.get("ha")
    if of.get("file"):
        # A picture that was uploaded: another one when it, or how it is shown, is another.
        mark = json.dumps([of.get("file"), of.get("over"), of.get("tint")])
        return "f" + hashlib.sha256(mark.encode()).hexdigest()[:10]
    if of.get("url") or (of.get("widget") and of.get("field")):
        # A picture on the web: another one when its address is another.
        address = picture_address(app, of)
        if address and of.get("over"):
            address = f"{of['over']}:{address}"
        return "u" + hashlib.sha256(address.encode()).hexdigest()[:10] if address else None
    if not entity:
        return tick if of.get("page") or of.get("widget") else None
    if str(entity).startswith("camera."):
        return tick
    mod = _ha(app)
    if mod is None:
        return None
    picture = ((mod.get_state(str(entity)) or {}).get("attributes") or {}).get("entity_picture")
    # A cover changes with the track, and its address with it.
    return "p" + hashlib.sha256(str(picture).encode()).hexdigest()[:10] if picture else None


def _fetch_ha_picture(app: Flask, entity_id: str) -> bytes | None:
    mod = _ha(app)
    if mod is None:
        return None
    if entity_id.startswith("camera."):
        path = f"/api/camera_proxy/{urllib.parse.quote(entity_id)}"
    else:
        attrs = (mod.get_state(entity_id) or {}).get("attributes") or {}
        path = str(attrs.get("entity_picture") or "")
    if not path:
        return None
    url = path if path.startswith("http") else mod.base_url().rstrip("/") + path
    req = urllib.request.Request(url, headers={**mod._headers(), "Accept": "image/*"})
    with mod._urlopen(req, timeout=10) as resp:
        return bytes(resp.read(8 * 1024 * 1024))


# A widget's data, kept a few minutes: a picture's word is asked for every
# couple of seconds while a stream is open, and must not fetch each time.
_probe_lock = threading.Lock()
_probe_kept: dict[str, tuple[float, Any]] = {}


def _kept_widget_data(
    app: Flask, key: str, options: dict[str, Any] | None, ttl_s: float = 300.0
) -> Any:
    name = f"{key}:{json.dumps(options or {}, sort_keys=True)}"
    now = time.monotonic()
    with _probe_lock:
        hit = _probe_kept.get(name)
        if hit is not None and hit[0] > now:
            return hit[1]
    data, state, _ = widget_probe(app, key, options)
    if state == "error":
        data = None
    with _probe_lock:
        _probe_kept[name] = (now + ttl_s, data)
        while len(_probe_kept) > 100:
            _probe_kept.pop(next(iter(_probe_kept)))
    return data


def picture_address(app: Flask, of: dict[str, Any]) -> str | None:
    """The web address of a picture a source names: one given outright
    ("url"), or one found in a widget's data ("widget" with a "field", a news
    item's thumbnail, say). None when the source is of another kind, or the
    widget has no address there now."""
    if isinstance(of.get("url"), str):
        return str(of["url"])
    if of.get("widget") and of.get("field"):
        options = of.get("options") if isinstance(of.get("options"), dict) else None
        if "native_every" in of:
            from app.native_routes import widget_read

            data, state, _ = widget_read(app, str(of["widget"]), options or {}, of["native_every"])
            if state != "live":
                return None
        else:
            data = _kept_widget_data(app, str(of["widget"]), options)
        found = field_of(data, str(of["field"]))
        # Some widgets have the pixels already. Keep them on the picture
        # path, with just the same short change token as a web address.
        if (
            isinstance(found, str)
            and len(found) <= 16 * 1024 * 1024
            and found.startswith(
                ("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")
            )
        ):
            return found
        if isinstance(found, str) and found.startswith(("http://", "https://")):
            return found
    return None


def _fetch_address(url: str) -> bytes | None:
    """A picture from the web, through the guard every outside fetch of the
    server's goes through: no private or loopback hosts."""
    from app import net_guard

    raw, _ = net_guard.fetch_bytes(url, timeout=15, max_bytes=12 * 1024 * 1024)
    return bytes(raw) if raw else None


def _render(app: Flask, path: str, w: int, h: int) -> bytes:
    """Screenshot one of this server's own compose pages at exactly w x h."""
    from app.push import resolve_render_timezone_id
    from app.renderer import RenderRequest, active_browser_pool, render_to_png, to_loopback_url

    base = app.config["BASE_URL_FN"]().rstrip("/")
    request = RenderRequest(
        url=to_loopback_url(base + path),
        viewport_w=w,
        viewport_h=h,
        timezone_id=resolve_render_timezone_id(app.config["SETTINGS_STORE"]),
    )
    return bytes(render_to_png(request, pool=active_browser_pool(app)))


def _source_png(app: Flask, of: dict[str, Any], w: int, h: int) -> bytes | None:
    if of.get("ha"):
        return _fetch_ha_picture(app, str(of["ha"]))
    address = picture_address(app, of)
    if address:
        if of.get("widget") and of.get("field") and address.startswith("data:image/"):
            try:
                return base64.b64decode(address.partition(",")[2], validate=True)
            except ValueError:
                return None
        return _fetch_address(address)
    if of.get("url") or of.get("field"):
        return None
    if of.get("page"):
        page = urllib.parse.quote(str(of["page"]))
        return _render(app, f"/compose/{page}?w={w}&h={h}", w, h)
    if of.get("widget"):
        query: dict[str, Any] = {"plugin": str(of["widget"]), "w": w, "h": h}
        if isinstance(of.get("options"), dict):
            query["opts"] = json.dumps(of["options"])
        for name in ("theme", "style"):
            if of.get(name):
                query[name] = str(of[name])
        return _render(app, "/_test/render?" + urllib.parse.urlencode(query), w, h)
    return None


# The greys a paper glass may print a picture in. Anything else asks for a lit glass.
PAPER_INKS = (2, 4, 16)


def _hex(colour: Any, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    text = str(colour or "").lstrip("#")
    if len(text) == 3:
        text = "".join(channel * 2 for channel in text)
    try:
        return (
            (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
            if len(text) == 6
            else fallback
        )
    except ValueError:
        return fallback


def placed(png: bytes, w: int, h: int, *, over: Any, tint: Any, enlarge: bool = False) -> bytes:
    """An uploaded picture or logo made ready for its place: whole, not
    cropped, in the middle of a ground of the colour it stands on (a glass has
    no see-through, so the ground is painted in). With `tint` only its shape
    is kept, filled with that colour: a black logo in a page's accent."""
    from PIL import Image

    img: Any = Image.open(io.BytesIO(png)).convert("RGBA")
    if enlarge:
        from PIL import ImageStat

        from app.native_matte import cutout

        img = cutout(img)
        # A long, thin sprig should get more room than a dense silhouette.
        # Keep the whole subject and respect the actual source resolution.
        # Long side profiles can fill a panoramic slot. A small perched
        # subject still stops at its native resolution plus a little slack.
        profile = w > 700 and w > 2 * h and img.width > 2 * img.height
        scale = min(w / img.width, h / img.height, 1.35 if profile else 1.05)
        if max(w, h) <= 2 * min(w, h):
            paint = ImageStat.Stat(img.getchannel("A")).sum[0] / 255
            scale = min(scale, (0.32 * w * h / max(1, paint)) ** 0.5)
        size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
        if size != img.size:
            img = img.resize(size, Image.Resampling.LANCZOS)
    else:
        img.thumbnail((w, h), Image.Resampling.LANCZOS)
    if tint:
        solid = Image.new("RGBA", img.size, (*_hex(tint, (255, 255, 255)), 255))
        alpha = img.split()[-1]
        if alpha.getextrema()[0] == 255:
            # No see-through to go by: the dark of the picture is its shape.
            from PIL import ImageOps

            alpha = ImageOps.invert(img.convert("L"))
        solid.putalpha(alpha)
        img = solid
    ground = Image.new("RGB", (w, h), _hex(over, (255, 255, 255)))
    ground.paste(img, ((w - img.width) // 2, (h - img.height) // 2), img)
    out = io.BytesIO()
    ground.save(out, format="PNG")
    return out.getvalue()


def _six_ink_plate(png: bytes, *, dark: bool) -> bytes:
    """Diffuse only the illustration. The screen can print these six RGB565
    primaries directly, without putting an ordered screen over the artwork."""
    import numpy as np
    from PIL import Image, ImageFilter

    from app.quantizer import WAVESHARE_E6_PALETTE, quantize

    image = Image.open(io.BytesIO(png)).convert("RGB")
    rgb = np.asarray(image, dtype=np.float32)
    chroma = rgb.max(axis=2) - rgb.min(axis=2)
    lightness = image.convert("L")
    luma = np.asarray(lightness, dtype=np.float32)
    if dark:
        # Faint warm paper and metal shadows otherwise acquire blue and red
        # speckle. Keep orange paint between red and yellow, not brown.
        grey = np.clip((luma - 128) * 1.35 + 128, 0, 255)
        colour = np.clip((rgb - 80) * 1.55 + 48, 0, 255)
        neutral = chroma < 48
    else:
        # Reserve pure paper white for the ground. Keep a little ink in
        # pale plumage and bring back the fine edges of wings and sprigs.
        blurred = np.asarray(lightness.filter(ImageFilter.GaussianBlur(1.4)), dtype=np.float32)
        tone = np.interp(luma, [0, 95, 155, 213, 247, 255], [0, 49, 116, 173, 208, 255])
        grey = np.clip(tone + (luma - blurred) * 1.9, 0, 255)
        colour = np.clip((rgb - 105) * 1.28 + 94, 0, 255)
        neutral = chroma < 78
    paint = np.where(neutral[:, :, None], grey[:, :, None], colour)
    plate = quantize(
        Image.fromarray(paint.astype("uint8")), dither="atkinson", palette=WAVESHARE_E6_PALETTE
    )
    if not dark:
        # Desaturating alone still lets a neighbour diffuse blue or red
        # error into a neutral feather. Make those dots from K and W alone.
        mono = quantize(
            Image.fromarray(grey.astype("uint8")),
            dither="atkinson",
            palette=WAVESHARE_E6_PALETTE[:2],
        )
        plate.paste(mono, mask=Image.fromarray(neutral))
    # Stop error diffusion at the cut-out's ground.
    ground = (rgb == 0).all(axis=2) | (rgb == 255).all(axis=2)
    plate.paste(image, mask=Image.fromarray(ground))
    out = io.BytesIO()
    plate.save(out, "PNG")
    return out.getvalue()


def to_glass(png: bytes, w: int, h: int, inks: int, *, cover: bool) -> bytes:
    """A picture as the renderer takes it: w x h pixels, one byte of luma a
    pixel for paper (preserve L8 until compositing on grayscale panels), or RGB565 with
    the low byte first for a lit one. `cover` fills the place and crops what
    hangs over; otherwise the picture is taken to be the right shape."""
    from PIL import Image, ImageOps

    img: Any = Image.open(io.BytesIO(png))
    img.load()
    if img.mode in ("RGBA", "LA", "P"):
        flat = Image.new("RGB", img.size, "white")
        rgba = img.convert("RGBA")
        flat.paste(rgba, mask=rgba.split()[-1])
        img = flat
    img = img.convert("RGB")
    if img.size != (w, h):
        img = ImageOps.fit(img, (w, h), Image.Resampling.LANCZOS) if cover else img.resize((w, h))
    if inks in (4, 16):
        # LVGL lv_color_luminance floors (77R + 151G + 28B) / 256.
        # Pillow rounds, so subtract just under half a unit.
        return bytes(img.convert("L", (77 / 256, 151 / 256, 28 / 256, -0.499)).tobytes())
    if inks == 2:
        # Keep the existing photo treatment for monochrome paper.
        levels = [round(255 * i / (inks - 1)) for i in range(inks)]
        palette = Image.new("P", (1, 1))
        flat_palette: list[int] = []
        for level in levels:
            flat_palette += [level, level, level]
        palette.putpalette(flat_palette + [0] * (768 - len(flat_palette)))
        grey = ImageOps.autocontrast(img.convert("L"), cutoff=1).convert("RGB")
        cut = grey.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG)
        return bytes(levels[i] for i in cut.tobytes())
    out = bytearray(w * h * 2)
    data = img.tobytes()
    for i in range(w * h):
        r, g, b = data[3 * i], data[3 * i + 1], data[3 * i + 2]
        value = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        out[2 * i] = value & 0xFF
        out[2 * i + 1] = value >> 8
    return bytes(out)


def to_jpeg(
    picture: Any, w: int, h: int, *, cover: bool, photo: bool, quality: int | None = None
) -> bytes:
    """A picture as a lit screen that decodes JPEG takes it: w x h, baseline
    (the small decoders read no other kind). A photo is packed as photos are;
    something Tesserae drew keeps its colour at every pixel and a higher
    quality, so its type stays sharp."""
    from PIL import Image, ImageOps

    # The bytes of a picture, or one already decoded (a frame of video).
    img: Any = picture if isinstance(picture, Image.Image) else Image.open(io.BytesIO(picture))
    if img.format == "JPEG" and cover:
        # A camera's frame is far larger than the glass: have the decoder
        # hand it over already near the size, which is most of the work saved.
        scale = max(w / img.width, h / img.height)
        img.draft("RGB", (int(img.width * scale), int(img.height * scale)))
    img.load()
    if img.mode in ("RGBA", "LA", "P"):
        flat = Image.new("RGB", img.size, "white")
        rgba = img.convert("RGBA")
        flat.paste(rgba, mask=rgba.split()[-1])
        img = flat
    img = img.convert("RGB")
    if img.size != (w, h):
        img = ImageOps.fit(img, (w, h), Image.Resampling.BILINEAR) if cover else img.resize((w, h))
    out = io.BytesIO()
    img.save(
        out,
        format="JPEG",
        quality=quality or (80 if photo else 92),
        subsampling="4:2:0" if photo else "4:4:4",
        progressive=False,
        optimize=False,
    )
    return out.getvalue()


def live_camera(source: dict[str, Any]) -> str | None:
    """The camera a picture source shows, or None when it is not a camera."""
    entity = (source.get("picture") or {}).get("ha")
    return str(entity) if entity and str(entity).startswith("camera.") else None


# The last frame made for each place a camera is shown, so a screen asking
# faster than the camera gives frames is not sent the same one packed twice.
_live_lock = threading.Lock()
_live_made: dict[tuple[str, int, int, int], tuple[int, bytes]] = {}


# The number of the frame each asker was last given, so its next ask can wait
# for a newer one. An asker is a screen's place for a camera.
_live_given: dict[str, int] = {}
# How long an ask waits for a frame newer than the one it has. Short: the
# screen sends its taps on the same task that waits for this answer.
_LIVE_WAIT_S = 0.3


# What a live picture's "quality" means: the share of its size it is sent at
# to a screen that scales it back up, and how hard the JPEG is packed. The
# bytes are what a frame costs on the way to the screen, and a small chip's
# Wi-Fi is the slowest part of the road.
LIVE_QUALITY: dict[str, tuple[float, int]] = {
    "high": (1.0, 80),
    "medium": (2 / 3, 70),
    "low": (0.5, 60),
}
# A chip's own JPEG decoder takes sides that divide by its blocks.
_LIVE_BLOCK = 16


def live_size(w: int, h: int, quality: str, fit: bool) -> tuple[int, int]:
    """The size a live frame is sent at. A screen that scales (`fit`) is sent
    a share of the size it asked for, with both sides whole blocks; any other
    is sent exactly what it asked for, since it shows the picture as it comes."""
    if not fit:
        return w, h
    share = LIVE_QUALITY.get(quality, LIVE_QUALITY["high"])[0]
    return (
        max(_LIVE_BLOCK, int(w * share) // _LIVE_BLOCK * _LIVE_BLOCK),
        max(_LIVE_BLOCK, int(h * share) // _LIVE_BLOCK * _LIVE_BLOCK),
    )


def live_jpeg(
    app: Flask,
    entity_id: str,
    w: int,
    h: int,
    *,
    asker: str = "",
    quality: str = "high",
    fit: bool = False,
) -> bytes | None:
    """A camera's newest frame as a JPEG of the size it is drawn at. None when
    the camera has none to give (it is off, or Home Assistant is not set up).
    An `asker` that already has the newest frame waits a moment for the next.
    `quality` and `fit`: see live_size."""
    from app import native_live

    mod = _ha(app)
    if mod is None:
        return None
    with _live_lock:
        had = _live_given.get(asker) if asker else None
    got = native_live.frame(app, mod, entity_id, newer_than=had, wait_s=_LIVE_WAIT_S)
    if got is None:
        return None
    frame, seq = got
    if asker:
        with _live_lock:
            _live_given[asker] = seq
            while len(_live_given) > 256:
                _live_given.pop(next(iter(_live_given)))
    w = max(_MIN_SIDE, min(_MAX_SIDE, w))
    h = max(_MIN_SIDE, min(_MAX_SIDE, h))
    w, h = live_size(w, h, quality, fit)
    packing = LIVE_QUALITY.get(quality, LIVE_QUALITY["high"])[1]
    place = (entity_id, w, h, packing)
    with _live_lock:
        made = _live_made.get(place)
        if made is not None and made[0] == seq:
            return made[1]
    try:
        packed = to_jpeg(frame, w, h, cover=True, photo=True, quality=packing)
    except Exception:
        return None
    with _live_lock:
        _live_made[place] = (seq, packed)
        while len(_live_made) > 32:
            _live_made.pop(next(iter(_live_made)))
    return packed


def picture_bytes(
    app: Flask,
    source: dict[str, Any],
    w: int,
    h: int,
    inks: int,
    files: Path | None = None,
    *,
    jpeg: bool = False,
) -> bytes | None:
    """The picture a source names, for a glass. None when there is none.
    `files` is where the device's uploaded pictures are kept. `jpeg` (a lit
    glass only) hands it over as a JPEG and not as pixels."""
    w = max(_MIN_SIDE, min(_MAX_SIDE, w))
    h = max(_MIN_SIDE, min(_MAX_SIDE, h))
    of = source.get("picture") or {}
    if of.get("file"):
        name = Path(str(of["file"])).name  # a name, never a path
        try:
            raw = (files / name).read_bytes() if files is not None else None
        except OSError:
            raw = None
        if not raw:
            return None
        # Low-depth paper keeps its high-contrast logo treatment.
        over = "#FFFFFF" if inks in (2, 4) else of.get("over")
        tint = "#000000" if inks in (2, 4) and of.get("tint") else of.get("tint")
        fitted = placed(raw, w, h, over=over, tint=tint)
        if jpeg and inks not in PAPER_INKS:
            return to_jpeg(fitted, w, h, cover=False, photo=True)
        return to_glass(fitted, w, h, inks, cover=False)
    png = _source_png(app, of, w, h)
    if not png:
        return None
    # A plate keeps the whole cut-out. Six-ink panels take RGB565 like
    # a lit screen but the paper around the cut-out must stay pure white.
    if of.get("widget") and of.get("over") in ("black", "parchment", "white"):
        over = "#F7EFDE" if inks == 0 and of["over"] == "parchment" else "#FFFFFF"
        if of["over"] == "black":
            over = "#000000"
        png = placed(png, w, h, over=over, tint=None, enlarge=True)
        if inks == 6:
            png = _six_ink_plate(png, dark=over == "#000000")
        if jpeg and not inks:
            return to_jpeg(png, w, h, cover=False, photo=True)
        return to_glass(png, w, h, inks, cover=False)
    # A photo fills its place; something Tesserae rendered is already the size.
    photo = bool(of.get("ha") or of.get("url") or of.get("field"))
    if jpeg and inks not in PAPER_INKS:
        return to_jpeg(png, w, h, cover=photo, photo=photo)
    return to_glass(png, w, h, inks, cover=photo)
