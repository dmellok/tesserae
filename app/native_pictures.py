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

import hashlib
import io
import json
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

from flask import Flask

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
        stamp = start.get("dateTime") or start.get("date") or ""
        rows.append(
            {
                "text": str(event.get("summary") or ""),
                "detail": _when(stamp, all_day="dateTime" not in start),
                "icon": "calendar",
                "_at": stamp,
            }
        )
    rows.sort(key=lambda r: r["_at"])
    return [{k: v for k, v in r.items() if k != "_at"} for r in rows[:8]]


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


def picture_word(app: Flask, source: dict[str, Any]) -> str | None:
    """The word a device is sent for a picture: it changes when the picture
    should be asked for again. None when there is no picture to have."""
    of = source.get("picture") or {}
    every = max(5, int(source.get("every") or _DEFAULT_EVERY_S))
    tick = f"t{int(time.time() // every)}"
    entity = of.get("ha")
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


def _render(app: Flask, path: str, w: int, h: int) -> bytes:
    """Screenshot one of this server's own compose pages at exactly w x h."""
    from app.push import resolve_render_timezone_id
    from app.renderer import RenderRequest, render_to_png, to_loopback_url

    base = app.config["BASE_URL_FN"]().rstrip("/")
    request = RenderRequest(
        url=to_loopback_url(base + path),
        viewport_w=w,
        viewport_h=h,
        timezone_id=resolve_render_timezone_id(app.config["SETTINGS_STORE"]),
    )
    return bytes(render_to_png(request, pool=app.config.get("BROWSER_POOL")))


def _source_png(app: Flask, of: dict[str, Any], w: int, h: int) -> bytes | None:
    if of.get("ha"):
        return _fetch_ha_picture(app, str(of["ha"]))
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


def to_glass(png: bytes, w: int, h: int, inks: int, *, cover: bool) -> bytes:
    """A picture as the renderer takes it: w x h pixels, one byte of luma a
    pixel for a paper glass (already cut to its inks, with the rest handed on
    to the neighbours, so a photo keeps its shades as grain), or RGB565 with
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
    if inks in (2, 4):
        levels = [0, 255] if inks == 2 else [0, 85, 170, 255]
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


def picture_bytes(app: Flask, source: dict[str, Any], w: int, h: int, inks: int) -> bytes | None:
    """The picture a source names, for a glass. None when there is none."""
    w = max(_MIN_SIDE, min(_MAX_SIDE, w))
    h = max(_MIN_SIDE, min(_MAX_SIDE, h))
    of = source.get("picture") or {}
    png = _source_png(app, of, w, h)
    if not png:
        return None
    # A photo fills its place; something Tesserae rendered is already the size.
    return to_glass(png, w, h, inks, cover=bool(of.get("ha")))
