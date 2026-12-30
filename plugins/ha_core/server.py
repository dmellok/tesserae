"""ha_core, shared Home Assistant connection + REST helpers.

No widget cell of its own; sibling ha_* widgets reach in via the plugin
registry and call ``get_state`` / ``get_states`` / ``history`` /
``entity_choices`` so all of them share one base URL, token, and TLS
policy. The scheduler also uses its read-only WebSocket state subscription.

Config lives in Settings → Widgets → Home Assistant Core: a base URL and
a Long-Lived Access Token (HA → profile → Long-Lived Access Tokens).
"""

from __future__ import annotations

import contextlib
import http.client
import json
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from flask import current_app

from app.plugin_http import decode_body

USER_AGENT = "tesserae/0.1 (+ha_core)"
_ERROR_DETAIL_BYTES = 2048


def _settings() -> dict[str, Any]:
    store = current_app.config["SETTINGS_STORE"]
    section = store.get_section("plugins") or {}
    return section.get("ha_core") or {}


def base_url() -> str:
    """Configured HA URL with any trailing slash stripped, or ""."""
    return (_settings().get("base_url") or "").strip().rstrip("/")


def token() -> str:
    """The Long-Lived Access Token. Stored as ``token_secret`` on disk per
    the settings_store secret convention."""
    s = _settings()
    return (s.get("token_secret") or s.get("token") or "").strip()


def _verify_tls() -> bool:
    # Default on; only an explicit False opts out (self-signed HTTPS).
    return _settings().get("verify_tls", True) is not False


def _not_configured() -> RuntimeError:
    """The error every call raises when Home Assistant can't be used, said
    precisely enough to act on.

    "Not configured" is true but unhelpful when the operator did configure
    it and the stored token has since become unreadable: that happens when
    the encryption key changes (a recreated container, a restored data
    folder), and the settings read turns the ciphertext into an empty
    string. Telling those apart is the difference between "set this up" and
    "type your token in again"."""
    have_url = bool(base_url())
    try:
        store = current_app.config["SETTINGS_STORE"]
        unreadable = store.unreadable_secrets("plugins", "ha_core")
    except Exception:
        unreadable = set()
    if "token_secret" in unreadable:
        return RuntimeError(
            "Home Assistant token can no longer be decrypted (the encryption key "
            "changed); re-enter it in Settings → Widgets → Home Assistant Core"
        )
    if have_url:
        return RuntimeError(
            "Home Assistant access token is missing; add it in Settings → Widgets "
            "→ Home Assistant Core"
        )
    return RuntimeError("Home Assistant is not configured")


def is_configured() -> bool:
    return bool(base_url() and token())


def _ssl_context() -> ssl.SSLContext | None:
    if _verify_tls():
        return None  # urllib uses the default verifying context
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _headers() -> dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Authorization": f"Bearer {token()}",
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
    }


# After HA answers 401, every request with that same (base_url, token)
# skips the network until this much time has passed and re-raises the 401
# straight away. A rejected token stays rejected, so without the cooldown
# each preview, push and poll sends HA another doomed request, and HA logs
# each one as an invalid login (and with ip_ban_enabled, can end up
# banning this host) (#444). Changing the token or URL in Settings changes
# the key, so the next request goes out immediately.
#
# HA also answers 401 when a good token belongs to a user who is not an
# administrator and the endpoint is admin-only. That says nothing about
# the token, so it backs off the admin-only endpoints alone: counting it
# against everything blanked every entity and service widget for five
# minutes each time the OpenDisplay poll asked for a template (#553).
_AUTH_COOLDOWN_S = 300.0
_ADMIN_ONLY_PATHS = ("/api/template", "/api/diagnostics/")
_auth_lock = threading.Lock()
_auth_failure: tuple[tuple[str, str], float, str, str] | None = None
_admin_failure: tuple[tuple[str, str], float, str, str] | None = None


def _reset_auth_cooldown() -> None:
    global _auth_failure, _admin_failure
    with _auth_lock:
        _auth_failure = None
        _admin_failure = None


def _admin_only(url: str) -> bool:
    root = base_url()
    path = url[len(root) :] if url.startswith(root) else url
    return path.startswith(_ADMIN_ONLY_PATHS)


def _urlopen(req: urllib.request.Request, *, timeout: float) -> http.client.HTTPResponse:
    """``urlopen`` that never leaks the socket of an error response.

    On a non-2xx answer, ``urlopen`` raises ``HTTPError``, and that error
    is itself the still-open response. The caller's ``with`` block never
    starts, so nothing closes it. The error then lives on in tracebacks,
    in the states cache, and in widget error paths until a garbage-collector
    pass happens to free it. Meanwhile the socket sits in CLOSE_WAIT. With a
    revoked token that means one more stuck socket per poll, until the
    process runs out of file descriptors and waitress can no longer accept
    connections (#444). Callers only need ``code`` / ``reason`` (see
    ``coerce_error``), so the body is closed here before re-raising."""
    global _auth_failure, _admin_failure
    key = (base_url(), token())
    admin_only = _admin_only(req.full_url)
    with _auth_lock:
        failures = (_auth_failure, _admin_failure if admin_only else None)
    for failure in failures:
        if failure is None:
            continue
        f_key, ts, f_url, f_reason = failure
        if f_key == key and time.monotonic() - ts < _AUTH_COOLDOWN_S:
            raise _refusal(f_url, f_reason)
    try:
        resp: http.client.HTTPResponse = urllib.request.urlopen(
            req, timeout=timeout, context=_ssl_context()
        )
        return resp
    except urllib.error.HTTPError as err:
        # Keep the start of the body before closing it: HA puts the reason a
        # service call failed there ("the tag is out of range"), and the bare
        # status line ("HTTP Error 500") says nothing an operator can act on.
        detail = ""
        with contextlib.suppress(Exception):
            detail = err.read(_ERROR_DETAIL_BYTES).decode("utf-8", "replace")
        err.close()
        err.tesserae_detail = detail  # type: ignore[attr-defined]
        if err.code == 401:
            failed = (key, time.monotonic(), req.full_url, str(err.reason))
            with _auth_lock:
                if admin_only:
                    _admin_failure = failed
                else:
                    _auth_failure = failed
        raise


def error_detail(exc: BaseException) -> str:
    """The reason HA gave for a failed request, or "".

    HA answers a failed service call with ``{"message": "..."}``; anything
    else is returned as the trimmed text it sent."""
    raw = getattr(exc, "tesserae_detail", "")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = raw.strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        return text[:300]
    if isinstance(parsed, dict) and isinstance(parsed.get("message"), str):
        return str(parsed["message"]).strip()[:300]
    return text[:300]


def request_json(path: str, *, timeout: int = 10) -> Any:
    """GET ``<base_url><path>`` with auth, return the parsed JSON body.

    Raises on missing config or HTTP errors so each widget can decide how
    to surface them (see ``coerce_error``). ``path`` must start with '/'.
    """
    if not is_configured():
        raise _not_configured()
    req = urllib.request.Request(base_url() + path, headers=_headers(), method="GET")
    with _urlopen(req, timeout=timeout) as resp:
        return json.loads(decode_body(resp).decode("utf-8"))


def call_service_with_response(
    domain: str,
    service: str,
    *,
    data: dict[str, Any] | None = None,
    timeout: int = 10,
) -> dict[str, Any]:
    """POST ``/api/services/<domain>/<service>?return_response`` with the
    given payload, return the parsed JSON body.

    HA 2024.5+ exposes ``return_response`` so a service call can give the
    caller a payload back (rather than just emitting state changes). Used
    here by ``ha_todo`` against ``todo.get_items``, that's the only
    sensible way to read todo items via REST without WebSocket
    subscriptions.

    Response shape on success:
    ``{"changed_states": [...], "service_response": {<entity_id>: {...}}}``

    Raises on missing config or HTTP errors so the caller can decide how
    to surface them (see ``coerce_error``)."""
    if not is_configured():
        raise _not_configured()
    path = f"/api/services/{quote(domain)}/{quote(service)}?return_response"
    body = json.dumps(data or {}).encode("utf-8")
    req = urllib.request.Request(base_url() + path, data=body, headers=_headers(), method="POST")
    with _urlopen(req, timeout=timeout) as resp:
        payload = json.loads(decode_body(resp).decode("utf-8"))
    _invalidate_states_cache()
    return payload if isinstance(payload, dict) else {}


def call_service(
    domain: str,
    service: str,
    *,
    data: dict[str, Any] | None = None,
    timeout: int = 10,
) -> list[dict[str, Any]]:
    """POST ``/api/services/<domain>/<service>`` (a plain fire-and-forget
    service call), return the list of changed-state dicts HA echoes back.

    Use this for actuators like ``light.turn_on`` / ``switch.toggle`` /
    ``cover.open``. It does NOT append ``return_response``: HA rejects that
    with 400 for any service that doesn't support returning a payload (most
    don't), which is the wrong tool for a touch action that just wants the
    service to run. ``call_service_with_response`` is only for the handful
    of services that DO return data (``todo.get_items`` et al).

    Raises on missing config or HTTP errors so the caller can surface them."""
    if not is_configured():
        raise _not_configured()
    path = f"/api/services/{quote(domain)}/{quote(service)}"
    body = json.dumps(data or {}).encode("utf-8")
    req = urllib.request.Request(base_url() + path, data=body, headers=_headers(), method="POST")
    with _urlopen(req, timeout=timeout) as resp:
        raw = decode_body(resp).decode("utf-8")
    _invalidate_states_cache()
    try:
        parsed = json.loads(raw) if raw.strip() else []
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def upload_media(
    folder_id: str,
    filename: str,
    content: bytes,
    *,
    content_type: str = "image/png",
    timeout: int = 30,
) -> str:
    """POST a file to ``/api/media_source/local_source/upload`` and return
    the media-source id HA stored it under.

    ``folder_id`` is the target folder as a media-source id, for example
    ``media-source://media_source/local/tesserae``. HA creates the folder
    when it is missing and replaces a file of the same name, so a stable
    filename never accumulates. This is the endpoint HA's own media browser
    uploads through. It lets a Tesserae that does not share a filesystem
    with HA (Docker, Proxmox, bare metal) hand HA a frame.

    HA only accepts image / video / audio content types, caps an upload at
    20 MB, and answers 401 unless the token belongs to an administrator.
    Raises on missing config or HTTP errors so the caller can surface them."""
    if not is_configured():
        raise _not_configured()
    boundary = f"tesserae-{uuid.uuid4().hex}"
    safe_name = filename.replace('"', "")
    body = b"".join(
        [
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="media_content_id"\r\n\r\n',
            folder_id.encode("utf-8"),
            f"\r\n--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'.encode(),
            f"Content-Type: {content_type}\r\n\r\n".encode(),
            content,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    headers = _headers()
    headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    req = urllib.request.Request(
        base_url() + "/api/media_source/local_source/upload",
        data=body,
        headers=headers,
        method="POST",
    )
    with _urlopen(req, timeout=timeout) as resp:
        raw = decode_body(resp).decode("utf-8")
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    media_id = payload.get("media_content_id") if isinstance(payload, dict) else None
    return str(media_id) if media_id else f"{folder_id.rstrip('/')}/{filename}"


def ws_command(command: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
    """Send one command over HA's WebSocket API and return its ``result``
    message, successful or not; the caller reads ``success`` and ``error``.

    For the things HA does not offer over REST. Opens a short-lived socket:
    authenticate, send the one command, close. Raises on missing config, a
    refused login, a transport error or no answer inside ``timeout``."""
    if not is_configured():
        raise _not_configured()
    from websockets.sync.client import connect

    url = base_url()
    ws_url = "wss://" + url[8:] if url.startswith("https://") else "ws://" + url.split("://", 1)[-1]
    ws_url = ws_url.rstrip("/") + "/api/websocket"
    ssl_context = _ssl_context() if ws_url.startswith("wss://") else None
    extra: dict[str, Any] = {"ssl": ssl_context} if ssl_context is not None else {}
    with connect(
        ws_url,
        open_timeout=timeout,
        close_timeout=2,
        user_agent_header=USER_AGENT,
        max_size=1 << 20,
        **extra,
    ) as ws:
        hello = json.loads(ws.recv(timeout=timeout))
        if hello.get("type") != "auth_required":
            raise RuntimeError(f"unexpected Home Assistant greeting: {hello.get('type')}")
        ws.send(json.dumps({"type": "auth", "access_token": token()}))
        answer = json.loads(ws.recv(timeout=timeout))
        if answer.get("type") != "auth_ok":
            raise RuntimeError("Home Assistant refused the access token")
        ws.send(json.dumps({**command, "id": 1}))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Home Assistant did not answer {command.get('type')}")
            result = json.loads(ws.recv(timeout=remaining))
            if result.get("id") == 1 and result.get("type") == "result":
                return dict(result)


@contextlib.contextmanager
def ws_open(*, timeout: float = 15.0) -> Iterator[Any]:
    """An authenticated socket to HA's WebSocket API, for a command that goes
    on answering after its result (a subscription: a camera's WebRTC
    session). The caller sends its commands as JSON text with ids of its own
    and reads what comes with ``recv(timeout)``, which raises TimeoutError
    when nothing does. What the command set up lasts as long as the socket.
    Raises as ws_command does."""
    if not is_configured():
        raise _not_configured()
    from websockets.sync.client import connect

    url = base_url()
    ws_url = "wss://" + url[8:] if url.startswith("https://") else "ws://" + url.split("://", 1)[-1]
    ws_url = ws_url.rstrip("/") + "/api/websocket"
    ssl_context = _ssl_context() if ws_url.startswith("wss://") else None
    extra: dict[str, Any] = {"ssl": ssl_context} if ssl_context is not None else {}
    with connect(
        ws_url,
        open_timeout=timeout,
        close_timeout=2,
        user_agent_header=USER_AGENT,
        max_size=1 << 20,
        **extra,
    ) as ws:
        hello = json.loads(ws.recv(timeout=timeout))
        if hello.get("type") != "auth_required":
            raise RuntimeError(f"unexpected Home Assistant greeting: {hello.get('type')}")
        ws.send(json.dumps({"type": "auth", "access_token": token()}))
        answer = json.loads(ws.recv(timeout=timeout))
        if answer.get("type") != "auth_ok":
            raise RuntimeError("Home Assistant refused the access token")
        yield ws


def auth_retry_after() -> float:
    """Seconds left in the shared rejected-token cooldown for these settings."""
    key = (base_url(), token())
    with _auth_lock:
        failure = _auth_failure
    if failure is None or failure[0] != key:
        return 0.0
    return max(0.0, _AUTH_COOLDOWN_S - (time.monotonic() - failure[1]))


def _event_auth_refused(url: str, access_token: str) -> urllib.error.HTTPError:
    global _auth_failure
    reason = "Home Assistant refused the access token"
    with _auth_lock:
        _auth_failure = ((url, access_token), time.monotonic(), url + "/api/websocket", reason)
    return _refusal(url + "/api/websocket", reason)


def _refusal(url: str, reason: str) -> urllib.error.HTTPError:
    # HTTPError creates a file wrapper even for a synthetic, bodyless refusal.
    err = urllib.error.HTTPError(url, 401, reason, None, None)  # type: ignore[arg-type]
    err.close()
    return err


def watch_state_changes(
    stop: threading.Event, on_snapshot: Any, on_change: Any, *, is_needed: Any = None
) -> None:
    """One read-only event session, using the shared HA credentials and TLS policy.

    Subscribe before fetching the initial snapshot so no state change falls
    between them. The host owns reconnect/backoff and cache freshness.
    """
    if not is_configured():
        raise _not_configured()
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect

    url, access_token = base_url(), token()
    if auth_retry_after() > 0:
        raise _refusal(url + "/api/websocket", "access token on cooldown")
    ws_url = "wss://" + url[8:] if url.startswith("https://") else "ws://" + url.split("://", 1)[-1]
    ws_url = ws_url.rstrip("/") + "/api/websocket"
    extra: dict[str, Any] = {"ssl": _ssl_context()} if ws_url.startswith("wss://") else {}
    try:
        socket = connect(
            ws_url,
            open_timeout=10,
            close_timeout=1,
            user_agent_header=USER_AGENT,
            max_size=16 << 20,
            **extra,
        )
    except InvalidStatus as err:
        if err.response.status_code == 401:
            raise _event_auth_refused(url, access_token) from None
        raise
    with socket as ws:
        if json.loads(ws.recv(timeout=10)).get("type") != "auth_required":
            raise RuntimeError("unexpected Home Assistant greeting")
        ws.send(json.dumps({"type": "auth", "access_token": access_token}))
        if json.loads(ws.recv(timeout=10)).get("type") != "auth_ok":
            raise _event_auth_refused(url, access_token)
        ws.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "state_changed"}))
        subscribed = json.loads(ws.recv(timeout=10))
        if subscribed.get("id") != 1 or not subscribed.get("success"):
            raise RuntimeError("Home Assistant refused state events")
        ws.send(json.dumps({"id": 2, "type": "get_states"}))
        snapshot_due = time.monotonic() + 10
        have_snapshot = False
        next_check = 0.0
        while not stop.is_set():
            # At most once a second, however many events arrive: both checks
            # read settings or lineups from disk, and a busy Home Assistant
            # sends tens of events a second. A quiet stream still gets here
            # once a second through the receive timeout below.
            if time.monotonic() >= next_check:
                if is_needed is not None and not is_needed():
                    return
                # Reconnect after a settings change, without logging credentials.
                if (base_url(), token()) != (url, access_token):
                    return
                next_check = time.monotonic() + 1.0
            try:
                message = json.loads(ws.recv(timeout=1))
            except TimeoutError:
                if not have_snapshot and time.monotonic() >= snapshot_due:
                    raise TimeoutError("Home Assistant state snapshot timed out") from None
                continue
            if message.get("id") == 2 and message.get("type") == "result":
                if not message.get("success") or not isinstance(message.get("result"), list):
                    raise RuntimeError("Home Assistant state snapshot failed")
                on_snapshot(message["result"])
                have_snapshot = True
            elif message.get("id") == 1 and message.get("type") == "event":
                data = (message.get("event") or {}).get("data") or {}
                entity_id = data.get("entity_id")
                if isinstance(entity_id, str):
                    on_change(entity_id, data.get("new_state"))


def remove_media(media_id: str, *, timeout: float = 15.0) -> bool:
    """Delete one file from HA's local media folder. True when HA removed it
    or it was already gone.

    HA only offers this over its WebSocket API (``media_source/local_source/
    remove``, administrators only). Used to take an uploaded OpenDisplay
    frame back out when its device is removed. Raises on missing config, a
    refused login or a transport error."""
    result = ws_command(
        {"type": "media_source/local_source/remove", "media_content_id": media_id},
        timeout=timeout,
    )
    if result.get("success"):
        return True
    code = (result.get("error") or {}).get("code")
    if code == "not_found":
        return True
    message = (result.get("error") or {}).get("message") or code or "refused"
    raise RuntimeError(f"Home Assistant would not remove the file: {message}")


# The theme list only changes when someone edits themes.yaml or installs a
# theme, and the page editor asks for it on every load, so one answer is
# kept for a minute. A failure is kept too, so an unreachable HA costs the
# editor one timeout rather than one per load. Keyed on (base_url, token)
# like the caches below.
_THEMES_TTL_S = 60.0
_THEMES_TIMEOUT_S = 4.0
_themes_lock = threading.Lock()
_themes_cache: tuple[tuple[str, str], float, list[str] | Exception] | None = None


def theme_names() -> list[str]:
    """Names of the themes installed in Home Assistant, sorted, without the
    built-in default. HA lists them only over WebSocket
    (``frontend/get_themes``)."""
    global _themes_cache
    key = (base_url(), token())
    with _themes_lock:
        if _themes_cache is not None:
            cached_key, ts, value = _themes_cache
            if cached_key == key and time.monotonic() - ts < _THEMES_TTL_S:
                if isinstance(value, Exception):
                    raise value
                return value
        try:
            result = ws_command({"type": "frontend/get_themes"}, timeout=_THEMES_TIMEOUT_S)
            if not result.get("success"):
                error = result.get("error") or {}
                raise RuntimeError(str(error.get("message") or error.get("code") or "refused"))
            themes = (result.get("result") or {}).get("themes") or {}
            names = sorted((str(name) for name in themes), key=str.lower)
        except Exception as err:
            _themes_cache = (key, time.monotonic(), err)
            raise
        _themes_cache = (key, time.monotonic(), names)
        return names


def theme_choices() -> list[dict[str, str]]:
    """Powers a theme dropdown (``choices_from: "theme"``): HA's default
    theme as the blank choice, then each installed theme by name. Unconfigured
    or unreachable gives the same single guidance option as
    ``entity_choices``."""
    if not is_configured():
        return [
            {"value": "", "label": "Set HA URL + token in Settings → Widgets → Home Assistant Core"}
        ]
    try:
        names = theme_names()
    except Exception:
        return [{"value": "", "label": "Home Assistant unreachable, check URL + token"}]
    return [
        {"value": "", "label": "Home Assistant default"},
        *({"value": name, "label": name} for name in names),
    ]


def render_template(template: str, *, timeout: int = 10) -> str:
    """POST ``/api/template`` and return the rendered text.

    HA renders the Jinja template with its own device / entity helpers
    (``integration_entities``, ``device_id``, ``device_attr`` …), which
    aren't reachable through the plain state REST API. Used to pull the
    device registry (e.g. list an integration's devices) without a
    WebSocket connection. Raises on missing config or HTTP errors.
    """
    if not is_configured():
        raise _not_configured()
    body = json.dumps({"template": template}).encode("utf-8")
    req = urllib.request.Request(
        base_url() + "/api/template", data=body, headers=_headers(), method="POST"
    )
    with _urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


# Short-TTL caches. The page editor hydrates every cell on each preview
# cycle and resolves an entity dropdown per ha_* widget on load; without
# caching each of those costs a full ``/api/states`` dump (hundreds of KB
# on a real install). A single dump per few seconds is fresh enough for a
# preview or a panel push, so all callers inside the window share one
# request. Errors are cached for the same window so an unreachable HA
# fails fast once instead of stacking sequential 10 s timeouts. History
# is cached longer: a 24 h sparkline's shape doesn't change within a
# couple of minutes. Both caches key on (base_url, token) so a settings
# change invalidates them implicitly.
_STATES_TTL_S = 5.0
_HISTORY_TTL_S = 120.0
_HISTORY_CACHE_MAX = 256

_states_lock = threading.Lock()
_states_cache: tuple[tuple[str, str], float, list[dict[str, Any]] | Exception] | None = None
_history_lock = threading.Lock()
_history_cache: dict[tuple[str, str, str, int], tuple[float, list[dict[str, Any]]]] = {}


def _invalidate_states_cache() -> None:
    """Drop the cached states dump. Called after every service call so a
    touch action's re-render (tap echo, overlay refresh) reads the
    post-toggle state instead of a dump from a few seconds ago."""
    global _states_cache
    with _states_lock:
        _states_cache = None


def get_states() -> list[dict[str, Any]]:
    """All entity states: ``[{entity_id, state, attributes, ...}, ...]``.

    Served from a shared short-TTL cache (see above); callers must treat
    the returned list as read-only. Holding the lock across the fetch is
    deliberate: concurrent cell hydrations queue behind one request and
    then all hit the cache, instead of racing N identical dumps."""
    global _states_cache
    key = (base_url(), token())
    with _states_lock:
        if _states_cache is not None:
            cached_key, ts, value = _states_cache
            if cached_key == key and time.monotonic() - ts < _STATES_TTL_S:
                if isinstance(value, Exception):
                    raise value
                return value
        try:
            data = request_json("/api/states")
        except Exception as err:
            _states_cache = (key, time.monotonic(), err)
            raise
        states = data if isinstance(data, list) else []
        _states_cache = (key, time.monotonic(), states)
        return states


def get_state(entity_id: str) -> dict[str, Any]:
    """A single entity's state dict."""
    data = request_json(f"/api/states/{quote(entity_id)}")
    return data if isinstance(data, dict) else {}


def history(entity_id: str, *, hours: int = 24, timeout: int = 12) -> list[dict[str, Any]]:
    """Recent state changes for one entity over the last ``hours``.

    Uses ``/api/history/period`` with ``minimal_response`` so each sample
    is just ``{state, last_changed}``, enough for a sparkline without the
    attribute payload. Returns the (possibly empty) sample list, served
    from a per-entity TTL cache (errors are not cached)."""
    key = (base_url(), token(), entity_id, hours)
    with _history_lock:
        hit = _history_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < _HISTORY_TTL_S:
            return hit[1]
    now = datetime.now(UTC)
    start = (now - timedelta(hours=hours)).isoformat()
    # end_time is explicit because HA ends the period one day after the
    # start when it's omitted, so anything over 24 hours came back as
    # only its oldest day (#339).
    path = (
        f"/api/history/period/{quote(start)}"
        f"?filter_entity_id={quote(entity_id)}"
        f"&end_time={quote(now.isoformat())}"
        "&minimal_response&significant_changes_only"
    )
    data = request_json(path, timeout=timeout)
    samples: list[dict[str, Any]] = []
    if isinstance(data, list) and data and isinstance(data[0], list):
        samples = [s for s in data[0] if isinstance(s, dict)]
    with _history_lock:
        if len(_history_cache) >= _HISTORY_CACHE_MAX:
            _history_cache.clear()
        _history_cache[key] = (time.monotonic(), samples)
    return samples


def statistics(
    entity_id: str, *, hours: int = 24 * 7, period: str = "hour", timeout: float = 15.0
) -> list[dict[str, Any]]:
    """Home Assistant's long-term statistics for one entity over the last
    ``hours``: ``[{start, mean, min, max}, ...]`` oldest first, ``start`` in
    seconds since the epoch, one row a ``period`` ("5minute", "hour", "day").

    Read over the WebSocket API (``recorder/statistics_during_period``), which
    is the only way HA offers them. An entity HA keeps no statistics for (one
    with no ``state_class``: a door, a switch) gives ``[]``. Cached as history
    is; raises when HA refuses or cannot be reached (errors are not cached)."""
    key = (base_url(), token(), f"statistics:{period}:{entity_id}", hours)
    with _history_lock:
        hit = _history_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < _HISTORY_TTL_S:
            return hit[1]
    now = datetime.now(UTC)
    result = ws_command(
        {
            "type": "recorder/statistics_during_period",
            "start_time": (now - timedelta(hours=hours)).isoformat(),
            "end_time": now.isoformat(),
            "statistic_ids": [entity_id],
            "period": period,
            "types": ["mean", "min", "max"],
        },
        timeout=timeout,
    )
    if not result.get("success"):
        error = result.get("error") or {}
        raise RuntimeError(str(error.get("message") or error.get("code") or "refused"))
    rows: list[dict[str, Any]] = []
    for row in (result.get("result") or {}).get(entity_id) or []:
        if not isinstance(row, dict):
            continue
        start = row.get("start")
        if isinstance(start, (int, float)) and not isinstance(start, bool):
            # Newer HA says milliseconds since the epoch, older an ISO time.
            at = float(start) / 1000.0 if start > 1e11 else float(start)
        else:
            try:
                at = datetime.fromisoformat(str(start).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
        rows.append(
            {"start": at, "mean": row.get("mean"), "min": row.get("min"), "max": row.get("max")}
        )
    rows.sort(key=lambda r: float(r["start"]))
    with _history_lock:
        if len(_history_cache) >= _HISTORY_CACHE_MAX:
            _history_cache.clear()
        _history_cache[key] = (time.monotonic(), rows)
    return rows


def friendly_name(state: dict[str, Any]) -> str:
    """Best label for an entity: its friendly_name, else the entity_id."""
    attrs = state.get("attributes") or {}
    return str(attrs.get("friendly_name") or state.get("entity_id") or "")


def entity_choices(domains: tuple[str, ...] | None = None) -> list[dict[str, str]]:
    """Powers the editor's entity dropdown (``choices_from: "entity"``).

    Lists every entity (optionally filtered to the given domains, e.g.
    ``("climate",)``) as ``{value: entity_id, label: "Friendly (id)"}``.
    When HA isn't configured or is unreachable, returns a single guidance
    option instead of an empty dropdown so the editor explains itself."""
    if not is_configured():
        return [
            {"value": "", "label": "Set HA URL + token in Settings → Widgets → Home Assistant Core"}
        ]
    try:
        states = get_states()
    except Exception:
        return [{"value": "", "label": "Home Assistant unreachable, check URL + token"}]
    out: list[dict[str, str]] = []
    for st in states:
        eid = str(st.get("entity_id") or "")
        if not eid:
            continue
        if domains and eid.split(".", 1)[0] not in domains:
            continue
        name = friendly_name(st)
        label = f"{name} ({eid})" if name and name != eid else eid
        out.append({"value": eid, "label": label})
    out.sort(key=lambda c: c["label"].lower())
    return out


def coerce_error(err: Exception) -> str:
    """Friendly one-line error for widgets to surface."""
    if isinstance(err, urllib.error.HTTPError):
        reason = err.reason
        if err.code == 401:
            reason = "unauthorized, check the access token"
        elif err.code == 404:
            reason = "not found, check the entity id"
        return f"Home Assistant HTTP {err.code}: {reason}"
    if isinstance(err, urllib.error.URLError):
        return f"Home Assistant unreachable: {err.reason}"
    return f"{type(err).__name__}: {err}"
