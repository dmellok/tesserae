"""Native devices (experimental): a device that draws its own screen.

A native device runs the tesserae-native renderer. Instead of a rendered
frame it takes a scene document (what is on each page, which values it
shows) and a stream of those values, and it sends back the actions a tap
asks for. This module is the server's side of that:

Device endpoints, with the device's bearer token::

    GET  /api/v1/device/<id>/native/scene    the scene document
    GET  /api/v1/device/<id>/native/image/<key>?w=&h=&inks=   a picture's pixels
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
    server holds itself (set from the editor, or by an action). Other sources:
    ``{"todo": entity}``, ``{"calendar": entity}``, ``{"forecast": entity}``,
    and ``{"picture": ...}`` for an album's cover, a camera's still, or a
    Tesserae dashboard or widget rendered as a picture (app/native_pictures.py).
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
import re
import secrets
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from flask import (
    Blueprint,
    Flask,
    abort,
    current_app,
    flash,
    has_app_context,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from werkzeug.wrappers import Response

from app import (
    experiments,
    native_convert,
    native_credits,
    native_kit,
    native_pictures,
    native_widgets,
)
from app.device_loader import Device, DeviceRegistry

bp_device = Blueprint("native_device", __name__, url_prefix="/api/v1/device")
bp_admin = Blueprint("native_admin", __name__, url_prefix="/devices/native")
# A shared panel's file behind a link (share_link): under /api/v1/, which the
# login gate lets through, since whoever scans the code has no session.
bp_shared = Blueprint("native_shared", __name__, url_prefix="/api/v1/shared-panel")
# The page the server's own browser opens to take a picture of a scene. Under
# /compose/ so the in-process renderer reaches it over loopback without a
# session, as it does a dashboard; each address also carries a ticket that is
# good for one render.
bp_preview = Blueprint("native_preview", __name__, url_prefix="/compose/_native")

EXPERIMENT = "native_screens"
_SCENE_FILE = "native_scene.json"
_STATE_FILE = "native.json"
# Keep an editor's revision check and the corresponding file replace together,
# including saves of the same panel from a linked screen.
_scene_lock = threading.RLock()
_SCENE_MAX_BYTES = 256 * 1024
# How often an open stream reads its Home Assistant sources again, and how
# often it writes a keepalive. The device reconnects after 60 s of silence.
_POLL_S = 2.0
_KEEPALIVE_S = 15.0

DEFAULT_SCENE: dict[str, Any] = {
    "scene": 0,
    # A page begun from this one has its holds worked out (native_kit.auto_map).
    "touches": "auto",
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
        self._cache: dict[str, tuple[float, Any]] = {}
        # Home Assistant's states as its event stream last said them, while a
        # session of it is up (None otherwise), the entities each device's
        # scene reads, and the thread that holds the session.
        self._live: dict[str, Any] | None = None
        self._watching: dict[str, set[str]] = {}
        self._watcher: threading.Thread | None = None
        # Scenes waiting to have their picture taken, by ticket.
        self._jobs: dict[str, dict[str, Any]] = {}

    def put_job(self, job: dict[str, Any]) -> str:
        ticket = secrets.token_urlsafe(18)
        with self._lock:
            self._jobs[ticket] = job
        return ticket

    def job(self, ticket: str) -> dict[str, Any] | None:
        with self._lock:
            return self._jobs.get(ticket)

    def drop_job(self, ticket: str) -> None:
        with self._lock:
            self._jobs.pop(ticket, None)

    def has_streams(self) -> bool:
        with self._lock:
            return bool(self._streams)

    def watch(self, device_id: str, entities: set[str]) -> None:
        with self._lock:
            self._watching[device_id] = entities

    def live_state(self, entity_id: str) -> tuple[bool, Any]:
        """(live, state): whether the event stream is up, and what it last
        said of an entity (None for one it has never named)."""
        with self._lock:
            if self._live is None:
                return False, None
            return True, self._live.get(entity_id)

    def live_snapshot(self, states: list[dict[str, Any]]) -> None:
        fresh = {str(s.get("entity_id")): s for s in states if isinstance(s, dict)}
        with self._lock:
            self._live = fresh
            devices = list(self._streams)
        for device_id in devices:
            self.publish(device_id, "poll", None)

    def live_change(self, entity_id: str, new_state: Any) -> None:
        """One entity changed. Only the devices whose scene reads it are told
        to look again: a busy Home Assistant says tens of these a second."""
        with self._lock:
            if self._live is None:
                return
            if isinstance(new_state, dict):
                self._live[entity_id] = new_state
            else:
                self._live.pop(entity_id, None)
            devices = [d for d, wanted in self._watching.items() if entity_id in wanted]
        if not devices:
            return
        for kind in ("todo", "calendar", "forecast"):  # read again, not from the cache
            self.forget(f"{kind}:{entity_id}")
        for device_id in devices:
            self.publish(device_id, "poll", None)

    def live_lost(self) -> None:
        with self._lock:
            self._live = None

    def ensure_watcher(self, run: Any) -> None:
        """Start the thread that holds the event stream, unless one is alive."""
        with self._lock:
            if self._watcher is not None and self._watcher.is_alive():
                return
            self._watcher = threading.Thread(target=run, name="native-ha-events", daemon=True)
            self._watcher.start()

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
                self._watching.pop(device_id, None)

    def publish(self, device_id: str, event: str, data: Any) -> None:
        with self._lock:
            q = self._streams.get(device_id)
        if q is not None:
            _offer(q, (event, data))

    def connected(self, device_id: str) -> bool:
        with self._lock:
            return device_id in self._streams

    def note_firmware(
        self, device_id: str, native: bool, store: bool | None, levels: int | None = None
    ) -> None:
        with self._lock:
            self._firmware[device_id] = {"native": native, "store": store}
            if native and type(levels) is int and levels in (2, 4, 16):
                self._firmware[device_id]["grayscale_levels"] = levels

    def firmware(self, device_id: str) -> dict[str, Any] | None:
        """What the device's last heartbeat said of itself, or None before one."""
        with self._lock:
            known = self._firmware.get(device_id)
            return dict(known) if known else None

    def local(self, device_id: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._local.get(device_id, {}))

    def cached(self, name: str, ttl_s: float, make: Any) -> Any:
        """A value that takes a call of its own to read, read at most once
        every `ttl_s`. What `make` raises is the caller's to handle; nothing is
        kept then."""
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(name)
            if hit is not None and hit[0] > now:
                return hit[1]
        value = make()
        with self._lock:
            self._cache[name] = (now + ttl_s, value)
            while len(self._cache) > 200:
                self._cache.pop(next(iter(self._cache)))
        return value

    def kept(self, name: str) -> bool:
        """True while something is kept under a name and has not run out."""
        with self._lock:
            hit = self._cache.get(name)
            return hit is not None and hit[0] > time.monotonic()

    def forget(self, prefix: str) -> None:
        with self._lock:
            for name in [n for n in self._cache if n.startswith(prefix)]:
                del self._cache[name]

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


def _state(device: Device) -> dict[str, Any]:
    try:
        doc = json.loads(_state_path(device).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_state(device: Device, doc: dict[str, Any]) -> None:
    path = _state_path(device)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def device_enabled(device: Device) -> bool:
    return _state(device).get("enabled") is True


def set_device_enabled(device: Device, enabled: bool) -> None:
    with _scene_lock:
        doc = _state(device)
        doc["enabled"] = bool(enabled)
        if not enabled:
            doc.pop("sent", None)
        _write_state(device, doc)


# -- control panels ----------------------------------------------------------
#
# A screen can have as many control panels as its owner likes, each a scene of
# its own with a name. One of them is the one the screen draws (the device's
# endpoints serve that one); the others wait. The first a device ever had is
# kept where its only one used to be (native_scene.json), under the id below,
# so an install from before there were several needs nothing moved.

_PANELS_DIR = "native_panels"
_THUMBS_DIR = "native_thumbs"
_FIRST_PANEL = "main"
_PANEL_NAME = "Control panel"
_PANEL_NAME_MAX = 60
_PANEL_ID = re.compile(r"[a-z0-9]{1,16}")


def _panel_file(device: Device, panel_id: str) -> Path:
    if panel_id == _FIRST_PANEL:
        return Path(device.data_dir) / _SCENE_FILE
    return Path(device.data_dir) / _PANELS_DIR / f"{panel_id}.json"


def panels(device: Device) -> list[dict[str, str]]:
    """The device's control panels, in the order they were made: id and name."""
    state = _state(device)
    listed = state.get("panels")
    if isinstance(listed, list):
        out = []
        for row in listed:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            if not _PANEL_ID.fullmatch(row["id"]):
                continue
            kept = {"id": row["id"], "name": str(row.get("name") or _PANEL_NAME)}
            # A panel that is on more than one screen: see "several screens".
            if isinstance(row.get("link"), str) and _PANEL_ID.fullmatch(row["link"]):
                kept["link"] = row["link"]
            out.append(kept)
        return out
    # From before there were several: the one scene, if there ever was one.
    if state.get("enabled") is True or _panel_file(device, _FIRST_PANEL).exists():
        return [{"id": _FIRST_PANEL, "name": _PANEL_NAME}]
    return []


def has_panel(device: Device, panel_id: str) -> bool:
    return any(p["id"] == panel_id for p in panels(device))


def active_panel(device: Device) -> str:
    """The id of the panel the screen draws. A device with none yet answers the
    first one's id, so its scene is the starting one until something is saved."""
    listed = [p["id"] for p in panels(device)]
    chosen = _state(device).get("active")
    if isinstance(chosen, str) and chosen in listed:
        return chosen
    return listed[0] if listed else _FIRST_PANEL


def _write_panels(device: Device, listed: list[dict[str, str]], active: str | None = None) -> None:
    doc = _state(device)
    doc["panels"] = listed
    if active is not None:
        doc["active"] = active
    _write_state(device, doc)


def _clean_name(name: Any) -> str:
    return " ".join(str(name or "").split())[:_PANEL_NAME_MAX]


def add_panel(device: Device, name: Any = "") -> str:
    """A new, empty control panel. Its id."""
    listed = panels(device)
    taken = {p["id"] for p in listed}
    panel_id = _FIRST_PANEL
    if panel_id in taken or _panel_file(device, panel_id).exists():
        panel_id = secrets.token_hex(4)
        while panel_id in taken:
            panel_id = secrets.token_hex(4)
    active = active_panel(device) if listed else panel_id
    listed.append({"id": panel_id, "name": _clean_name(name) or _PANEL_NAME})
    _write_panels(device, listed, active)
    return panel_id


def rename_panel(device: Device, panel_id: str, name: Any) -> bool:
    clean = _clean_name(name)
    listed = panels(device)
    for row in listed:
        if row["id"] == panel_id and clean:
            row["name"] = clean
            _write_panels(device, listed, active_panel(device))
            return True
    return False


def show_panel(device: Device, panel_id: str) -> bool:
    """Make this the panel the screen draws."""
    listed = panels(device)
    if not any(p["id"] == panel_id for p in listed):
        return False
    with _scene_lock:
        _write_panels(device, listed, panel_id)
        clear_sent(device)
    return True


def delete_panel(device: Device, panel_id: str) -> bool:
    """Forget a panel and its scene. When it was the one on the screen the
    first of the rest takes its place; with none left the screen goes back to
    showing dashboards."""
    listed = panels(device)
    if not any(p["id"] == panel_id for p in listed):
        return False
    was_active = active_panel(device) == panel_id
    rest = [p for p in listed if p["id"] != panel_id]
    with contextlib.suppress(OSError):
        _panel_file(device, panel_id).unlink()
    _drop_thumbs(device, panel_id)
    doc = _state(device)
    doc["panels"] = rest
    if isinstance(doc.get("timetable"), list):
        doc["timetable"] = [
            r for r in doc["timetable"] if not (isinstance(r, dict) and r.get("show") == panel_id)
        ]
    if was_active:
        doc["active"] = rest[0]["id"] if rest else _FIRST_PANEL
    if not rest:
        doc["enabled"] = False
    _write_state(device, doc)
    return True


# -- a panel on several screens ----------------------------------------------
#
# A control panel is kept with a screen, but it need not stay on the one it
# was made for. Putting it on another screen gives that screen a panel of its
# own with the same scene, and the two carry the same link: a save or a new
# name on one reaches every screen that has it. Which panel a screen draws,
# its timetable and the values the server holds stay each screen's own.


def _instances() -> list[Device]:
    registry: DeviceRegistry | None = current_app.config.get("DEVICE_REGISTRY")
    return [d for d in (registry.all() if registry is not None else []) if d.kind_of is not None]


def _link(device: Device, panel_id: str) -> str | None:
    return next((p.get("link") for p in panels(device) if p["id"] == panel_id), None)


def linked_panels(device: Device, panel_id: str) -> list[tuple[Device, str]]:
    """The other screens this panel is on, each with the panel's id there."""
    link = _link(device, panel_id)
    if not link:
        return []
    out = []
    for other in _instances():
        if other.id == device.id:
            continue
        there = next((p["id"] for p in panels(other) if p.get("link") == link), None)
        if there is not None:
            out.append((other, there))
    return out


def _carry_assets(src: Device, dst: Device, doc: dict[str, Any]) -> None:
    """Copy the uploaded pictures a scene names from one screen's to another's."""
    import shutil

    folder = assets_dir(src)
    if src.id == dst.id or not folder.is_dir():
        return
    text = json.dumps(doc)
    for held in folder.iterdir():
        if held.name in text and not (assets_dir(dst) / held.name).exists():
            assets_dir(dst).mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                shutil.copyfile(held, assets_dir(dst) / held.name)


def put_on_screen(device: Device, panel_id: str, other: Device) -> str:
    """Put a screen's panel on another screen too. The panel's id there."""
    for there, its_id in linked_panels(device, panel_id):
        if there.id == other.id:
            return its_id
    listed = panels(device)
    row = next(p for p in listed if p["id"] == panel_id)
    if "link" not in row:
        row["link"] = secrets.token_hex(6)
        _write_panels(device, listed, active_panel(device))
    doc = load_scene(device, panel_id)
    new_id = add_panel(other, row["name"])
    theirs = panels(other)
    for p in theirs:
        if p["id"] == new_id:
            p["link"] = row["link"]
    _write_panels(other, theirs, active_panel(other))
    save_scene(other, doc, new_id)
    _carry_assets(device, other, doc)
    return new_id


def save_linked(device: Device, doc: dict[str, Any], panel_id: str) -> list[Device]:
    """Save a scene on every other screen its panel is on. The screens that
    draw it, which are the ones to tell."""
    drawing = []
    for other, its_id in linked_panels(device, panel_id):
        save_scene(other, doc, its_id)
        _carry_assets(device, other, doc)
        if active_panel(other) == its_id:
            drawing.append(other)
    return drawing


def screens_of(device: Device, panel_id: str) -> list[dict[str, Any]]:
    """Every screen a control panel can be on, for the editor's list: whether
    this panel is on it, whether it is what the screen draws, and where its
    editor is there."""
    there = {other.id: its_id for other, its_id in linked_panels(device, panel_id)}
    rows = []
    for other in _instances():
        here = other.id == device.id
        its_id = panel_id if here else there.get(other.id)
        if its_id is None and not can_draw(other):
            continue
        w, h, _kind = _glass(other)
        rows.append(
            {
                "id": other.id,
                "name": other.display_name,
                "here": here,
                "on": its_id is not None,
                "shown": its_id is not None and panel_shown(other, its_id),
                "w": w,
                "h": h,
                "url": url_for("native_admin.editor", device_id=other.id, panel=its_id)
                if its_id is not None
                else None,
                "show_url": url_for("native_admin.panel_show", device_id=other.id, panel_id=its_id)
                if its_id is not None
                else None,
            }
        )
    rows.sort(key=lambda r: (not r["here"], str(r["name"]).lower()))
    return rows


def panel_shown(device: Device, panel_id: str) -> bool:
    """True when the screen is set to draw its own page and this is the one."""
    return device_enabled(device) and active_panel(device) == panel_id


def _has_face(scene: dict[str, Any]) -> bool:
    sources = scene.get("sources")
    return isinstance(sources, dict) and any(
        "_nw_" in key
        and isinstance(src, dict)
        and isinstance(spec := src.get("picture", src), dict)
        and bool(spec.get("widget"))
        for key, src in sources.items()
    )


def usage(settings: Any, instances: list[Any]) -> dict[str, bool]:
    """Only yes/no facts about active native screens, never their content."""
    on = bool(experiments.resolve(settings, EXPERIMENT))
    used = custom = face = False
    for device in instances if on else []:
        try:
            if not device_enabled(device):
                continue
            used = True
            active = load_scene(device)
            face = face or _has_face(active)
            pages = active.get("pages") or []
            if any(
                isinstance(p, dict) and (p.get("root") or {}).get("type") != "grid" for p in pages
            ):
                custom = True
        except Exception:
            continue
    return {"native_on": on, "native": used, "native_custom": custom, "native_face": face}


def can_draw(device: Device) -> bool:
    """A device a control panel can be made for: one whose hardware has a touch
    screen, one whose firmware has said it draws its own screen, or one that
    was set to before."""
    if device.kind_of is None:
        return False
    if device.manifest.get("touch") or _state_path(device).exists():
        return True
    known = _hub().firmware(device.id)
    return bool(known and known.get("native"))


def panels_of(device: Device) -> list[dict[str, Any]]:
    """A device's control panels as the Dashboards list shows them: empty when
    no scene was ever saved for it and it is not set to draw one."""
    long_side, short_side, kind = _glass(device)
    rows = []
    for panel in panels(device):
        scene = load_scene(device, panel["id"])
        pages = scene.get("pages")
        upright = scene.get("orientation") == "portrait"
        rows.append(
            {
                "id": panel["id"],
                "name": panel["name"],
                "url": url_for("native_admin.editor", device_id=device.id, panel=panel["id"]),
                "enabled": panel_shown(device, panel["id"]),
                "pages": len(pages) if isinstance(pages, list) else 0,
                "thumb": url_for(
                    "native_admin.panel_thumb_png",
                    device_id=device.id,
                    panel=panel["id"],
                    v=f"{kind}-{scene_mark(device, panel['id'])}",
                ),
                "w": short_side if upright else long_side,
                "h": long_side if upright else short_side,
            }
        )
    return rows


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
    hub.note_firmware(
        device_id,
        "native" in body,
        store if isinstance(store, bool) else None,
        body.get("native_grayscale_levels"),
    )


def status_native(device: Device) -> bool | None:
    """What a heartbeat's config says under ``native``, or None to leave the
    key out. A device that was never turned on is told nothing, as before this
    existed. One that was is told the truth every time, so turning the
    experiment off brings it back to rendered frames."""
    if not _state_path(device).exists():
        return None
    return is_on() and device_enabled(device)


# -- how often a sleeping screen wakes ---------------------------------------

# A screen drawing a scene wakes to ask for new values, and each wake is a few
# seconds of Wi-Fi: once a minute through a night took a tenth of a Sticky's
# battery. A tap wakes it anyway and it reads the values then, so it need not
# come back often by itself. The scene may say how often ("wake_every",
# seconds); a scene with a clock on it comes back each minute to keep the time.
WAKE_DEFAULT_S = 900
WAKE_CLOCK_S = 60
WAKE_MIN_S = 30
WAKE_MAX_S = 24 * 60 * 60


def _has_clock(node: Any) -> bool:
    if isinstance(node, dict):
        return node.get("type") == "clock" or any(_has_clock(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_clock(v) for v in node)
    return False


def wake_every_s(scene: dict[str, Any]) -> int:
    """Seconds a sleeping screen showing this scene stays asleep between wakes."""
    asked = scene.get("wake_every")
    if isinstance(asked, (int, float)) and not isinstance(asked, bool) and asked > 0:
        return int(min(max(asked, WAKE_MIN_S), WAKE_MAX_S))
    # The System 7 look has the time in its menu bar on every page.
    clock = scene.get("look") == "os7" or _has_clock(scene.get("pages"))
    return WAKE_CLOCK_S if clock else WAKE_DEFAULT_S


# -- scenes ----------------------------------------------------------------


# Pictures and logos uploaded for a device's pages, kept beside its scene.
_ASSETS_DIR = "native_assets"
_ASSET_MAX_BYTES = 2 * 1024 * 1024


def assets_dir(device: Device) -> Path:
    return Path(device.data_dir) / _ASSETS_DIR


def save_asset(device: Device, raw: bytes) -> str | None:
    """Keep an uploaded picture, as PNG, under a name made from what it is (so
    the same picture twice is one file). None when it is not a picture."""
    import hashlib
    import io

    from PIL import Image

    try:
        opened = Image.open(io.BytesIO(raw))
        opened.load()
        img = opened.convert("RGBA")
    except Exception:
        return None
    img.thumbnail((1600, 1600))
    out = io.BytesIO()
    img.save(out, format="PNG")
    name = hashlib.sha256(out.getvalue()).hexdigest()[:16] + ".png"
    folder = assets_dir(device)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(out.getvalue())
    return name


def _scene_path(device: Device, panel_id: str | None = None) -> Path:
    """Where a panel's scene is kept. With no panel named, the one the screen
    draws: that is what the device's own endpoints ask for."""
    return _panel_file(device, panel_id or active_panel(device))


def load_scene(device: Device, panel_id: str | None = None) -> dict[str, Any]:
    try:
        doc = json.loads(_scene_path(device, panel_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_SCENE
    return doc if isinstance(doc, dict) else DEFAULT_SCENE


def scene_mark(device: Device, panel_id: str | None = None) -> int:
    """A number that changes whenever the saved scene does, whoever saved it:
    an open editor watches it to follow a page an agent is writing."""
    try:
        return _scene_path(device, panel_id).stat().st_mtime_ns
    except OSError:
        return 0


def scene_problem(doc: Any) -> str | None:
    """Why a document is not a scene, or None. The renderer is lenient about
    the rest (a type it does not know is left out), so this checks only what
    it refuses."""
    if not isinstance(doc, dict):
        return "the scene must be a JSON object"
    pages = doc.get("pages")
    if not isinstance(pages, list) or not pages:
        return "the scene has no pages"
    for name in ("sources", "actions", "data", "keys", "sent"):
        if name in doc and not isinstance(doc[name], dict):
            return f"{name} must be an object"
    return None


def save_scene(device: Device, doc: dict[str, Any], panel_id: str | None = None) -> None:
    with _scene_lock:
        _write_scene(device, doc, panel_id or active_panel(device))


def _write_scene(device: Device, doc: dict[str, Any], panel_id: str) -> None:
    path = _panel_file(device, panel_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    # A first save is what makes a panel: it is listed from now on.
    listed = panels(device)
    if not any(p["id"] == panel_id for p in listed):
        listed.append({"id": panel_id, "name": _PANEL_NAME})
        _write_panels(device, listed, active_panel(device) if len(listed) > 1 else panel_id)
    elif not isinstance(_state(device).get("panels"), list):
        _write_panels(device, listed, active_panel(device))


# A panel's picture for the Dashboards list: drawn once for each saved state
# of its scene and kept beside it.
_THUMB_W = 480
# One at a time: a list with several panels asks for all their pictures at
# once, and each is a render in the server's own browser.
_THUMB_LOCK = threading.Lock()


def _thumb_path(device: Device, panel_id: str) -> Path:
    mark = scene_mark(device, panel_id)
    return Path(device.data_dir) / _THUMBS_DIR / f"{panel_id}-{_glass(device)[2]}-{mark}.png"


def _drop_thumbs(device: Device, panel_id: str, keep: Path | None = None) -> None:
    folder = Path(device.data_dir) / _THUMBS_DIR
    for old in folder.glob(f"{panel_id}-*.png") if folder.is_dir() else []:
        if old != keep:
            with contextlib.suppress(OSError):
                old.unlink()


def panel_thumb(app: Flask, device: Device, panel_id: str) -> bytes:
    """A small PNG of a panel's first page, from the kept one when the scene
    has not changed since it was drawn."""
    import io

    from PIL import Image

    path = _thumb_path(device, panel_id)
    with _THUMB_LOCK:
        try:
            return path.read_bytes()
        except OSError:
            pass
        png = render_preview(app, device, load_scene(device, panel_id))
        img = Image.open(io.BytesIO(png)).convert("RGB")
        if img.width > _THUMB_W:
            img = img.resize((_THUMB_W, max(1, round(img.height * _THUMB_W / img.width))))
        out = io.BytesIO()
        img.save(out, format="PNG", optimize=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(out.getvalue())
        _drop_thumbs(device, panel_id, keep=path)
        return out.getvalue()


# -- a screen's timetable ------------------------------------------------------
#
# What a screen draws can change by the clock: a panel for the day, another for
# the evening, its dashboards overnight. Each entry is a time of day, the days
# of the week it holds on (0 is Monday; none means every day), and what the
# screen is to show from then: one of its panels, or its dashboards. An entry
# acts once, as its time passes; what is chosen by hand in between stands until
# the next entry. A time that passes while the server is not running is missed.

TIMETABLE_DASHBOARDS = "dashboards"
_TIMETABLE_MAX = 24
_TIMETABLE_AT = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def timetable(device: Device) -> list[dict[str, Any]]:
    """The device's entries, in order of their time: {"id", "at": "HH:MM",
    "days": [0..6], "show": a panel's id or "dashboards"}."""
    rows = _state(device).get("timetable")
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not _TIMETABLE_AT.fullmatch(str(row.get("at"))):
            continue
        days = sorted({d for d in row.get("days") or [] if isinstance(d, int) and 0 <= d <= 6})
        out.append(
            {
                "id": str(row.get("id") or ""),
                "at": str(row["at"]),
                "days": days,
                "show": str(row.get("show") or TIMETABLE_DASHBOARDS),
            }
        )
    return sorted(out, key=lambda r: (r["at"], r["id"]))


_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def timetable_of(device: Device) -> list[dict[str, str]]:
    """The timetable as the Dashboards list shows it: when, and what then."""
    names = {p["id"]: p["name"] for p in panels(device)}
    rows = []
    for row in timetable(device):
        days = row["days"]
        if not days or len(days) == 7:
            when = "every day"
        elif days == [0, 1, 2, 3, 4]:
            when = "weekdays"
        elif days == [5, 6]:
            when = "weekends"
        else:
            when = ", ".join(_DAY_NAMES[d] for d in days)
        what = (
            "Dashboards"
            if row["show"] == TIMETABLE_DASHBOARDS
            else names.get(row["show"], "a panel that is gone")
        )
        rows.append(
            {"id": row["id"], "at": row["at"], "when": when, "what": what, "show": row["show"]}
        )
    return rows


def _write_timetable(device: Device, rows: list[dict[str, Any]]) -> None:
    doc = _state(device)
    if rows:
        doc["timetable"] = rows
    else:
        doc.pop("timetable", None)
    _write_state(device, doc)


def add_timetable_entry(device: Device, at: Any, days: Any, show: Any) -> str | None:
    """Add an entry. Why it could not be added, or None."""
    at = str(at or "").strip()
    if not _TIMETABLE_AT.fullmatch(at):
        return "the time must be HH:MM"
    show = str(show or "")
    if show != TIMETABLE_DASHBOARDS and not has_panel(device, show):
        return "pick one of this screen's control panels, or its dashboards"
    rows = timetable(device)
    if len(rows) >= _TIMETABLE_MAX:
        return "that is as many entries as a screen can have"
    clean: list[int] = []
    for d in days or []:
        with contextlib.suppress(TypeError, ValueError):
            if 0 <= int(d) <= 6:
                clean.append(int(d))
    rows.append({"id": secrets.token_hex(4), "at": at, "days": sorted(set(clean)), "show": show})
    _write_timetable(device, rows)
    return None


def drop_timetable_entry(device: Device, entry_id: str) -> bool:
    rows = timetable(device)
    kept = [r for r in rows if r["id"] != entry_id]
    if len(kept) == len(rows):
        return False
    _write_timetable(device, kept)
    return True


def _timetable_due(rows: list[dict[str, Any]], after: Any, now: Any) -> dict[str, Any] | None:
    """The entry whose time passed last in (after, now], both local times."""
    from datetime import datetime, timedelta

    best: tuple[datetime, dict[str, Any]] | None = None
    day = after.date()
    while day <= now.date():
        for row in rows:
            if row["days"] and day.weekday() not in row["days"]:
                continue
            hh, mm = (int(x) for x in row["at"].split(":"))
            at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=now.tzinfo)
            if after < at <= now and (best is None or at >= best[0]):
                best = (at, row)
        day += timedelta(days=1)
    return best[1] if best else None


def apply_timetable_entry(device: Device, row: dict[str, Any]) -> bool:
    """Do what an entry says. False when it names a panel that is gone."""
    if row["show"] == TIMETABLE_DASHBOARDS:
        if device_enabled(device):
            set_device_enabled(device, False)
        return True
    if not show_panel(device, row["show"]):
        return False
    set_device_enabled(device, True)
    _hub().publish(device.id, "scene", {})
    return True


def timetable_tick(app: Flask, after: Any, now: Any) -> int:
    """Act on every screen's entries whose time passed in (after, now]. How
    many screens changed what they show."""
    changed = 0
    with app.app_context():
        registry: DeviceRegistry | None = app.config.get("DEVICE_REGISTRY")
        if registry is None or not is_on():
            return 0
        for device in registry.all():
            try:
                rows = timetable(device) if _state_path(device).exists() else []
                row = _timetable_due(rows, after, now) if rows else None
                if row is not None and apply_timetable_entry(device, row):
                    changed += 1
                    app.logger.info("native: %s shows %s by its timetable", device.id, row["show"])
            except Exception:
                app.logger.exception("native: timetable of %s failed", device.id)
    return changed


def _timetable_now(app: Flask) -> Any:
    """The time the timetable goes by: the server's own zone, as dashboards use."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.push import resolve_render_timezone_id

    with app.app_context():
        zone = resolve_render_timezone_id(app.config["SETTINGS_STORE"])
    return datetime.now(ZoneInfo(zone)) if zone else datetime.now().astimezone()


class _TimetableLoop:
    """Watches the clock for every screen's timetable, in a thread of its own.
    It holds the app weakly and stops when asked (app.background_loops), so an
    app that is torn down is not kept alive by it."""

    def __init__(self, app: Flask) -> None:
        import weakref

        self._app = weakref.ref(app)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="native-timetable")

    def start(self) -> None:
        from app import background_loops

        background_loops.track(self)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        app = self._app()
        if app is None:
            return
        after = _timetable_now(app)
        del app
        while not self._stop.wait(20):
            app = self._app()
            if app is None:
                return
            try:
                now = _timetable_now(app)
                # A clock set back, or a long stall: start again from now.
                if now < after or (now - after).total_seconds() > 3600:
                    after = now
                else:
                    timetable_tick(app, after, now)
                    after = now
            except Exception:
                app.logger.exception("native: timetable tick failed")
            del app


def start_timetable(app: Flask) -> None:
    _TimetableLoop(app).start()


# -- a picture sent to a screen that draws its own page -------------------------
#
# A screen drawing a control panel fetches no frames, so something sent to it
# from the Send page would never be seen. It is shown instead over the panel,
# on the whole glass, and leaves by itself or at a touch: the scene the device
# is handed carries one more alert, a picture, for as long as it is to be seen.
# The panel's own scene is not changed. What "as long" and "a touch" mean is
# the panel's to say, under "sent":
#   {"for": seconds (0: until it is closed), "close": "tap" | "double" | "none"}

SENT_PICTURE = "_sent"
SENT_CLOSE = "_sent.close"
# What a lit screen's own sheet sends: the panel chosen there, the level its
# light was set to (a share of what the scene's "rest" allows), how firm a
# touch is taken, and whether the ring where the glass is touched shows.
SHEET_PANEL = "_panel"
SHEET_LIGHT = "_light"
SHEET_LIGHT_LEAST = 10
SHEET_TOUCH = "_touch"
SHEET_TOUCHES = ("light", "normal", "firm")
SHEET_TOUCH_RING = "_touch_ring"
SENT_FOR_S = 60
_SENT_CLOSES = ("tap", "double", "none")
# After its time on the glass, a little longer before the scene goes back, so
# the device's own timer puts the picture away first and the page under it is
# not built twice.
_SENT_GRACE_S = 5


def sent_rules(scene: dict[str, Any]) -> tuple[int, str]:
    """How long a sent picture stays (seconds, 0 for until it is closed) and
    which touch closes it, as a panel's scene says or the usual."""
    rules = scene.get("sent")
    rules = rules if isinstance(rules, dict) else {}
    try:
        stays = max(0, int(rules.get("for", SENT_FOR_S)))
    except (TypeError, ValueError):
        stays = SENT_FOR_S
    close = str(rules.get("close")) if rules.get("close") in _SENT_CLOSES else "tap"
    if not stays and close == "none":
        stays = SENT_FOR_S  # something has to end it
    return stays, close


def sent_size(device: Device) -> tuple[int, int]:
    """The glass as the panel this screen draws lies on it, width and height:
    what a picture sent to it is fitted to."""
    long_side, short_side, _kind = _glass(device)
    if load_scene(device).get("orientation") == "portrait":
        return short_side, long_side
    return long_side, short_side


def show_sent(device: Device, raw: bytes, *, stays_s: int | None = None) -> bool:
    """Show a picture over the panel this screen draws. False when the screen
    is not drawing one (it shows frames, and gets the picture that way) or the
    bytes are not a picture. `stays_s` is how long this one stays (the Send
    page's "Hold for"); without it, as long as the panel's scene says."""
    if not (is_on() and device_enabled(device)):
        return False
    name = save_asset(device, raw)
    if name is None:
        return False
    with _scene_lock:
        doc = _state(device)
        if doc.get("enabled") is not True:
            return False
        sent: dict[str, Any] = {"file": name, "at": time.time(), "id": secrets.token_hex(8)}
        if stays_s and stays_s > 0:
            sent["for"] = int(stays_s)
        doc["sent"] = sent
        _write_state(device, doc)
    hub = _hub()
    hub.forget(f"picture:{device.id}:{SENT_PICTURE}:")
    hub.publish(device.id, "scene", {})
    return True


def clear_sent(device: Device, *, action: str | None = None) -> bool:
    with _scene_lock:
        doc = _state(device)
        sent = doc.get("sent")
        if not isinstance(sent, dict):
            return False
        # A tap on the previous picture can arrive after a newer send.
        if action is not None and action != _sent_close_action(sent):
            return False
        del doc["sent"]
        _write_state(device, doc)
        return True


def _sent_close_action(sent: dict[str, Any]) -> str:
    # Pictures queued by older servers still use the unqualified action.
    return f"{SENT_CLOSE}.{sent['id']}" if sent.get("id") else SENT_CLOSE


def _sent_stays(sent: dict[str, Any], scene: dict[str, Any]) -> tuple[int, str]:
    """How long this sent picture stays and which touch closes it: its own
    time when the send gave one, else the scene's."""
    stays, close = sent_rules(scene)
    own = sent.get("for")
    if isinstance(own, int) and own > 0:
        stays = own
    return stays, close


def _sent_now(device: Device, *, seen: bool = False) -> dict[str, Any] | None:
    """The picture waiting to be shown or showing, or None. Its time counts
    from when the device was first handed it (`seen`), not from the send: a
    screen asleep at the time still gets its full look."""
    with _scene_lock:
        doc = _state(device)
        sent = doc.get("sent")
        if not isinstance(sent, dict) or not sent.get("file"):
            return None
        stays, _close = _sent_stays(sent, load_scene(device))
        shown = sent.get("shown")
        if isinstance(shown, int | float) and stays and time.time() > shown + stays + _SENT_GRACE_S:
            clear_sent(device)
            return None
        if seen and shown is None:
            sent["shown"] = time.time()
            _write_state(device, doc)
        return sent


def sent_is_over(device: Device) -> bool:
    """True, once, when a sent picture's time has just run out: the device is
    then told its scene changed."""
    had = isinstance(_state(device).get("sent"), dict)
    return had and _sent_now(device) is None


def device_scene(device: Device, *, seen: bool = False) -> dict[str, Any]:
    """The scene as the device is handed it: the panel it draws, and over it
    a picture that was sent, while there is one."""
    # Which of the screen's panels this is: a screen handed another one brings
    # its light up from dark, and one handed the same panel again (a save)
    # does not. Keys beginning with an underscore are the server's.
    scene = {**load_scene(device), "_panel": active_panel(device)}
    native_kit.guard_lock_tiles(scene)
    # For the sheet a lit screen pulls down from its top edge: its name, its
    # panels to choose from, and how bright a hand last set it there.
    name = " ".join(str(getattr(device, "name", "") or "").split())
    if name:
        scene["_name"] = name[:40]
    listed = panels(device)
    if len(listed) > 1:
        scene["_panels"] = [{"id": p["id"], "name": p["name"]} for p in listed]
    scene["_credits"] = native_credits.shown()
    kept = _state(device)
    light = kept.get("light")
    if isinstance(light, int) and not isinstance(light, bool) and SHEET_LIGHT_LEAST <= light < 100:
        scene["light"] = light
    # And how firm a touch is taken there, and whether the ring where the glass
    # is touched shows. What a hand chose wins over what the scene says; Normal
    # and off are the renderer's own, said by leaving the key out.
    touch = kept.get("touch")
    if touch in ("light", "firm"):
        scene["touch"] = touch
    elif touch == "normal":
        scene.pop("touch", None)
    ring = kept.get("touch_ring")
    if ring is True:
        scene["touch_ring"] = True
    elif ring is False:
        scene.pop("touch_ring", None)
    # And how the glass hangs, for a lit screen that is turned: its firmware
    # lays the page out for that and turns the picture and the touches.
    if device_turn(device):
        scene["_turn"] = device_turn(device)
    sent = _sent_now(device, seen=seen)
    if sent is None:
        return scene
    stays, close = _sent_stays(sent, scene)
    scene = dict(json.loads(json.dumps(scene)))
    for name in ("sources", "data", "actions"):
        if not isinstance(scene.get(name), dict):
            scene[name] = {}
    # The renderer remembers dismissed alerts by their while/is/title, and
    # keeps data across reloads. Use one word for the alert and its picture
    # on both the scene and value stream, unique even for a repeated file.
    word = sent.get("id") or f"{sent['file']}:{sent.get('at', 0)}"
    scene["sources"][SENT_PICTURE] = {"picture": {"file": sent["file"]}}
    scene["data"][SENT_PICTURE] = word
    alert: dict[str, Any] = {
        "while": SENT_PICTURE,
        "is": word,
        "kind": "page",
        "bare": True,
        "close": close,
        "action": _sent_close_action(sent),
        "node": {"type": "image", "bind": SENT_PICTURE, "frame": False},
    }
    if stays:
        alert["for"] = stays
    alerts = scene.get("alerts")
    scene["alerts"] = [*(alerts if isinstance(alerts, list) else []), alert]
    return scene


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


# How long the sources that take a call of their own are good for.
_SLOW_TTL_S = {"todo": 20.0, "calendar": 300.0, "forecast": 900.0, "history": 300.0}


# When each lingering source was last found to be going on, by the source itself.
_LAST_GOING_ON: dict[str, float] = {}


def _going_on(source: dict[str, Any], value: Any) -> bool | None:
    """Whether something is going on, for a tile that is only shown while it
    is (a live stack's "while"). None when the source asks no such thing.

    ``on_states``: the state is one of these words. ``off_states``: it is
    anything but these (and the entity has a state at all). ``above`` /
    ``below``: a number past a mark. ``linger``: seconds it stays true after it
    stops, so a player that is paused for a moment does not leave the glass."""
    live: bool | None = None
    if isinstance(source.get("on_states"), list):
        live = str(value) in {str(s) for s in source["on_states"]}
    elif isinstance(source.get("off_states"), list):
        live = value is not None and str(value) not in {str(s) for s in source["off_states"]}
    elif "above" in source or "below" in source:
        live = False
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            above, below = source.get("above"), source.get("below")
            live = (above is None or value > float(above)) and (
                below is None or value < float(below)
            )
    if live is None:
        return None
    linger = source.get("linger")
    if isinstance(linger, (int, float)) and linger > 0:
        key = json.dumps(source, sort_keys=True)
        now = time.monotonic()
        if live:
            _LAST_GOING_ON[key] = now
        elif now - _LAST_GOING_ON.get(key, -1e9) < float(linger):
            live = True
    return live


def _source_value(
    app: Flask, mod: Any | None, source: dict[str, Any], states: dict[str, Any] | None = None
) -> tuple[bool, Any]:
    """One source's value now: (known, value). Not known means "leave the
    device with what it shows".

    What is fetched is cached as it came, and a source's "convert" is done
    after the cache, so two keys that read one widget two ways share a fetch.
    A widget's or an address's convert is done inside ``widget_value``,
    before its "count" and "rows"; every other kind's here, last."""
    known, value = _read_source(app, mod, source, states)
    if (
        known
        and "convert" in source
        and not any(kind in source for kind in ("picture", "widget", "json"))
    ):
        value = native_convert.convert(value, source["convert"], zone=native_pictures.app_zone(app))
    return known, value


def widget_read(
    app: Flask, key: str, options: dict[str, Any], every: float
) -> tuple[Any, str, str | None]:
    """The picture and the text beside it come from the same reading."""
    name = f"widget:{key}:{json.dumps(options, sort_keys=True)}"
    result: tuple[Any, str, str | None] = _hub(app).cached(
        name, max(30.0, float(every)), lambda: native_pictures.widget_probe(app, key, options)
    )
    return result


def _read_source(
    app: Flask, mod: Any | None, source: dict[str, Any], states: dict[str, Any] | None = None
) -> tuple[bool, Any]:
    """A source's value as read, before its "convert" (but a widget's and an
    address's with it: see ``_source_value``)."""
    hub = _hub(app)
    if "picture" in source:
        word = native_pictures.picture_word(app, source)
        return word is not None, word
    if "widget" in source:
        # What one of Tesserae's widgets fetches: its data, not a picture of it.
        key = str(source.get("widget") or "")
        options = source.get("options") if isinstance(source.get("options"), dict) else {}
        every = max(30.0, float(source.get("every") or 300))
        data, state, _ = widget_read(app, key, options or {}, every)
        if "native_bytes" in source and state != "live":
            return True, None
        if state == "error":
            return False, None
        return True, native_pictures.widget_value(data, source, zone=native_pictures.app_zone(app))
    if "json" in source:
        # A public web API's answer: one fetch feeds every key that reads the address.
        url = str(source.get("json") or "")
        every = max(60.0, float(source.get("every") or 600))
        if hub.kept(f"wait:{url}"):
            return False, None
        try:
            answer = hub.cached(f"json:{url}", every, lambda: native_pictures.json_from(url))
            if answer in ({}, [], None):
                # Nothing yet (an API still working its figures out says so with
                # an empty answer): ask again in a minute, not after the full
                # wait, and not on every look in between either.
                hub.forget(f"json:{url}")
                hub.cached(f"wait:{url}", 60.0, lambda: True)
                return False, None
        except Exception:
            app.logger.info("native: %s did not answer", url.split("?")[0], exc_info=True)
            return False, None
        return True, native_pictures.widget_value(
            answer, source, zone=native_pictures.app_zone(app)
        )
    if "palette" in source:
        # The colours of an cover_entity's picture, worked out once a picture: the
        # word that names the picture names its palette too.
        of = source.get("palette") or {}
        cover_entity = str(of.get("ha") or "")
        word = (
            native_pictures.picture_word(app, {"picture": {"ha": cover_entity}})
            if cover_entity
            else None
        )
        if word is None:
            return False, None
        made = hub.cached(
            f"palette:{cover_entity}:{word}",
            3600.0,
            lambda: native_pictures.cover_palette(app, cover_entity),
        )
        return made is not None, made
    days = int(source.get("days") or 2)
    readers = {
        "todo": lambda e: native_pictures.todo_items(app, e),
        "calendar": lambda e: native_pictures.calendar_events(app, e, days),
        "forecast": lambda e: native_pictures.forecast_days(app, e),
        "history": lambda e: native_pictures.history_value(app, e, source),
    }
    for kind, read in readers.items():
        entity = source.get(kind)
        if entity:
            if mod is None:
                return False, None
            name = f"{kind}:{entity}:{source.get('hours')}:{source.get('points')}"
            if kind == "history":
                # Held within bounds, and the detailed form kept apart from the list.
                hours, points, detail = native_pictures.history_window(source)
                name = f"history:{entity}:{hours}:{points}" + (":detail" if detail else "")
            return True, hub.cached(name, _SLOW_TTL_S[kind], lambda e=str(entity), r=read: r(e))
    entity = source.get("ha")
    if not entity or mod is None:
        return False, None
    # From the event stream while it is up, so a change is on the glass as
    # soon as Home Assistant says it; otherwise asked for.
    # Reuse the same reading across a tile, its attributes and its hold page.
    eid = str(entity)
    if states is None:
        states = {}
    if eid not in states:
        live, state = hub.live_state(eid)
        states[eid] = state if live else mod.get_state(eid)
    if source.get("elapsed"):
        from datetime import datetime

        try:
            changed = datetime.fromisoformat((states[eid] or {}).get("last_changed", ""))
            minutes = max(0, int((time.time() - changed.timestamp()) / 60))
        except (ValueError, TypeError, OverflowError):
            return True, "—"
        if minutes < 1:
            return True, "Just now"
        if minutes < 60:
            return True, f"{minutes} min ago"
        if minutes < 1440:
            return True, f"{minutes // 60} h ago"
        return True, f"{minutes // 1440} d ago"
    value = _from_ha(states[eid], source.get("attribute"))
    going = _going_on(source, value)
    if source.get("as") == "color":
        # A lamp's colour ([r, g, b]) as "#RRGGBB", for a tile that takes it as
        # its accent. None while the lamp has none to say (it is off, say).
        ok = (
            isinstance(value, list)
            and len(value) == 3
            and all(isinstance(c, (int, float)) for c in value)
        )
        value = (
            "#{:02X}{:02X}{:02X}".format(*(max(0, min(255, round(c))) for c in value))
            if ok
            else None
        )
    elif going is not None:
        value = going
    elif source.get("lock_status"):
        value = value if value is not None else "unavailable"
    elif source.get("on_state") == "locked" and value not in ("locked", "unlocked"):
        value = None  # an unavailable or moving lock is not an unlocked one
    elif "on_state" in source:  # a lock is on when "locked", a cover when "open"
        value = value == source["on_state"]
    elif source.get("percent_of") and isinstance(value, (int, float)):
        # A light's brightness is 0 to 255; the bar on the glass is 0 to 100.
        value = round(value * 100 / float(source["percent_of"]))
    return True, value


def scene_entities(scene: dict[str, Any]) -> set[str]:
    """Every Home Assistant entity a scene's sources read."""
    found: set[str] = set()
    for source in (scene.get("sources") or {}).values():
        if not isinstance(source, dict):
            continue
        picture, palette = source.get("picture"), source.get("palette")
        for holder in (
            source,
            picture if isinstance(picture, dict) else {},
            palette if isinstance(palette, dict) else {},
        ):
            for kind in ("ha", "todo", "calendar", "forecast", "history"):
                if isinstance(holder.get(kind), str):
                    found.add(holder[kind])
    return found


def _watch_home_assistant(app: Flask) -> None:
    """Hold Home Assistant's event stream open for as long as a device is
    connected. While it is up, a state reaches a device when it changes; when
    it is not (no Home Assistant, a proxy that does not pass WebSockets), the
    streams go on asking every couple of seconds as before."""
    hub = _hub(app)
    never = threading.Event()
    delay = 5.0
    while hub.has_streams():
        try:
            with app.app_context():
                mod = _ha_module(app)
                watch = getattr(mod, "watch_state_changes", None)
                if mod is None or not callable(watch):
                    return
                if mod.auth_retry_after() <= 0:
                    watch(never, hub.live_snapshot, hub.live_change, is_needed=hub.has_streams)
                    delay = 5.0
        except Exception as err:
            app.logger.info("native: Home Assistant events dropped (%s)", type(err).__name__)
            delay = min(delay * 2, 120.0)
        finally:
            hub.live_lost()
        if hub.has_streams():
            time.sleep(delay)


def resolve_values(app: Flask, device: Device, scene: dict[str, Any]) -> dict[str, Any]:
    """Every value the server can say for a scene right now: its sources, and
    the values held here. A source that cannot be read is left out, so the
    device keeps what it shows."""
    values: dict[str, Any] = {}
    sources = scene.get("sources") or {}
    mod = _ha_module(app) if sources else None
    states: dict[str, Any] = {}
    for key, source in sources.items():
        if not isinstance(source, dict):
            continue
        try:
            known, value = _source_value(app, mod, source, states)
        except Exception:
            app.logger.debug("native: reading source %s failed", key, exc_info=True)
            known, value = False, None
        if not known and source.get("elapsed"):
            values[key] = "—"
        if not known and source.get("lock_ready"):
            values[key] = False
        if not known and source.get("lock_status"):
            values[key] = "unavailable"
        if known:
            values[key] = value
    # A file's usual picture word only changes when its contents change.
    # Replaying the same send must keep its word, but a new send must not.
    if SENT_PICTURE in sources and SENT_PICTURE in (scene.get("data") or {}):
        values[SENT_PICTURE] = scene["data"][SENT_PICTURE]
    for key, value in _hub(app).local(device.id).items():
        if key not in sources:
            values[key] = value
    return values


def _shown_live(node: Any, key: str) -> bool:
    """True when a scene shows the picture under `key` as a live one."""
    if isinstance(node, dict):
        if node.get("type") == "image" and node.get("bind") == key:
            live = node.get("live")
            if live is True or (isinstance(live, int | float) and live > 0):
                return True
        return any(_shown_live(child, key) for child in node.values())
    if isinstance(node, list):
        return any(_shown_live(child, key) for child in node)
    return False


def _live_quality(node: Any, key: str) -> str | None:
    """The "quality" of the live picture a scene shows under `key`, if it
    says one."""
    if isinstance(node, dict):
        if node.get("type") == "image" and node.get("bind") == key and node.get("live"):
            quality = node.get("quality")
            if quality in native_pictures.LIVE_QUALITY:
                return str(quality)
        children: Any = list(node.values())
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        found = _live_quality(child, key)
        if found:
            return found
    return None


def picture(
    app: Flask,
    device: Device,
    key: str,
    w: int,
    h: int,
    inks: int,
    *,
    jpeg: bool = False,
    fit: bool = False,
) -> bytes | None:
    """The picture a scene's key names, for a glass of `inks` (0 for a lit
    one). Kept until the key's word changes, so a device and the editor's
    preview asking for the same picture share one render. `jpeg`: a lit screen
    that decodes JPEG gets one, and a camera it shows live gets the camera's
    newest frame every time it asks (app/native_live.py). `fit`: the screen
    scales a picture up to its place, so a live frame may be sent smaller."""
    scene = device_scene(device)
    source = (scene.get("sources") or {}).get(key)
    if not isinstance(source, dict) or "picture" not in source:
        return None
    # Six-ink boards can ask for raw RGB565 with inks=0. Only the cut-out
    # needs to know which ground will be printed behind its soft edge.
    of = source["picture"]
    if (
        not jpeg
        and not inks
        and isinstance(of, dict)
        and of.get("widget")
        and of.get("over")
        and _glass(device)[2] == 3
    ):
        inks = 6
    jpeg = jpeg and inks not in native_pictures.PAPER_INKS
    camera = native_pictures.live_camera(source) if jpeg else None
    if camera and _shown_live(scene.get("pages"), key):
        frame = native_pictures.live_jpeg(
            app,
            camera,
            w,
            h,
            asker=f"{device.id}:{key}",
            quality=_live_quality(scene.get("pages"), key) or "high",
            fit=fit,
        )
        if frame is not None:
            return frame
    word = native_pictures.picture_word(app, source)
    if word is None:
        return None
    name = f"picture:{device.id}:{key}:{w}x{h}:{inks}{':jpeg' if jpeg else ''}:{word}"
    made: bytes | None = _hub(app).cached(
        name,
        3600.0,
        lambda: native_pictures.picture_bytes(
            app, source, w, h, inks, assets_dir(device), jpeg=jpeg
        ),
    )
    return made


def run_action(app: Flask, device: Device, action_id: str, value: Any) -> str | None:
    """Do what the scene says an action does. Returns why it could not, or None."""
    if action_id == SENT_CLOSE or action_id.startswith(SENT_CLOSE + "."):
        # The sent picture was put away on the glass: the panel's own scene again.
        if clear_sent(device, action=action_id):
            _hub(app).publish(device.id, "scene", {})
        return None
    if action_id == SHEET_PANEL:
        if not isinstance(value, str) or not show_panel(device, value):
            return "the screen has no such panel"
        _hub(app).publish(device.id, "scene", {})
        return None
    if action_id == SHEET_LIGHT:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "the light wants a number"
        doc = _state(device)
        doc["light"] = max(SHEET_LIGHT_LEAST, min(100, round(value)))
        _write_state(device, doc)
        return None
    if action_id == SHEET_TOUCH:
        if value not in SHEET_TOUCHES:
            return "the touch wants light, normal or firm"
        doc = _state(device)
        doc["touch"] = value
        _write_state(device, doc)
        return None
    if action_id == SHEET_TOUCH_RING:
        if not isinstance(value, bool):
            return "showing touches wants true or false"
        doc = _state(device)
        doc["touch_ring"] = value
        _write_state(device, doc)
        return None
    spec = (load_scene(device).get("actions") or {}).get(action_id)
    if not isinstance(spec, dict):
        return f"the scene names no action {action_id!r}"
    if "set" in spec:
        # A key that only says "this one" names what it sets the value to.
        _hub(app).set_local(device.id, str(spec["set"]), spec.get("to", value))
        return None
    target = spec.get("entity_id") or spec.get("todo")
    if isinstance(target, str) and re.fullmatch(r"[a-z0-9_]+\.shared_\d+", target):
        return "Choose a Home Assistant entity for this shared control first"
    if "todo" in spec:
        problem = native_pictures.tick_todo(app, str(spec["todo"]), value)
        _hub(app).forget(f"todo:{spec['todo']}")
        return problem
    service = spec.get("ha")
    if isinstance(value, bool) and spec.get("on") and spec.get("off"):
        service = spec["on"] if value else spec["off"]
    if not service or "." not in str(service):
        return f"action {action_id!r} has nothing to do"
    mod = _ha_module(app)
    if mod is None:
        return "Home Assistant is not configured"
    domain, name = str(service).split(".", 1)
    if domain in ("lock", "alarm_control_panel") and isinstance(target, str):
        try:
            state = (mod.get_state(target) or {}).get("state")
        except Exception:
            state = None
        if (domain == "lock" and state not in ("locked", "unlocked")) or state in (
            None,
            "unavailable",
            "unknown",
            "arming",
            "disarming",
            "pending",
        ):
            return "The control is unavailable or changing state"
    data = dict(spec.get("data") or {})
    if spec.get("entity_id"):
        data["entity_id"] = spec["entity_id"]
    if spec.get("value_key") and value is not None:
        # A slider's level or a thermostat's setpoint goes in the call's data.
        # "scale" is for a call that counts otherwise than the glass does: a
        # volume is 0 to 100 on a slider and 0 to 1 to Home Assistant.
        scale = spec.get("scale")
        if (
            isinstance(scale, (int, float))
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            value = round(value * scale, 4)
        data[str(spec["value_key"])] = value
    try:
        mod.call_service(domain, name, data=data)
    except Exception as exc:
        return f"Home Assistant refused {service}: {exc}"
    return None


# -- what a touch does -------------------------------------------------------------


def _ha_states(app: Flask) -> dict[str, dict[str, Any]]:
    """Home Assistant's states by entity id; empty when it is not there to ask."""
    mod = _ha_module(app)
    if mod is None:
        return {}
    try:
        states = mod.get_states()
    except Exception:
        app.logger.info("native: reading states for the touch map failed", exc_info=True)
        return {}
    return {str(s.get("entity_id")): s for s in states if isinstance(s, dict)}


def apply_touches(app: Flask, device: Device, scene: dict[str, Any]) -> dict[str, Any]:
    """Work out a scene's touches. With ``"touches": "auto"`` on the document,
    every tile that names its entity is given the page a hold opens (changing
    the scene in place); either way the answer says what each touch does."""
    given: list[str] = []
    if scene.get("touches") == "auto":
        _, _, kind = _glass(device)
        given = native_kit.auto_map(
            scene,
            _ha_states(app),
            landscape=scene.get("orientation") != "portrait",
            ink=kind != 0,
        )
    return {"touches": native_kit.touch_map(scene), "given": given}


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

    hub.ensure_watcher(lambda: _watch_home_assistant(app))

    def changed() -> Iterator[str]:
        with app.app_context():
            scene = device_scene(device)
            hub.watch(device.id, scene_entities(scene))
            values = resolve_values(app, device, scene)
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
                with app.app_context():
                    over = sent_is_over(device)
                if over:
                    # A sent picture's time is up: the panel under it again.
                    sent.clear()
                    last_write = time.monotonic()
                    yield _sse("scene", {})
                    yield from changed()
                    yield _sse("ready", {})
                    continue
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
    return _scene_response(device_scene(device, seen=True))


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


def _picture_response(device: Device, key: str) -> Response:
    """`?w=&h=&inks=`: the size the picture is drawn at, and the inks of the
    glass (16, 4, 2, or 0 for a lit one). The body is the raw pixels; a lit screen
    that asks with `fmt=jpeg` gets a JPEG, said by the content type, and one
    that adds `fit=1` scales a picture up itself and may be sent a smaller one."""
    try:
        w, h = int(request.args["w"]), int(request.args["h"])
        inks = int(request.args.get("inks", 0))
    except (KeyError, ValueError):
        return jsonify({"ok": False, "error": "w and h are needed"}), 400  # type: ignore[return-value]
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    inks = inks if inks in (*native_pictures.PAPER_INKS, 6) else 0
    jpeg = inks == 0 and request.args.get("fmt") == "jpeg"
    try:
        body = picture(
            app_obj, device, key, w, h, inks, jpeg=jpeg, fit=request.args.get("fit") == "1"
        )
    except Exception:
        current_app.logger.info("native: picture %s for %s failed", key, device.id, exc_info=True)
        body = None
    if body is None:
        return jsonify({"ok": False, "error": "there is no such picture"}), 404  # type: ignore[return-value]
    resp = Response(body, mimetype="image/jpeg" if jpeg else "application/octet-stream")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_device.get("/<device_id>/native/image/<key>")
def get_image(device_id: str, key: str) -> Response:
    device, err = _device(device_id)
    if err is not None or device is None:
        return err  # type: ignore[return-value]
    return _picture_response(device, key)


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


# Panels that print the six inks of Spectra 6 (the seven-colour ones print
# those six and an orange the renderer does not use).
_SIX_INK_GAMUTS = ("waveshare_e6", "spectra_6", "inky_7colour")


def _glass(device: Device) -> tuple[int, int, int]:
    """The preview's glass: width, height, and the renderer's kind of glass
    (0 lit, 1 four greys, 2 black and white, 3 six-colour paper, 4 sixteen greys). A native
    screen lies down, so the longer side is its width."""
    from app.panel import device_panel

    panel = device_panel(device)
    block = device.manifest.get("panel") or {}
    w = int(panel.w if panel is not None else block.get("w") or 800)
    h = int(panel.h if panel is not None else block.get("h") or 480)
    gamut = str(block.get("gamut") or getattr(panel, "gamut", "") or "")
    gamut = gamut.lower().replace("grey", "gray")
    if gamut in ("bw", "mono", "bw_1", "gray_2"):
        kind = 2
    elif "gray" in gamut:
        kind = 4 if gamut in ("gray_16", "gray16") else 1
    else:
        kind = 3 if gamut in _SIX_INK_GAMUTS else 0
    # A Sticky with a mono-only partial waveform runs the native UI in mono.
    if (
        kind in (1, 2, 4)
        and device.kind_of
        and has_app_context()
        and (hub := current_app.config.get("NATIVE_HUB"))
    ):
        levels = (hub.firmware(device.id) or {}).get("grayscale_levels")
        if levels in (2, 4, 16):
            kind = _GLASS_KINDS[f"ink{levels}"]
    long_side, short_side = max(w, h), min(w, h)
    # Hung a quarter turn round, a lit screen stands up: the page is laid out
    # for the glass as it hangs.
    if kind == 0 and _state(device).get("turn") in (90, 270):
        return short_side, long_side, kind
    return long_side, short_side, kind


def device_turn(device: Device) -> int:
    """How a lit screen hangs: 0, 90, 180 or 270 degrees clockwise from the
    way it is made to lie. Paper is not turned here: its firmware draws one
    way."""
    turn = _state(device).get("turn")
    return turn if turn in (90, 180, 270) and _glass(device)[2] == 0 else 0


def set_device_turn(device: Device, turn: Any) -> int:
    doc = _state(device)
    if turn in (90, 180, 270):
        doc["turn"] = turn
    else:
        doc.pop("turn", None)
    _write_state(device, doc)
    return device_turn(device)


def _device_page_url(device: Device) -> str:
    """Where the editor's way back leads: the device's own page, or home."""
    try:
        return url_for("auth.device_page", instance_id=device.id)
    except Exception:
        return url_for("index")


def _answer(device: Device, panel_id: str | None, payload: dict[str, Any]) -> Response:
    """Answer the editor in JSON or return a form to its own list and row."""
    if request.form.get("return_to") == "controls":
        if not payload.get("ok"):
            flash(str(payload["error"]), "error")
        opened = request.form.get("opened")
        key = f"{device.id}-{opened}" if opened and has_panel(device, opened) else None
        return redirect(
            url_for(
                "native_admin.library",
                device=device.id if request.form.get("filtered") else None,
                opened=key,
                _anchor=f"panel-{key}" if key else None,
            )
        )
    if request.form.get("return_to") == "dashboards":
        opened = f"cp-{device.id}-{panel_id}" if panel_id else None
        return redirect(url_for("pages.index", opened=opened))
    return jsonify(payload)


def _asked_panel(device: Device) -> str:
    """The panel a request from the editor is about (?panel=), or the one the
    screen draws when it names none."""
    asked = request.args.get("panel")
    if not asked:
        return active_panel(device)
    # The device shortcut opens its first draft before it has a panels list.
    if asked == _FIRST_PANEL and not panels(device):
        return asked
    if not has_panel(device, asked):
        abort(404)
    return asked


def _grid_size(w: int, h: int) -> tuple[int, int]:
    """Aim for two rows of touch targets. Keep small and square screens roomy."""
    long_side, short_side = max(w, h), min(w, h)
    across = 2 if short_side <= 240 else min(4, max(2, round(2.4 * long_side / short_side)))
    return (2, across) if w < h else (across, 2)


def _preview_displays() -> list[tuple[str, str, int, int, int, int, int]]:
    """Native screen sizes, independent of the devices paired with this server."""
    registry: DeviceRegistry = current_app.config["DEVICE_REGISTRY"]
    profiles = []
    for board in registry.all():
        if board.kind_of is not None or not board.panel or not board.manifest.get("touch"):
            continue
        # Touch alone doesn't imply the board runs the native renderer.
        if board.panel.get("gamut") != "rgb16" and board.id not in (
            "seeed_reterminal_sticky",
            "seeed_reterminal_e1003",
        ):
            continue
        w, h, glass = _glass(board)
        profiles.append((board.id, board.name, w, h, glass, *_grid_size(w, h)))
        if board.id == "seeed_reterminal_sticky":
            profiles.append(("sticky_bw", board.name + " (B&W)", w, h, 2, *_grid_size(w, h)))
    # Native build targets without a separate server catalog entry.
    profiles.extend(
        [
            ("esp32_32e_cyd", "ESP32-32E CYD", 320, 240, 0, *_grid_size(320, 240)),
            ("guition_jc8012p4a1", "Guition JC8012P4A1", 1280, 800, 0, *_grid_size(1280, 800)),
        ]
    )
    return sorted(profiles, key=lambda p: p[1])


@bp_admin.get("/")
def library() -> str:
    """The same panels and display timetables as the grouped dashboard manager."""
    selected = request.args.get("device") or None
    displays = sorted(_instances(), key=lambda d: d.display_name.casefold())
    eligible = [d for d in displays if can_draw(d)]
    support = {}
    for display in displays:
        firmware = _hub().firmware(display.id)
        support[display.id] = (
            "Support unknown"
            if firmware is None
            else "Supported"
            if firmware.get("native")
            else "Firmware update required"
        )
    groups = []
    for device in displays:
        if selected and device.id != selected:
            continue
        rows = panels_of(device)
        if not rows:
            continue
        for panel in rows:
            panel["shared"] = bool(linked_panels(device, panel["id"]))
        groups.append(
            {
                "key": device.id,
                "name": device.display_name,
                "natives": rows,
                "timetable": timetable_of(device),
            }
        )
    return render_template(
        "control_panels.html",
        groups=groups,
        eligible=eligible,
        support=support,
        selected=selected,
        selected_name=next((d.display_name for d in displays if d.id == selected), None),
        name_limit=_PANEL_NAME_MAX,
    )


@bp_admin.get("/<device_id>")
def editor(device_id: str) -> str:
    from app.panels_routes import appearance_options

    device = _instance(device_id)
    panel_id = _asked_panel(device)
    w, h, kind = _glass(device)
    names = {p["id"]: p["name"] for p in panels(device)}
    return render_template(
        "native_editor.html",
        themes=appearance_options().get("themes", []),
        device_id=device.id,
        device_name=device.display_name,
        panel_id=panel_id,
        panel_name=names.get(panel_id, _PANEL_NAME),
        also_on=len(linked_panels(device, panel_id)),
        back_url=(
            url_for(
                "native_admin.library", device=device.id if request.args.get("filtered") else None
            )
            if request.args.get("return_to") == "controls"
            else url_for("pages.index")
        ),
        # Offer Home Assistant first when opening a new draft.
        fresh=not _scene_path(device, panel_id).exists(),
        preview_displays=_preview_displays(),
        default_grid=_grid_size(w, h),
        glass_w=w,
        glass_h=h,
        glass_turn=device_turn(device),
        glass_lit=kind == 0,
        glass_kind=kind,
        enabled=panel_shown(device, panel_id),
    )


@bp_admin.get("/<device_id>/scene.json")
def editor_scene(device_id: str) -> Response:
    device = _instance(device_id)
    panel_id = _asked_panel(device)
    with _scene_lock:
        mark = scene_mark(device, panel_id)
        if mark:
            scene = load_scene(device, panel_id)
        else:
            # Keep DEFAULT_SCENE for the physical device until the first save.
            w, h, _ = _glass(device)
            cols, rows = _grid_size(w, h)
            grid = {
                "type": "grid",
                "cols": cols,
                "rows": rows,
                "children": [],
            }
            scene = {
                "scene": 0,
                "look": "studio",
                "theme": "dark",
                "touches": "auto",
                "pages": [{"id": "home", "root": grid}],
            }
        resp = _scene_response(scene)
        resp.set_etag(str(mark))
        return resp


@bp_admin.post("/<device_id>/panels")
def panel_new(device_id: str) -> Response:
    """A new control panel for this screen; answers where its editor is."""
    device = _instance(device_id)
    body = request.get_json(silent=True) or request.form
    panel_id = add_panel(device, body.get("name"))
    return _answer(
        device,
        panel_id,
        {
            "ok": True,
            "id": panel_id,
            "url": url_for("native_admin.editor", device_id=device.id, panel=panel_id),
        },
    )


@bp_admin.post("/<device_id>/panels/<panel_id>/rename")
def panel_rename(device_id: str, panel_id: str) -> Response:
    device = _instance(device_id)
    body = request.get_json(silent=True) or request.form
    if (
        request.form.get("return_to") != "controls"
        and panel_id == _FIRST_PANEL
        and not panels(device)
        and _clean_name(body.get("name"))
    ):
        add_panel(device, body.get("name"))
    if not rename_panel(device, panel_id, body.get("name")):
        if request.form.get("return_to") == "controls":
            return _answer(
                device, panel_id, {"ok": False, "error": "Check the panel and its name."}
            )
        return jsonify({"ok": False, "error": "no such panel, or no name"}), 400  # type: ignore[return-value]
    name = next(p["name"] for p in panels(device) if p["id"] == panel_id)
    for other, its_id in linked_panels(device, panel_id):
        rename_panel(other, its_id, name)
    return _answer(device, panel_id, {"ok": True, "name": name})


@bp_admin.post("/<device_id>/panels/<panel_id>/show")
def panel_show(device_id: str, panel_id: str) -> Response:
    """Put this panel on the screen: it becomes the one the device draws, and
    the device is set to draw its own page."""
    device = _instance(device_id)
    if not show_panel(device, panel_id):
        if request.form.get("return_to") == "controls":
            return _answer(device, None, {"ok": False, "error": "That panel no longer exists."})
        return jsonify({"ok": False, "error": "no such panel"}), 404  # type: ignore[return-value]
    set_device_enabled(device, True)
    _hub().publish(device.id, "scene", {})
    return _answer(device, panel_id, {"ok": True})


@bp_admin.post("/<device_id>/timetable")
def timetable_add(device_id: str) -> Response:
    """Add an entry to this screen's timetable."""
    device = _instance(device_id)
    body = request.get_json(silent=True)
    if isinstance(body, dict):
        at, days, show = body.get("at"), body.get("days"), body.get("show")
    else:
        at, days, show = (
            request.form.get("at"),
            request.form.getlist("days"),
            request.form.get("show"),
        )
    problem = add_timetable_entry(device, at, days, show)
    if problem and request.form.get("return_to") == "controls":
        return _answer(device, None, {"ok": False, "error": f"Schedule: {problem}."})
    if problem and request.form.get("return_to") == "dashboards":
        flash(f"Timetable: {problem}.", "error")
    if problem and request.form.get("return_to") != "dashboards":
        return jsonify({"ok": False, "error": problem}), 400  # type: ignore[return-value]
    return _answer(device, None, {"ok": True, "timetable": timetable(device)})


@bp_admin.post("/<device_id>/timetable/<entry_id>/delete")
def timetable_delete(device_id: str, entry_id: str) -> Response:
    device = _instance(device_id)
    if not drop_timetable_entry(device, entry_id) and request.form.get("return_to") != "dashboards":
        if request.form.get("return_to") == "controls":
            return _answer(device, None, {"ok": False, "error": "That time was already removed."})
        return jsonify({"ok": False, "error": "no such entry"}), 404  # type: ignore[return-value]
    return _answer(device, None, {"ok": True, "timetable": timetable(device)})


@bp_admin.post("/<device_id>/dashboards")
def panel_stop(device_id: str) -> Response:
    """Send this screen back to showing dashboards. Its control panels are
    kept. It hears of it at its next check-in and restarts into frames."""
    device = _instance(device_id)
    shown = active_panel(device)
    # A scheduled change may have activated a different panel since the page loaded.
    if request.form.get("return_to") == "controls" and request.form.get("panel") != shown:
        return _answer(
            device,
            None,
            {
                "ok": False,
                "error": "The active panel changed. Check the display before deactivating it.",
            },
        )
    set_device_enabled(device, False)
    return _answer(device, shown if has_panel(device, shown) else None, {"ok": True})


@bp_admin.post("/<device_id>/panels/<panel_id>/delete")
def panel_delete(device_id: str, panel_id: str) -> Response:
    device = _instance(device_id)
    was_shown = active_panel(device) == panel_id
    if not delete_panel(device, panel_id):
        if request.form.get("return_to") == "controls":
            return _answer(device, None, {"ok": False, "error": "That panel no longer exists."})
        return jsonify({"ok": False, "error": "no such panel"}), 404  # type: ignore[return-value]
    if was_shown:
        _hub().publish(device.id, "scene", {})
    return _answer(device, None, {"ok": True})


@bp_admin.get("/<device_id>/screens.json")
def editor_screens(device_id: str) -> Response:
    """The screens this panel can be on, and the ones it is on."""
    device = _instance(device_id)
    return jsonify({"ok": True, "screens": screens_of(device, _asked_panel(device))})


@bp_admin.post("/<device_id>/screens.json")
def editor_set_screen(device_id: str) -> Response:
    """Put this panel on another screen (``{"screen": id, "on": true}``) or
    take it off one. It cannot be taken off the screen it is being edited on:
    that is deleting it, which the Dashboards list does."""
    device = _instance(device_id)
    panel_id = _asked_panel(device)
    body = request.get_json(silent=True) or {}
    registry: DeviceRegistry | None = current_app.config.get("DEVICE_REGISTRY")
    other = registry.get(str(body.get("screen") or "")) if registry is not None else None
    if other is None or other.kind_of is None or other.id == device.id:
        return jsonify({"ok": False, "error": "no such screen"}), 404  # type: ignore[return-value]
    there = {o.id: its_id for o, its_id in linked_panels(device, panel_id)}
    if body.get("on"):
        if other.id not in there and not can_draw(other):
            return jsonify({"ok": False, "error": "that screen cannot draw a control panel"}), 400  # type: ignore[return-value]
        # A panel never saved is still the starting page: keep it, so there is
        # a panel here to share.
        if not has_panel(device, panel_id) or not _scene_path(device, panel_id).exists():
            save_scene(device, load_scene(device, panel_id), panel_id)
        put_on_screen(device, panel_id, other)
    elif other.id in there:
        was_shown = active_panel(other) == there[other.id]
        delete_panel(other, there[other.id])
        if was_shown:
            _hub().publish(other.id, "scene", {})
    return jsonify({"ok": True, "screens": screens_of(device, panel_id)})


@bp_admin.get("/<device_id>/thumb.png")
def panel_thumb_png(device_id: str) -> Response:
    """A panel's picture for the Dashboards list."""
    device = _instance(device_id)
    panel_id = _asked_panel(device)
    try:
        png = panel_thumb(current_app._get_current_object(), device, panel_id)  # type: ignore[attr-defined]
    except Exception:
        current_app.logger.warning(
            "native: thumb of %s/%s failed", device.id, panel_id, exc_info=True
        )
        abort(404)
    resp = current_app.response_class(png, mimetype="image/png")
    # The address carries the scene's mark, so a picture is good for as long as
    # its address is asked for.
    resp.headers["Cache-Control"] = "private, max-age=86400"
    return resp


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
    panel_id = _asked_panel(device)
    apply_touches(current_app._get_current_object(), device, doc)  # type: ignore[attr-defined]
    if len(json.dumps(doc, separators=(",", ":")).encode()) > _SCENE_MAX_BYTES:
        return jsonify(
            ok=False,
            error="The panel and its device controls are too large. Split the panel before saving.",
        ), 413  # type: ignore[return-value]
    with _scene_lock:
        if request.if_match and not request.if_match.contains(str(scene_mark(device, panel_id))):
            return jsonify(
                ok=False,
                error="This panel changed elsewhere. Your edits are still here. Reload to see the saved version.",
            ), 412  # type: ignore[return-value]
        save_scene(device, doc, panel_id)
        mark = scene_mark(device, panel_id)
        drawing = save_linked(device, doc, panel_id)
    if _has_face(doc):
        from app import heartbeat

        heartbeat.used("native_face_saved")
    hub = _hub()
    if active_panel(device) == panel_id:
        hub.publish(device.id, "scene", {})
    for other in drawing:
        hub.publish(other.id, "scene", {})
    return jsonify(
        {
            "ok": True,
            "connected": hub.connected(device.id),
            "scene_mark": mark,
            "revision": str(mark),
        }
    )


# -- how a lit screen hangs -------------------------------------------------------


@bp_admin.post("/<device_id>/turn")
def editor_set_turn(device_id: str) -> Any:
    """Say how this screen hangs: 0, 90, 180 or 270 degrees clockwise. It is
    the screen's, not a panel's: every panel on it is laid out for the glass
    as it hangs. The screen is told at once."""
    device = _instance(device_id)
    if _glass(device)[2] != 0:
        return jsonify({"ok": False, "error": "Only a lit screen can be turned here."}), 400
    asked = (request.get_json(silent=True) or {}).get("turn")
    if asked not in (0, 90, 180, 270):
        return jsonify({"ok": False, "error": "A turn is 0, 90, 180 or 270."}), 400
    turn = set_device_turn(device, asked)
    _hub().publish(device.id, "scene", {})
    w, h, _kind = _glass(device)
    return jsonify({"ok": True, "turn": turn, "w": w, "h": h})


# -- a shared panel behind a link, for a code to scan ----------------------------

_SHARE_LINK_S = 3600.0
_share_links: dict[str, tuple[float, bytes, str]] = {}
_share_lock = threading.Lock()


@bp_admin.post("/<device_id>/share/link")
def share_link(device_id: str) -> Response:
    """A link to this panel's shared file that works for an hour without a
    login, for showing as a code somebody scans. The file is made now and
    kept in memory: it names nothing in Home Assistant (app/native_share.py),
    and what it holds does not change if the panel does."""
    made = share_export(device_id)
    name = _share_filename(str(json.loads(made.get_data())["name"]))
    token = secrets.token_urlsafe(18)
    now = time.time()
    with _share_lock:
        for old in [t for t, (until, _raw, _name) in _share_links.items() if until <= now]:
            del _share_links[old]
        _share_links[token] = (now + _SHARE_LINK_S, made.get_data(), name)
    base = ""
    fn = current_app.config.get("BASE_URL_FN")
    with contextlib.suppress(Exception):
        base = str(fn() or "").rstrip("/") if fn is not None else ""
    base = base or request.host_url.rstrip("/")
    return jsonify({"ok": True, "url": f"{base}/api/v1/shared-panel/{token}", "minutes": 60})


@bp_shared.get("/<token>")
def shared_panel(token: str) -> Response:
    """The shared file behind a link from share_link. No login: the token is
    the key, it lasts an hour, and the file has nothing of the home in it."""
    with _share_lock:
        held = _share_links.get(token)
    if held is None or held[0] <= time.time():
        abort(404)
    resp = current_app.response_class(held[1], mimetype="application/json")
    resp.headers["Content-Disposition"] = f'attachment; filename="{held[2]}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


# -- touches played to the screen, for filming (app/native_demo.py) --------------


def _demo_state(device: Device) -> dict[str, Any]:
    from app import native_demo

    w, h, _kind = _glass(device)
    return {
        "ok": True,
        "minutes": native_demo.minutes_left(device.id),
        "connected": _hub().connected(device.id),
        "w": w,
        "h": h,
    }


@bp_admin.get("/<device_id>/demo.json")
def demo_state(device_id: str) -> Response:
    return jsonify(_demo_state(_instance(device_id)))


@bp_admin.post("/<device_id>/demo")
def demo_allow(device_id: str) -> Response:
    """Let this screen be pressed from its editor for the next hour, or stop.
    Stopping also lifts whatever is being played."""
    from app import native_demo

    device = _instance(device_id)
    on = bool((request.get_json(silent=True) or {}).get("on"))
    native_demo.allow(device.id, on)
    hub = _hub()
    if not on:
        hub.publish(device.id, "touch", {"touches": []})
    # While the screen is being filmed, a ring shows where it is touched, by a
    # hand as well as by a played touch. Held here, so a screen that restarts
    # or connects again is told it.
    hub.set_local(device.id, "_touch_mark", on)
    current_app.logger.info(
        "native: played touches %s for %s", "allowed" if on else "stopped", device.id
    )
    return jsonify(_demo_state(device))


@bp_admin.post("/<device_id>/demo/play")
def demo_play(device_id: str) -> Any:
    """Play touches on the screen: ``{"script": "<lines>"}`` or ``{"touches":
    [...]}``, with ``"mark": false`` to leave out the ring where each lands.
    An empty script stops what is playing."""
    from app import native_demo

    device = _instance(device_id)
    if not native_demo.minutes_left(device.id):
        return jsonify({"ok": False, "error": "Turn Demo on for this screen first."}), 403
    body = request.get_json(silent=True) or {}
    w, h, _kind = _glass(device)
    try:
        if isinstance(body.get("script"), str):
            touches = native_demo.parse(body["script"], w=w, h=h)
        else:
            touches = native_demo.from_list(body.get("touches"), w=w, h=h)
    except native_demo.ScriptError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    hub = _hub()
    if not hub.connected(device.id):
        return jsonify(
            {"ok": False, "error": "The screen is not connected, so there is nothing to press."}
        ), 409
    hub.publish(device.id, "touch", {"touches": touches, "mark": body.get("mark") is not False})
    seconds = (touches[-1]["at"] + touches[-1]["ms"]) / 1000 if touches else 0.0
    return jsonify({"ok": True, "touches": len(touches), "seconds": seconds})


# -- a panel as a file to hand on (app/native_share.py) --------------------------


def _share_filename(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "control-panel"
    return f"{slug[:40]}.tesserae-panel.json"


@bp_admin.get("/<device_id>/share.json")
def share_export(device_id: str) -> Response:
    """This panel as a file somebody else can add to a screen of theirs. No
    thing in Home Assistant is named in it; ``?pictures=1`` sends the
    pictures uploaded for it too."""
    from app import native_share

    device = _instance(device_id)
    panel_id = _asked_panel(device)
    names = {p["id"]: p["name"] for p in panels(device)}
    assets: dict[str, bytes] = {}
    folder = assets_dir(device)
    if folder.is_dir():
        for held in folder.iterdir():
            with contextlib.suppress(OSError):
                assets[held.name] = held.read_bytes()
    doc = native_share.export_panel(
        load_scene(device, panel_id),
        name=names.get(panel_id, _PANEL_NAME),
        glass=_glass(device),
        version=str(current_app.config.get("APP_VERSION") or ""),
        assets=assets,
        with_pictures=request.args.get("pictures") == "1",
        plugin_registry=current_app.config.get("PLUGIN_REGISTRY"),
    )
    resp = current_app.response_class(json.dumps(doc, indent=1), mimetype="application/json")
    resp.headers["Content-Disposition"] = f'attachment; filename="{_share_filename(doc["name"])}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _shared_doc() -> Any:
    """The shared panel a request carries, or a Response saying why not."""
    from app import native_share

    raw = request.get_data(cache=False)
    try:
        return native_share.read_shared(raw)
    except native_share.ShareError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@bp_admin.post("/<device_id>/share/read")
def share_read(device_id: str) -> Any:
    """What a shared panel is and what it needs, before anything is saved."""
    from app import native_share

    device = _instance(device_id)
    doc = _shared_doc()
    if not isinstance(doc, dict):
        return doc
    problem = scene_problem(doc["scene"])
    if problem:
        return jsonify({"ok": False, "error": f"That control panel cannot be used: {problem}"}), 400
    told = native_share.describe(
        doc, glass=_glass(device), plugin_registry=current_app.config.get("PLUGIN_REGISTRY")
    )
    return jsonify({"ok": True, **told})


@bp_admin.post("/<device_id>/share/add")
def share_add(device_id: str) -> Any:
    """Add a shared panel to this screen as a new control panel. The body is
    ``{"shared": <the file's document>, "things": {<stand-in>: <entity id>}}``."""
    from app import native_share

    device = _instance(device_id)
    try:
        body = json.loads(request.get_data(cache=False).decode("utf-8"))
        raw = json.dumps(body["shared"]).encode("utf-8")
        doc = native_share.read_shared(raw)
    except native_share.ShareError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        return jsonify({"ok": False, "error": "That file is not a shared control panel."}), 400
    picks = body.get("things") if isinstance(body.get("things"), dict) else {}
    scene = native_share.connect(doc, picks)
    # Its pictures are kept under the names this screen gives them.
    text = json.dumps(scene)
    for name, raw_picture in native_share.pictures_of(doc).items():
        if len(raw_picture) > _ASSET_MAX_BYTES:
            continue
        kept = save_asset(device, raw_picture)
        if kept and kept != name:
            text = text.replace(json.dumps(name), json.dumps(kept))
    scene = json.loads(text)
    problem = scene_problem(scene)
    if problem:
        return jsonify({"ok": False, "error": f"That control panel cannot be used: {problem}"}), 400
    panel_id = add_panel(device, doc["name"])
    apply_touches(current_app._get_current_object(), device, scene)  # type: ignore[attr-defined]
    save_scene(device, scene, panel_id)
    return jsonify(
        {
            "ok": True,
            "id": panel_id,
            "url": url_for("native_admin.editor", device_id=device.id, panel=panel_id),
        }
    )


@bp_admin.get("/<device_id>/values.json")
def editor_values(device_id: str) -> Response:
    device = _instance(device_id)
    panel_id = _asked_panel(device)
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    resp = jsonify(
        {
            "values": resolve_values(app_obj, device, load_scene(device, panel_id)),
            "connected": _hub().connected(device.id),
            "firmware": _hub().firmware(device.id),
            "scene_mark": (mark := scene_mark(device, panel_id)),
            "revision": str(mark),
            "enabled": panel_shown(device, panel_id),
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
    sources = load_scene(device, _asked_panel(device)).get("sources") or {}
    hub = _hub()
    for key, value in body.items():
        if key not in sources:
            hub.set_local(device.id, str(key), value)
    return jsonify({"ok": True, "connected": hub.connected(device.id)})


@bp_admin.get("/<device_id>/image/<key>")
def editor_image(device_id: str, key: str) -> Response:
    """The same picture a device gets, for the editor's preview."""
    return _picture_response(_instance(device_id), key)


def _face_readings(app: Flask, sources: dict[str, Any]) -> dict[str, Any]:
    """Report the same cached probe as the preview, once per placed face."""
    readings: dict[str, Any] = {}
    for key, source in sources.items():
        part, sep, _ = key.partition("_nw_")
        if not sep or part in readings or not isinstance(source, dict):
            continue
        spec = source.get("picture", source)
        if (
            not isinstance(spec, dict)
            or not spec.get("widget")
            or not ("native_bytes" in source or "native_every" in spec)
        ):
            continue
        every = spec.get("native_every") if "picture" in source else source.get("every", 300)
        if not isinstance(every, (int, float)) or not isinstance(spec.get("options", {}), dict):
            continue
        try:
            _, state, reason = widget_read(app, str(spec["widget"]), spec.get("options", {}), every)
        except Exception:
            state, reason = "error", "The widget could not be read."
        readings[part] = {"state": state, "reason": reason}
    return readings


@bp_admin.post("/<device_id>/preview.json")
def editor_preview(device_id: str) -> Response:
    """The values of a scene that is still being edited: its sources are in
    the body, so a component shows what it is bound to before it is saved."""
    device = _instance(device_id)
    body = request.get_json(silent=True) or {}
    sources = body.get("sources")
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    panel_id = _asked_panel(device)
    scene = {"sources": sources} if isinstance(sources, dict) else load_scene(device, panel_id)
    resp = jsonify(
        {
            "values": resolve_values(app_obj, device, scene),
            "readings": _face_readings(app_obj, scene.get("sources") or {}),
            "connected": _hub().connected(device.id),
            "firmware": _hub().firmware(device.id),
            "scene_mark": (mark := scene_mark(device, panel_id)),
            "revision": str(mark),
            "enabled": panel_shown(device, panel_id),
        }
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_admin.post("/<device_id>/picture")
def editor_picture(device_id: str) -> Response:
    """A picture for the editor's preview, of a source given in the body
    (`{"source": {...}, "w":, "h":, "inks":}`), saved in the scene or not."""
    device = _instance(device_id)
    body = request.get_json(silent=True) or {}
    source = body.get("source")
    try:
        w, h, inks = int(body["w"]), int(body["h"]), int(body.get("inks") or 0)
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "w and h are needed"}), 400  # type: ignore[return-value]
    if not isinstance(source, dict) or "picture" not in source:
        return jsonify({"ok": False, "error": "the source names no picture"}), 400  # type: ignore[return-value]
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    inks = inks if inks in (*native_pictures.PAPER_INKS, 6) else 0
    made: bytes | None = None
    try:
        word = native_pictures.picture_word(app_obj, source)
        if word is not None:
            mark = json.dumps(source, sort_keys=True)
            name = f"picture:{device.id}:{mark}:{w}x{h}:{inks}:{word}"
            made = _hub(app_obj).cached(
                name,
                3600.0,
                lambda: native_pictures.picture_bytes(
                    app_obj, source, w, h, inks, assets_dir(device)
                ),
            )
    except Exception:
        current_app.logger.info("native: preview picture for %s failed", device.id, exc_info=True)
    if made is None:
        return jsonify({"ok": False, "error": "there is no such picture"}), 404  # type: ignore[return-value]
    resp = Response(made, mimetype="application/octet-stream")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_admin.post("/<device_id>/upload")
def editor_upload(device_id: str) -> Response:
    """Take a picture or a logo for this screen's pages. It is kept with the
    device and named in a scene as ``{"picture": {"file": "<name>"}}``."""
    device = _instance(device_id)
    sent = request.files.get("file")
    raw = sent.read(_ASSET_MAX_BYTES + 1) if sent is not None else b""
    if not raw:
        return jsonify({"ok": False, "error": "no file was sent"}), 400  # type: ignore[return-value]
    if len(raw) > _ASSET_MAX_BYTES:
        return jsonify({"ok": False, "error": "the picture is larger than 2 MB"}), 413  # type: ignore[return-value]
    name = save_asset(device, raw)
    if name is None:
        return jsonify({"ok": False, "error": "that file is not a picture"}), 400  # type: ignore[return-value]
    return jsonify({"ok": True, "file": name})


@bp_admin.get("/<device_id>/tesserae.json")
def editor_tesserae(device_id: str) -> Response:
    """What of Tesserae's own can be shown as a picture: its dashboards, and
    its widgets one at a time."""
    from app.composer import _app_location_dict
    from app.widget_picker import picker_entries

    _instance(device_id)
    store = current_app.config.get("PAGE_STORE")
    pages = [
        {"id": p.id, "name": p.name or p.id, "kind": p.layout_kind or "grid"}
        for p in (store.list_active() if store is not None else [])
    ]
    registry = current_app.config.get("PLUGIN_REGISTRY")
    widgets = sorted(registry.widgets(), key=lambda w: w.name.lower()) if registry else []
    resp = jsonify(
        {
            "pages": pages,
            "widgets": picker_entries(widgets),
            "native": native_widgets.library(widgets),
            "location": _app_location_dict(),
        }
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_admin.post("/<device_id>/widget-data.json")
def editor_widget_data(device_id: str) -> Response:
    """A widget's data and the paths into it, for the editor to offer as
    values: `{"widget": key, "options": {...}}`."""
    from app.mcp_api import _flatten_fields

    _instance(device_id)
    body = request.get_json(silent=True) or {}
    key = str(body.get("widget") or "")
    registry = current_app.config.get("PLUGIN_REGISTRY")
    if not key or registry is None or registry.get(key) is None:
        return jsonify({"ok": False, "error": "no such widget"}), 404  # type: ignore[return-value]
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    options = body.get("options") if isinstance(body.get("options"), dict) else {}
    data, state, reason = native_pictures.widget_probe(app_obj, key, options)
    resp = jsonify(
        {
            "ok": True,
            "data_source": state,
            "reason": reason,
            "fields": _flatten_fields(data) if isinstance(data, dict) else [],
        }
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_admin.post("/<device_id>/enabled.json")
def editor_set_enabled(device_id: str) -> Response:
    """Turn this device's native screen on or off. It hears of it on its next
    heartbeat, and restarts into the other way of running. Turned on from a
    panel's editor, that panel is the one the screen draws."""
    device = _instance(device_id)
    body = request.get_json(silent=True) or {}
    if not isinstance(body.get("enabled"), bool):
        return jsonify({"ok": False, "error": "the body needs enabled: true or false"}), 400  # type: ignore[return-value]
    panel_id = _asked_panel(device)
    if body["enabled"] and active_panel(device) != panel_id and show_panel(device, panel_id):
        _hub().publish(device.id, "scene", {})
    set_device_enabled(device, body["enabled"])
    return jsonify({"ok": True, "enabled": body["enabled"]})


@bp_admin.post("/<device_id>/touches.json")
def editor_touches(device_id: str) -> Response:
    """What each touch does on the scene in the body, and, when the scene asks
    for its holds to be worked out, the scene with their pages put in. Nothing
    is saved."""
    device = _instance(device_id)
    doc = request.get_json(silent=True)
    problem = scene_problem(doc)
    if problem or not isinstance(doc, dict):
        return jsonify({"ok": False, "error": problem or "the scene must be an object"}), 400  # type: ignore[return-value]
    got = apply_touches(current_app._get_current_object(), device, doc)  # type: ignore[attr-defined]
    return jsonify({"ok": True, "scene": doc, **got})


@bp_admin.post("/<device_id>/warnings.json")
def editor_warnings(device_id: str) -> Response:
    """What in the scene in the body will not draw or work as written
    (app/native_lint.py), one line each, for the editor to list and to mark
    on the parts they name. Advice only: nothing is saved or refused."""
    from app import native_lint

    _instance(device_id)
    raw = request.get_data(cache=False)
    if len(raw) > _SCENE_MAX_BYTES:
        return jsonify({"ok": False, "error": "the scene is too large"}), 413  # type: ignore[return-value]
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return jsonify({"ok": False, "error": "the scene is not JSON"}), 400  # type: ignore[return-value]
    resp = jsonify({"ok": True, "warnings": native_lint.scene_warnings(doc)})
    resp.headers["Cache-Control"] = "no-store"
    return resp


# Area membership lives in the entity/device registries, not /api/states.
# Ask only on opening or explicitly refreshing the library. Restricted HA
# accounts can still use the ordinary entity list without template access.
_AREA_TEMPLATE = """
{% set ns = namespace(rooms=[]) %}
{% for id in areas() %}
  {% set ns.rooms = ns.rooms + [[area_name(id), area_entities(id) | list]] %}
{% endfor %}
{{ ns.rooms | to_json }}
"""


# Keep device lookup separate so a large registry or an older template
# engine cannot make the area list or plain entity search fail.
_DEVICE_TEMPLATE = """
{%- set ns = namespace(devices=[], seen=[], hidden=[]) -%}
{%- for entity in states -%}
  {%- set eid = entity.entity_id -%}
  {%- set did = device_id(eid) -%}
  {%- if did and did not in ns.seen -%}
    {%- set ns.seen = ns.seen + [did] -%}
    {%- set name = device_attr(did, 'name_by_user') or device_attr(did, 'name') -%}
    {%- set ns.devices = ns.devices + [[did, name, device_entities(did) | list]] -%}
  {%- endif -%}
  {%- if is_hidden_entity is defined and is_hidden_entity(eid) -%}
    {%- set ns.hidden = ns.hidden + [eid] -%}
  {%- endif -%}
{%- endfor -%}
{{ {'devices': ns.devices, 'hidden': ns.hidden} | to_json }}
"""


def _editor_devices(mod: Any) -> dict[str, Any]:
    if not callable(getattr(mod, "render_template", None)):
        return {}
    try:
        data = json.loads(mod.render_template(_DEVICE_TEMPLATE, timeout=5))
        devices = [
            (did, name, [eid for eid in entities if isinstance(eid, str)])
            for did, name, entities in data["devices"]
            if isinstance(did, str)
            and isinstance(name, str)
            and name
            and isinstance(entities, list)
        ]
        return {
            "devices": sorted(devices, key=lambda item: item[1].casefold()),
            "hidden": [eid for eid in data.get("hidden", []) if isinstance(eid, str)],
        }
    except Exception:
        current_app.logger.debug("native: device lookup unavailable", exc_info=True)
        return {}


def _editor_areas(mod: Any) -> list[tuple[str, list[str]]]:
    if not callable(getattr(mod, "render_template", None)):
        return []
    try:
        rooms = json.loads(mod.render_template(_AREA_TEMPLATE, timeout=4))
        return sorted(
            (name, [eid for eid in ids if isinstance(eid, str)])
            for name, ids in rooms
            if isinstance(name, str) and name and isinstance(ids, list)
        )
    except Exception:
        current_app.logger.debug("native: area lookup unavailable", exc_info=True)
        return []


@bp_admin.get("/<device_id>/entities.json")
def editor_entities(device_id: str) -> Response:
    """Distinguish no configuration, a failed connection and an empty home."""
    _instance(device_id)
    app_obj: Flask = current_app._get_current_object()  # type: ignore[attr-defined]
    mod = _ha_module(app_obj)
    if request.args.get("devices") == "1":
        resp = jsonify(_editor_devices(mod))
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if request.args.get("areas") == "1":
        resp = jsonify(areas=_editor_areas(mod))
        resp.headers["Cache-Control"] = "no-store"
        return resp
    entities: list[dict[str, Any]] = []
    if mod is not None:
        try:
            states = mod.get_states()
        except Exception:
            current_app.logger.info("native: listing entities failed", exc_info=True)
            return jsonify(
                configured=True, entities=[], error="Home Assistant did not respond."
            ), 503  # type: ignore[return-value]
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
                    "picture": bool(attrs.get("entity_picture")),
                    # The drag preview uses this snapshot locally. Never return
                    # the entire attribute dictionary or request services on hover.
                    "preview": {
                        key: attrs[key]
                        for key in (
                            "brightness",
                            "percentage",
                            "current_position",
                            "humidity",
                            "temperature",
                            "current_temperature",
                            "media_title",
                            "media_artist",
                        )
                        if type(attrs.get(key)) in (int, float, str)
                    },
                    "on_off_only": attrs.get("supported_color_modes") == ["onoff"],
                    "diagnostic": attrs.get("entity_category") in ("diagnostic", "config"),
                    **native_kit.capabilities(attrs),
                }
            )
        entities.sort(key=lambda e: (e["domain"], e["name"].lower()))
    resp = jsonify({"configured": mod is not None, "entities": entities})
    resp.headers["Cache-Control"] = "no-store"
    return resp


# -- a picture of a scene, taken by the server ----------------------------------

# Stable IDs shared with tn_glass_t and the editor. Colour targets request RGB565.
_GLASS_KINDS = {"lcd": 0, "ink4": 1, "ink2": 2, "ink6": 3, "ink16": 4}
_PICTURE_INKS = (0, 4, 2, 6, 16)


def display_capabilities(device: Device) -> dict[str, Any]:
    """Target capabilities. The separate firmware field records the last heartbeat."""
    kind = _glass(device)[2]
    levels = _PICTURE_INKS[kind]
    caps: dict[str, Any] = {
        "preview": next(name for name, number in _GLASS_KINDS.items() if number == kind),
        "drawing_primitives": [
            "box",
            "ellipse",
            "polygon",
            "line",
            "arc",
            "text",
            "icon",
            "bar",
            "key",
            "button",
            "toggle",
            "slider",
            "image",
        ],
        "colour_formats": ["#RGB", "#RRGGBB", "theme alias", "@key", "@key.field"],
    }
    if levels in native_pictures.PAPER_INKS:
        caps.update(
            grayscale_levels=levels,
            bits_per_pixel=levels.bit_length() - 1,
            palette=["#" + f"{i * 255 // (levels - 1):02X}" * 3 for i in range(levels)],
        )
    if (device.kind_of or device.id) == "seeed_reterminal_e1003" and levels == 16:
        caps.update(
            controller="IT8951",
            refresh_modes=["GC16 full", "GC16 partial", "quick gray", "A2"],
            default_refresh="GC16",
            partial_grayscale_levels=16,
            refresh_limit="A2 is binary. Fast gray is unverified at 16 levels. Gray edits settle with GC16.",
        )
    return caps


# The page runs the device's own renderer (the WebAssembly build the editor
# previews with), gives it the scene, the values and the pictures, lets its
# animations run out, and paints the result for the screenshot.
_PREVIEW_PAGE = """<!doctype html><meta charset="utf-8">
<style>html,body{margin:0;background:#000;overflow:hidden}canvas{display:block}</style>
<canvas id="c"></canvas>
<script type="module">
import createTn from "/static/native/tn.js";
const here = location.pathname.replace(/\\/$/, "");
try {
  const job = await (await fetch(here + "/job.json")).json();
  const tn = await createTn({ locateFile: (f) => "/static/native/" + f });
  const str = (s) => tn.stringToNewUTF8(s);
  const c = document.getElementById("c");
  c.width = job.w; c.height = job.h;
  if (!tn._tnw_create(job.w, job.h, job.kind)) throw new Error("the renderer could not start");
  if (!tn._tnw_load(str(JSON.stringify(job.scene)))) throw new Error(tn.UTF8ToString(tn._tnw_error()));
  for (const [k, v] of Object.entries(job.values)) tn._tnw_set(str(k), str(JSON.stringify(v)));
  if (job.page) tn._tnw_show_page(job.page);
  const step = (ms) => { for (let t = 0; t < ms; t += 16) tn._tnw_step(16); };
  const inks = job.inks;
  for (let round = 0; round < 3; round++) {
    step(400);
    const asks = [];
    for (let q; (q = tn._tnw_take_image_request()); ) asks.push(tn.UTF8ToString(q).split("\\n"));
    if (!asks.length) break;
    if (!job.ready) {
      // The pictures are not made yet, and making one may need this very
      // browser: say which are wanted and stop, and the server asks again.
      await fetch(here + "/asks?list=" + encodeURIComponent(JSON.stringify(asks)));
      break;
    }
    await Promise.all(asks.map(async ([key, w, h]) => {
      const r = await fetch(`${here}/picture/${encodeURIComponent(key)}?w=${w}&h=${h}&inks=${inks}`);
      if (!r.ok) return;
      const b = new Uint8Array(await r.arrayBuffer());
      if (b.length !== w * h * tn._tnw_image_bpp()) return;
      const p = tn._malloc(b.length);
      tn.HEAPU8.set(b, p);
      tn._tnw_set_image(str(key), Number(w), Number(h), p);
      tn._free(p);
    }));
  }
  step(2600);
  if (job.frames > 1) {
    // The scene over time: the clock is stepped to each frame's moment and
    // the frames are laid out in a grid, which the server cuts up again.
    c.width = job.w * job.cols; c.height = job.h * Math.ceil(job.frames / job.cols);
    const ctx = c.getContext("2d");
    let done = 0;
    for (let i = 0; i < job.frames; i++) {
      const want = job.times[i];
      for (let left = want - done; left > 0; left -= 16) tn._tnw_step(Math.min(16, left));
      done = want;
      const at = tn._tnw_pixels();
      const px = new Uint8ClampedArray(tn.HEAPU8.buffer, at, job.w * job.h * 4).slice();
      ctx.putImageData(new ImageData(px, job.w, job.h), (i % job.cols) * job.w, Math.floor(i / job.cols) * job.h);
    }
  } else {
  const at = tn._tnw_pixels();
  const px = new Uint8ClampedArray(tn.HEAPU8.buffer, at, job.w * job.h * 4).slice();
  c.getContext("2d").putImageData(new ImageData(px, job.w, job.h), 0, 0);
  }
} catch (err) {
  document.body.dataset.error = String(err);
  document.body.append(String(err));
}
window.__tesseraeComposed = true;
</script>"""


def preview_size(device: Device, scene: dict[str, Any]) -> tuple[int, int]:
    """The glass a preview of `scene` is drawn on, in glass pixels."""
    long_side, short_side, _kind = _glass(device)
    if scene.get("orientation") == "portrait":
        return short_side, long_side
    return long_side, short_side


def design_size(w: int, h: int, scale: Any = 1) -> tuple[int, int]:
    """A glass's size in design pixels, the units a scene's sizes are in: one
    design pixel is a glass pixel on a glass 480 on its short side, and the
    scene's own "scale" multiplies every size (tn_core.c, scale_pct)."""
    try:
        factor = float(scale) if scale is not None else 1.0
    except (TypeError, ValueError):
        factor = 1.0
    if factor <= 0:
        factor = 1.0
    per = factor * min(w, h) / 480.0
    return round(w / per), round(h / per)


def render_preview(
    app: Flask,
    device: Device,
    scene: dict[str, Any],
    *,
    page: int = 0,
    glass: str | None = None,
    times: list[int] | None = None,
) -> bytes:
    """A PNG of a scene as the device would draw it: the same renderer, the
    values its sources say now, its pictures. `glass` overrides the device's
    own ("lcd", "ink16", "ink4", "ink2", "ink6").

    With `times` (ms after the usual moment, one per frame, more than one)
    the scene is drawn at each, its virtual clock stepped between them, and the
    PNG is the frames in a grid of ``native_motion.grid_cols`` columns: cut it
    up with ``native_motion.split_grid``. Without it the picture is the one
    frame it always was."""
    from app.native_motion import grid_cols
    from app.renderer import RenderRequest, active_browser_pool, render_to_png, to_loopback_url

    _long, _short, kind = _glass(device)
    w, h = preview_size(device, scene)
    if any(
        isinstance(src, dict) and src.get("on_state") == "locked"
        for src in (scene.get("sources") or {}).values()
    ):
        import copy

        scene = copy.deepcopy(scene)
        native_kit.guard_lock_tiles(scene)
    if glass in _GLASS_KINDS:
        kind = _GLASS_KINDS[glass]
    hub = _hub(app)
    job_doc: dict[str, Any] = {
        "scene": scene,
        "values": resolve_values(app, device, scene),
        "w": w,
        "h": h,
        "kind": kind,
        "inks": _PICTURE_INKS[kind],
        "page": max(0, int(page)),
        "ready": False,
    }
    view_w, view_h = w, h
    if times and len(times) > 1:
        cols = grid_cols(len(times))
        job_doc.update({"frames": len(times), "times": list(times), "cols": cols})
        view_w, view_h = w * cols, h * -(-len(times) // cols)
    ticket = hub.put_job(job_doc)
    job = hub.job(ticket) or {}
    try:
        base = app.config["BASE_URL_FN"]().rstrip("/")
        request_ = RenderRequest(
            url=to_loopback_url(f"{base}/compose/_native/{ticket}"),
            viewport_w=view_w,
            viewport_h=view_h,
        )
        png = bytes(render_to_png(request_, pool=active_browser_pool(app)))
        asks = job.get("asks") or []
        if not asks:
            return png
        # The page wanted pictures. They are made now, with the browser free
        # again (a dashboard shown as a picture is itself a render), and the
        # scene is drawn a second time with them to hand.
        # As the page asks for them (six-colour paper takes full colour).
        inks = _PICTURE_INKS[kind]
        made: dict[str, bytes] = {}
        sources = scene.get("sources") or {}
        for key, pw, ph in asks[:12]:
            source = sources.get(key)
            if not isinstance(source, dict) or "picture" not in source:
                continue
            try:
                body = native_pictures.picture_bytes(
                    app, source, int(pw), int(ph), inks, assets_dir(device)
                )
            except Exception:
                app.logger.info("native: preview picture %s failed", key, exc_info=True)
                continue
            if body is not None:
                made[f"{key}:{int(pw)}x{int(ph)}"] = body
        job["pictures"] = made
        job["ready"] = True
        return bytes(render_to_png(request_, pool=active_browser_pool(app)))
    finally:
        hub.drop_job(ticket)


def _preview_job(ticket: str) -> dict[str, Any]:
    job = _hub().job(ticket) if is_on() else None
    if job is None:
        abort(404)
    return job


@bp_preview.get("/<ticket>")
def preview_page(ticket: str) -> Response:
    _preview_job(ticket)
    resp = Response(_PREVIEW_PAGE, mimetype="text/html")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_preview.get("/<ticket>/job.json")
def preview_job(ticket: str) -> Response:
    job = _preview_job(ticket)
    told = {k: job[k] for k in ("scene", "values", "w", "h", "kind", "page", "ready")}
    # A preview over time says how many frames, at which moments, in how many columns.
    told.update({k: job[k] for k in ("frames", "times", "cols") if k in job})
    resp = Response(json.dumps(told), mimetype="application/json")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp_preview.get("/<ticket>/asks")
def preview_asks(ticket: str) -> Response:
    """The page says which pictures its scene wants, each as [key, w, h]."""
    job = _preview_job(ticket)
    try:
        asked = json.loads(request.args.get("list") or "[]")
    except ValueError:
        asked = []
    job["asks"] = [a for a in asked if isinstance(a, list) and len(a) == 3]
    return Response("", status=204)


@bp_preview.get("/<ticket>/picture/<key>")
def preview_picture(ticket: str, key: str) -> Response:
    job = _preview_job(ticket)
    try:
        name = f"{key}:{int(request.args['w'])}x{int(request.args['h'])}"
    except (KeyError, ValueError):
        abort(400)
    body = (job.get("pictures") or {}).get(name)
    if body is None:
        abort(404)
    return Response(body, mimetype="application/octet-stream")


def register(app: Flask) -> None:
    app.config["NATIVE_HUB"] = NativeHub()
    app.register_blueprint(bp_device)
    app.register_blueprint(bp_admin)
    app.register_blueprint(bp_shared)
    app.register_blueprint(bp_preview)
