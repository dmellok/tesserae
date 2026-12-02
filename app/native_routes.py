"""Native devices (experimental): a device that draws its own screen.

A native device runs the tesserae-native renderer. Instead of a rendered
frame it takes a scene document (what is on each page, which values it
shows) and a stream of those values, and it sends back the actions a tap
asks for. This module is the server's side of that:

Device endpoints, with the device's bearer token::

    GET  /api/v1/device/<id>/native/scene    the scene document
    GET  /api/v1/device/<id>/native/events   Server-Sent Events: ``value``
                                             ({"key", "value"}) and ``scene``
                                             (the scene changed, fetch it again)
    POST /api/v1/device/<id>/native/action   {"id": action id, "value": ...}

Admin page, with a session: ``/devices/native/<id>``, an editor whose preview
is the device's own renderer compiled to WebAssembly (static/native).

Experimental, behind the ``native_screens`` switch (Settings, System,
Features), and then per device: see "on or off" below.

The scene carries two sections the device ignores and the server reads:

``sources``
    Where a value comes from: ``{"living_temp": {"ha": "sensor.living_room"}}``,
    with an optional ``"attribute"``, and an optional ``"on_state"`` that makes
    the value true when the state is that word (``"locked"``, ``"open"``). A key without a source is a value this
    server holds itself (set from the editor, or by an action).
``actions``
    What an action does: ``{"lamp.toggle": {"ha": "light.toggle",
    "entity_id": "light.floor_lamp"}}``, with optional ``"on"`` / ``"off"``
    services for a toggle's two states, optional ``"data"``, and optional
    ``"value_key"`` (the data field the action's value goes in, such as
    ``"brightness_pct"``); or
    ``{"set": "lamp"}``, which stores the action's value under that key.

A device's scene is one file in its data directory. Home Assistant values
are polled, as the device stream of the touch protocol does.
"""

from __future__ import annotations

import contextlib
import json
import queue
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from flask import Blueprint, Flask, abort, current_app, jsonify, render_template, request
from werkzeug.wrappers import Response

from app import experiments
from app.device_loader import Device, DeviceRegistry

bp_device = Blueprint("native_device", __name__, url_prefix="/api/v1/device")
bp_admin = Blueprint("native_admin", __name__, url_prefix="/devices/native")

EXPERIMENT = "native_screens"
_SCENE_FILE = "native_scene.json"
_STATE_FILE = "native.json"
_SCENE_MAX_BYTES = 256 * 1024
# How often an open stream reads its Home Assistant sources again, and how
# often it writes a keepalive. The device reconnects after 60 s of silence.
_POLL_S = 2.0
_KEEPALIVE_S = 15.0

DEFAULT_SCENE: dict[str, Any] = {
    "scene": 0,
    "pages": [
        {
            "id": "home",
            "root": {
                "type": "grid",
                "cols": 2,
                "rows": 1,
                "children": [
                    {"type": "clock", "label": "Tesserae", "icon": "house"},
                    {
                        "type": "card",
                        "label": "This screen",
                        "icon": "info",
                        "children": [
                            {"type": "text", "style": "title", "text": "Nothing here yet"},
                            {"type": "text", "muted": True, "bind": "hint"},
                        ],
                    },
                ],
            },
        }
    ],
    "data": {"hint": "Design it in Tesserae."},
}


class NativeHub:
    """What the open streams share: who is listening, and the values this
    server holds itself. One per app, in ``app.config["NATIVE_HUB"]``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streams: dict[str, queue.Queue[tuple[str, Any] | None]] = {}
        self._local: dict[str, dict[str, Any]] = {}
        self._firmware: dict[str, dict[str, Any]] = {}

    def subscribe(self, device_id: str) -> queue.Queue[tuple[str, Any] | None]:
        """A device has one stream: a new one ends the one before it, so a
        reconnecting device does not hold two of the server's threads."""
        q: queue.Queue[tuple[str, Any] | None] = queue.Queue(maxsize=256)
        with self._lock:
            old = self._streams.get(device_id)
            self._streams[device_id] = q
        if old is not None:
            _offer(old, None)
        return q

    def unsubscribe(self, device_id: str, q: queue.Queue[tuple[str, Any] | None]) -> None:
        with self._lock:
            if self._streams.get(device_id) is q:
                del self._streams[device_id]

    def publish(self, device_id: str, event: str, data: Any) -> None:
        with self._lock:
            q = self._streams.get(device_id)
        if q is not None:
            _offer(q, (event, data))

    def connected(self, device_id: str) -> bool:
        with self._lock:
            return device_id in self._streams

    def note_firmware(self, device_id: str, native: bool, store: bool | None) -> None:
        with self._lock:
            self._firmware[device_id] = {"native": native, "store": store}

    def firmware(self, device_id: str) -> dict[str, Any] | None:
        """What the device's last heartbeat said of itself, or None before one."""
        with self._lock:
            known = self._firmware.get(device_id)
            return dict(known) if known else None

    def local(self, device_id: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._local.get(device_id, {}))

    def set_local(self, device_id: str, key: str, value: Any) -> None:
        with self._lock:
            self._local.setdefault(device_id, {})[key] = value
        self.publish(device_id, "value", {"key": key, "value": value})


def _offer(q: queue.Queue[tuple[str, Any] | None], item: tuple[str, Any] | None) -> None:
    with contextlib.suppress(queue.Full):
        q.put_nowait(item)


def _hub(app: Flask | None = None) -> NativeHub:
    hub: NativeHub = (app or current_app).config["NATIVE_HUB"]
    return hub


# -- on or off -------------------------------------------------------------
#
# Two switches. The experiment turns the whole feature on for the server; with
# it off these routes answer 404. And each device has its own: only a device
# that has been turned on is told, in its heartbeat's config, to draw its own
# screen. A build of the firmware that can do both obeys it; any other build
# never reads the key.


def is_on() -> bool:
    return experiments.is_enabled(EXPERIMENT)


@bp_device.before_request
@bp_admin.before_request
def _gate() -> Response | None:
    if is_on():
        return None
    resp = jsonify({"status": 404, "error": "native screens are not turned on"})
    resp.status_code = 404
    return resp


def _state_path(device: Device) -> Path:
    return Path(device.data_dir) / _STATE_FILE


def device_enabled(device: Device) -> bool:
    try:
        doc = json.loads(_state_path(device).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("enabled") is True


def set_device_enabled(device: Device, enabled: bool) -> None:
    path = _state_path(device)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": bool(enabled)}), encoding="utf-8")


def note_heartbeat(device_id: str, body: Any) -> None:
    """Remember what a heartbeat says of the device's firmware: whether it can
    draw its own screen (``native``, the scene format it reads) and whether it
    can keep a scene over a restart (``native_store``). The editor warns the
    owner of a device that cannot. Kept in memory: the next heartbeat says it
    again."""
    hub = current_app.config.get("NATIVE_HUB")
    if hub is None or not isinstance(body, dict):
        return
    store = body.get("native_store")
    hub.note_firmware(device_id, "native" in body, store if isinstance(store, bool) else None)


def status_native(device: Device) -> bool | None:
    """What a heartbeat's config says under ``native``, or None to leave the
    key out. A device that was never turned on is told nothing, as before this
    existed. One that was is told the truth every time, so turning the
    experiment off brings it back to rendered frames."""
    if not _state_path(device).exists():
        return None
    return is_on() and device_enabled(device)


# -- scenes ----------------------------------------------------------------


def _scene_path(device: Device) -> Path:
    return Path(device.data_dir) / _SCENE_FILE


def load_scene(device: Device) -> dict[str, Any]:
    try:
        doc = json.loads(_scene_path(device).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_SCENE
    return doc if isinstance(doc, dict) else DEFAULT_SCENE


def scene_problem(doc: Any) -> str | None:
    """Why a document is not a scene, or None. The renderer is lenient about
    the rest (a type it does not know is left out), so this checks only what
    it refuses."""
    if not isinstance(doc, dict):
        return "the scene must be a JSON object"
    pages = doc.get("pages")
    if not isinstance(pages, list) or not pages:
        return "the scene has no pages"
    for name in ("sources", "actions", "data"):
        if name in doc and not isinstance(doc[name], dict):
            return f"{name} must be an object"
    return None


def save_scene(device: Device, doc: dict[str, Any]) -> None:
    path = _scene_path(device)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# -- values ----------------------------------------------------------------


def _ha_module(app: Flask) -> Any | None:
    registry = app.config.get("PLUGIN_REGISTRY")
    plugin = registry.get("ha_core") if registry is not None else None
    mod = getattr(plugin, "server_module", None) if plugin is not None else None
    if mod is None:
        return None
    try:
        return mod if mod.is_configured() else None
    except Exception:
        return None


def _from_ha(state: dict[str, Any] | None, attribute: str | None) -> Any:
    """A Home Assistant state as a scene value: a number where it reads as
    one, None where the entity has nothing to say, else the text."""
    if not state:
        return None
    raw = (state.get("attributes") or {}).get(attribute) if attribute else state.get("state")
    if raw is None or raw in ("unavailable", "unknown"):
        return None
    if isinstance(raw, (bool, int, float, list, dict)):
        return raw
    text = str(raw)
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() and "." not in text else number


def resolve_values(app: Flask, device: Device, scene: dict[str, Any]) -> dict[str, Any]:
    """Every value the server can say for a scene right now: its Home
    Assistant sources, and the values held here. A source that cannot be read
    is left out, so the device keeps what it shows."""
    values: dict[str, Any] = {}
    sources = scene.get("sources") or {}
    mod = _ha_module(app) if any("ha" in (s or {}) for s in sources.values()) else None
    for key, source in sources.items():
        entity = (source or {}).get("ha")
        if not entity or mod is None:
            continue
        try:
            value = _from_ha(mod.get_state(str(entity)), source.get("attribute"))
            if "on_state" in source:  # a lock is on when "locked", a cover when "open"
                value = value == source["on_state"]
            values[key] = value
        except Exception:
            app.logger.debug("native: reading %s failed", entity, exc_info=True)
    for key, value in _hub(app).local(device.id).items():
        if key not in sources:
            values[key] = value
    return values


def run_action(app: Flask, device: Device, action_id: str, value: Any) -> str | None:
    """Do what the scene says an action does. Returns why it could not, or None."""
    spec = (load_scene(device).get("actions") or {}).get(action_id)
    if not isinstance(spec, dict):
        return f"the scene names no action {action_id!r}"
    if "set" in spec:
        _hub(app).set_local(device.id, str(spec["set"]), value)
        return None
    service = spec.get("ha")
    if isinstance(value, bool) and spec.get("on") and spec.get("off"):
        service = spec["on"] if value else spec["off"]
    if not service or "." not in str(service):
        return f"action {action_id!r} has nothing to do"
    mod = _ha_module(app)
    if mod is None:
        return "Home Assistant is not configured"
    domain, name = str(service).split(".", 1)
    data = dict(spec.get("data") or {})
    if spec.get("entity_id"):
        data["entity_id"] = spec["entity_id"]
    if spec.get("value_key") and value is not None:
        # A slider's level or a thermostat's setpoint goes in the call's data.
        data[str(spec["value_key"])] = value
    try:
        mod.call_service(domain, name, data=data)
    except Exception as exc:
        return f"Home Assistant refused {service}: {exc}"
    return None


# -- device endpoints --------------------------------------------------------


def _sse(event: str, data: Any) -> str:
    return (
        f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'), ensure_ascii=False)}\n\n"
    )


def _events(app: Flask, device: Device) -> Iterator[str]:
    """The stream of one device: every value once, then what changes."""
    hub = _hub(app)
    q = hub.subscribe(device.id)
    sent: dict[str, str] = {}

    def changed() -> Iterator[str]:
        with app.app_context():
            values = resolve_values(app, device, load_scene(device))
        for key, value in values.items():
            mark = json.dumps(value, sort_keys=True)
            if sent.get(key) != mark:
                sent[key] = mark
                yield _sse("value", {"key": key, "value": value})

    try:
        # Something at once: the server sends the response's headers with the
        # first chunk, and a device waiting on them would give up.
        yield ":ok\n\n"
        yield from changed()
        # Every value has been said once: a device that woke to catch up can
        # go back to sleep after this.
        yield _sse("ready", {})
        last_write = time.monotonic()
        while True:
            try:
                item = q.get(timeout=_POLL_S)
            except queue.Empty:
                item = ("poll", None)
            if item is None:  # a newer stream of this device took over
                return
            event, data = item
            if event == "poll":
                wrote = False
                for chunk in changed():
                    wrote = True
                    yield chunk
                if wrote:
                    last_write = time.monotonic()
                elif time.monotonic() - last_write >= _KEEPALIVE_S:
                    last_write = time.monotonic()
                    yield ":ka\n\n"
                continue
            if event == "value":
                sent[data["key"]] = json.dumps(data["value"], sort_keys=True)
            if event == "scene":
                sent.clear()  # a new scene may bind keys the old one did not
            last_write = time.monotonic()
            yield _sse(event, data)
            if event == "scene":
                yield from changed()
                yield _sse("ready", {})
    finally:
        hub.unsubscribe(device.id, q)


def _scene_response(doc: dict[str, Any]) -> Response:
    """A scene as it was written: jsonify would sort its keys, and the editor
    shows the document to its author."""
    resp = Response(json.dumps(doc, ensure_ascii=False), mimetype="application/json")
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _device(device_id: str) -> tuple[Device | None, Response | None]:
    from app.rest_api import _auth_device

    return _auth_device(device_id)


@bp_device.get("/<device_id>/native/scene")
def get_scene(device_id: str) -> Response:
    device, err = _device(device_id)
    if err is not None or device is None:
        return err  # type: ignore[return-value]
    return _scene_response(load_scene(device))


@bp_device.get("/<device_id>/native/events")
def get_events(device_id: str) -> Response:
    device, err = _device(device_id)
    if err is not None or device is None:
        return err  # type: ignore[return-value]
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    resp = Response(_events(app_obj, device), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


def _poll_soon(app: Flask, device_id: str) -> None:
    """Have the device's stream read its sources now, and again shortly:
    Home Assistant reports a new state a moment after the call returns."""
    hub = _hub(app)
    hub.publish(device_id, "poll", None)
    for delay in (0.5, 1.5):
        timer = threading.Timer(delay, hub.publish, args=(device_id, "poll", None))
        timer.daemon = True
        timer.start()


@bp_device.post("/<device_id>/native/action")
def post_action(device_id: str) -> Response:
    device, err = _device(device_id)
    if err is not None or device is None:
        return err  # type: ignore[return-value]
    body = request.get_json(silent=True) or {}
    action_id = body.get("id")
    if not isinstance(action_id, str) or not action_id:
        return jsonify({"ok": False, "error": "the body needs an action id"}), 400  # type: ignore[return-value]
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    problem = run_action(app_obj, device, action_id, body.get("value"))
    _poll_soon(app_obj, device.id)
    if problem:
        current_app.logger.info("native: %s action %s: %s", device.id, action_id, problem)
        return jsonify({"ok": False, "error": problem}), 422  # type: ignore[return-value]
    return jsonify({"ok": True})


# -- admin: the editor -------------------------------------------------------


def _instance(device_id: str) -> Device:
    registry: DeviceRegistry | None = current_app.config.get("DEVICE_REGISTRY")
    device = registry.get(device_id) if registry is not None else None
    if device is None or device.kind_of is None:
        abort(404)
    return device


def _glass(device: Device) -> tuple[int, int, int]:
    """The preview's glass: width, height, and the renderer's kind of glass
    (0 lit, 1 four greys, 2 black and white). A native screen lies down, so
    the longer side is its width."""
    from app.panel import device_panel

    panel = device_panel(device)
    block = device.manifest.get("panel") or {}
    w = int(panel.w if panel is not None else block.get("w") or 800)
    h = int(panel.h if panel is not None else block.get("h") or 480)
    gamut = str(block.get("gamut") or getattr(panel, "gamut", "") or "")
    kind = 1 if "gray" in gamut or "grey" in gamut else 2 if gamut in ("bw", "mono", "bw_1") else 0
    return max(w, h), min(w, h), kind


@bp_admin.get("/<device_id>")
def editor(device_id: str) -> str:
    from app.panels_routes import appearance_options

    device = _instance(device_id)
    w, h, kind = _glass(device)
    return render_template(
        "native_editor.html",
        themes=appearance_options().get("themes", []),
        device_id=device.id,
        device_name=device.display_name,
        glass_w=w,
        glass_h=h,
        glass_kind=kind,
        enabled=device_enabled(device),
    )


@bp_admin.get("/<device_id>/scene.json")
def editor_scene(device_id: str) -> Response:
    device = _instance(device_id)
    return _scene_response(load_scene(device))


@bp_admin.put("/<device_id>/scene.json")
def editor_save(device_id: str) -> Response:
    device = _instance(device_id)
    raw = request.get_data(cache=False)
    if len(raw) > _SCENE_MAX_BYTES:
        return jsonify({"ok": False, "error": "the scene is too large"}), 413  # type: ignore[return-value]
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return jsonify({"ok": False, "error": "the scene is not JSON"}), 400  # type: ignore[return-value]
    problem = scene_problem(doc)
    if problem:
        return jsonify({"ok": False, "error": problem}), 400  # type: ignore[return-value]
    save_scene(device, doc)
    hub = _hub()
    hub.publish(device.id, "scene", {})
    return jsonify({"ok": True, "connected": hub.connected(device.id)})


@bp_admin.get("/<device_id>/values.json")
def editor_values(device_id: str) -> Response:
    device = _instance(device_id)
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    resp = jsonify(
        {
            "values": resolve_values(app_obj, device, load_scene(device)),
            "connected": _hub().connected(device.id),
            "firmware": _hub().firmware(device.id),
        }
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_admin.post("/<device_id>/values.json")
def editor_set_values(device_id: str) -> Response:
    """Set values this server holds itself. Keys with a source are refused:
    their value is Home Assistant's to say."""
    device = _instance(device_id)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "the body must be an object of values"}), 400  # type: ignore[return-value]
    sources = load_scene(device).get("sources") or {}
    hub = _hub()
    for key, value in body.items():
        if key not in sources:
            hub.set_local(device.id, str(key), value)
    return jsonify({"ok": True, "connected": hub.connected(device.id)})


@bp_admin.post("/<device_id>/enabled.json")
def editor_set_enabled(device_id: str) -> Response:
    """Turn this device's native screen on or off. It hears of it on its next
    heartbeat, and restarts into the other way of running."""
    device = _instance(device_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body.get("enabled"), bool):
        return jsonify({"ok": False, "error": "the body needs enabled: true or false"}), 400  # type: ignore[return-value]
    set_device_enabled(device, body["enabled"])
    return jsonify({"ok": True, "enabled": body["enabled"]})


@bp_admin.get("/<device_id>/entities.json")
def editor_entities(device_id: str) -> Response:
    """Home Assistant's entities, for the editor's picker. Empty when Home
    Assistant is not configured or does not answer."""
    _instance(device_id)
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    mod = _ha_module(app_obj)
    entities: list[dict[str, Any]] = []
    if mod is not None:
        try:
            states = mod.get_states()
        except Exception:
            current_app.logger.info("native: listing entities failed", exc_info=True)
            states = []
        for state in states:
            entity_id = str(state.get("entity_id") or "")
            if "." not in entity_id:
                continue
            attrs = state.get("attributes") or {}
            entities.append(
                {
                    "entity_id": entity_id,
                    "domain": entity_id.split(".", 1)[0],
                    "name": str(attrs.get("friendly_name") or entity_id),
                    "state": state.get("state"),
                    "unit": attrs.get("unit_of_measurement"),
                    "device_class": attrs.get("device_class"),
                }
            )
        entities.sort(key=lambda e: (e["domain"], e["name"].lower()))
    resp = jsonify({"configured": mod is not None, "entities": entities})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def register(app: Flask) -> None:
    app.config["NATIVE_HUB"] = NativeHub()
    app.register_blueprint(bp_device)
    app.register_blueprint(bp_admin)
