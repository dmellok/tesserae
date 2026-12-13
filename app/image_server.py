"""A self-hosted image server: one on your network that speaks OpenAI's
Images API, such as stable-diffusion.cpp's ``sd-server`` or LocalAI.

Chosen as "Self-hosted" under Settings › Generative AI. Its address, the size
it paints at and an optional key of its own are stored as
``app.image_server.url``, ``.size`` and ``.api_key``; the environment's
``TESSERAE_IMAGE_SERVER_URL``, ``TESSERAE_IMAGE_SERVER_SIZE`` and
``TESSERAE_IMAGE_SERVER_KEY`` stand in for any left unset. ``.model``
(``TESSERAE_IMAGE_SERVER_MODEL``) names the model for a server that has
several, and ``.timeout`` (``TESSERAE_IMAGE_SERVER_TIMEOUT``) is how many
seconds one picture may take. With it chosen,
:class:`app.fal.FalClient` sends every edit and text-to-picture call there,
whatever model a widget asked for.

It shares the Images API's two calls with :mod:`app.openai_images`
(``/images/edits`` with the reference pictures as files, ``/images/generations``
from words alone; the picture comes back inline as base64), with three
differences: it paints at the size set for it rather than GPT Image's fixed
sizes, it is given longer (it paints one picture at a time, so a widget's
batch waits in its queue), and it costs nothing, so the budget is not
charged. It is only ever sent its own key, never the OpenAI one.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import Any

from app import openai_images

FIELDS: list[dict[str, Any]] = [
    {"name": "url", "type": "string", "default": ""},
    {"name": "size", "type": "number", "default": 0},
    {"name": "api_key", "secret": True},
    {"name": "model", "type": "string", "default": ""},
    {"name": "timeout", "type": "number", "default": 0},
]
# What every "is there a key" gate is given when the server has an address
# but no key: such servers ignore the header, and none is sent.
NO_KEY = "none"
# The longer edge it paints at when none is set: small enough for a home
# GPU, large enough for any e-ink panel.
DEFAULT_EDGE = 1024
# How long one picture may take. The server paints one at a time, so a
# widget that starts several waits for the ones ahead of it.
TIMEOUT_S = 600.0
# The model named when none is set; a server with one model loaded ignores it.
MODEL = "default"
# What a time limit may be set to, in seconds.
TIMEOUT_RANGE = (30, 3600)

_BOUND_STORE: Any = None


class ImageServerError(Exception):
    """A call that did not produce a picture, with a sentence for the widget."""

    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth


def bind_store(store: Any) -> None:
    """Remember the settings store, for painting threads with no app context."""
    global _BOUND_STORE
    _BOUND_STORE = store


def _stored(store: Any, name: str) -> str:
    if store is None:
        return ""
    try:
        vals = store.get_for_runtime("app", "image_server", FIELDS)
    except Exception:
        return ""
    return str(vals.get(name) or "").strip()


def _setting(name: str) -> str:
    store = None
    with contextlib.suppress(Exception):
        from flask import current_app

        store = current_app.config.get("SETTINGS_STORE")
    return _stored(store, name) or _stored(_BOUND_STORE, name)


def clean_url(value: str) -> str:
    """An address as typed, made usable: no spaces or trailing slash, and
    ``http://`` when no scheme was given. Empty stays empty, and so does
    anything that is not a web address (``file://``, ``ftp://``): the server
    is only ever asked over HTTP."""
    url = (value or "").strip().rstrip("/")
    if url and "://" not in url:
        url = f"http://{url}"
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return url


def url() -> str:
    """The server's address, or empty when none is set."""
    return clean_url(_setting("url") or os.environ.get("TESSERAE_IMAGE_SERVER_URL", ""))


def edge() -> int:
    """The longer edge, in pixels, it paints at."""
    raw = _setting("size") or os.environ.get("TESSERAE_IMAGE_SERVER_SIZE", "")
    try:
        px = int(float(raw))
    except (TypeError, ValueError):
        return DEFAULT_EDGE
    return max(256, min(px, 2048)) if px > 0 else DEFAULT_EDGE


def model() -> str:
    """The model to ask for."""
    return _setting("model") or os.environ.get("TESSERAE_IMAGE_SERVER_MODEL", "").strip() or MODEL


def seconds(raw: Any, default: float, bounds: tuple[int, int] = TIMEOUT_RANGE) -> float:
    """A time limit as set: within ``bounds``, else ``default`` when unset."""
    try:
        got = float(raw)
    except (TypeError, ValueError):
        return default
    return float(max(bounds[0], min(got, bounds[1]))) if got > 0 else default


def time_limit() -> float:
    """How long one picture may take, in seconds."""
    return seconds(
        _setting("timeout") or os.environ.get("TESSERAE_IMAGE_SERVER_TIMEOUT", ""), TIMEOUT_S
    )


def own_key() -> str:
    """The server's own key, if it was given one."""
    return _setting("api_key") or os.environ.get("TESSERAE_IMAGE_SERVER_KEY", "").strip()


def resolve_key() -> str:
    """Its key, :data:`NO_KEY` for a server that needs none, or empty when
    there is no server to paint with."""
    if not url():
        return ""
    return own_key() or NO_KEY


def size_for(aspect: str, longer: int) -> str:
    """The size nearest ``aspect`` with ``longer`` as its longer side, both
    sides multiples of 16 as diffusion models want them."""
    try:
        a, b = (float(v) for v in aspect.split(":", 1))
    except (AttributeError, ValueError):
        a, b = 4.0, 3.0
    if a <= 0 or b <= 0:
        a, b = 4.0, 3.0
    w, h = (longer, longer * b / a) if a >= b else (longer * a / b, longer)
    w, h = (max(16, round(v / 16) * 16) for v in (w, h))
    return f"{w}x{h}"


def _headers(key: str) -> dict[str, str]:
    head = {"Accept": "application/json", "User-Agent": openai_images.USER_AGENT}
    if key and key != NO_KEY:
        head["Authorization"] = f"Bearer {key}"
    return head


def _post(address: str, body: bytes, content_type: str, key: str, timeout: float) -> Any:
    req = urllib.request.Request(
        address,
        data=body,
        headers={**_headers(key), "Content-Type": content_type},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def explain(err: Exception) -> str:
    if isinstance(err, urllib.error.HTTPError):
        detail = ""
        with contextlib.suppress(Exception):
            payload = json.loads(err.read(2000).decode("utf-8", "replace"))
            detail = str((payload.get("error") or {}).get("message") or payload.get("error") or "")
        if err.code in (401, 403):
            return f"The image server refused the key (HTTP {err.code})"
        return f"The image server answered HTTP {err.code}{': ' + detail[:200] if detail else ''}"
    if isinstance(err, urllib.error.URLError):
        return f"The image server could not be reached ({err.reason})"
    if isinstance(err, TimeoutError):
        return "The image server took too long to answer"
    return f"{type(err).__name__}: {str(err)[:200]}"


def generate(
    key: str,
    prompt: str,
    *,
    refs: Sequence[str] = (),
    aspect: str = "4:3",
    timeout: float | None = None,
) -> bytes:
    """One picture: an edit from ``refs`` when there are any, else one from
    words alone, at the size set for the server. Raises :class:`ImageServerError`."""
    base = url()
    if not base:
        raise ImageServerError("no image server address")
    wait = time_limit() if timeout is None else timeout
    fields = {
        "model": model(),
        "prompt": prompt,
        "size": size_for(aspect, edge()),
        "output_format": "jpeg",
        "n": "1",
    }
    try:
        if refs:
            files = [
                ("image[]", *openai_images._ref_bytes(r))
                for r in list(refs)[: openai_images.MAX_REFS]
            ]
            body, ctype = openai_images._multipart(fields, files)
            answer = _post(f"{base}/images/edits", body, ctype, key, wait)
        else:
            payload = {k: (1 if k == "n" else v) for k, v in fields.items()}
            answer = _post(
                f"{base}/images/generations",
                json.dumps(payload).encode("utf-8"),
                "application/json",
                key,
                wait,
            )
    except openai_images.OpenAIError as err:
        raise ImageServerError(str(err)) from err
    except Exception as err:
        auth = isinstance(err, urllib.error.HTTPError) and err.code in (401, 403)
        raise ImageServerError(explain(err), auth=auth) from err
    data = answer.get("data") if isinstance(answer, dict) else None
    first = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    b64 = first.get("b64_json")
    if not b64:
        raise ImageServerError("The image server sent no picture")
    try:
        raw = base64.b64decode(b64)
    except (ValueError, TypeError) as err:
        raise ImageServerError("The image server sent a picture that could not be read") from err
    if not raw:
        raise ImageServerError("The image server sent an empty picture")
    return raw


def check(timeout: float = 8.0) -> tuple[bool, str]:
    """(ok, a sentence). Lists the server's models, which paints nothing."""
    base = url()
    if not base:
        return False, "No image server address to check."
    req = urllib.request.Request(f"{base}/models", headers=_headers(resolve_key()))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            return False, f"The image server at {base} refused the key."
        return False, f"The image server at {base} answered HTTP {err.code}."
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as err:
        return False, f"The image server at {base} could not be reached ({type(err).__name__})."
    ids = sorted(str(m.get("id")) for m in (payload.get("data") or []) if isinstance(m, dict))
    return True, f"The image server at {base} answered" + (
        f", offering {', '.join(ids[:3])}." if ids else "."
    )
