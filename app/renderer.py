"""Headless-browser screenshot pipeline.

Wraps Playwright's sync API. The composer route ``/compose/<id>`` is what
Chromium points at; the screenshot of that URL is the composition-orientation
PNG that every renderer plugin's ``transform()`` then takes as input.

The screenshot is always at the panel's exact pixel size, no resampling, no
DPR scaling. ``device_scale_factor=1`` is load-bearing.

Two execution paths:

* **Cold path** (``render_to_png(request)``), spins up a fresh ``sync_playwright``
  + Chromium per call. ~1–2 s overhead per render. Used when the
  ``keep_browser_warm`` toggle is off (low-memory deployments).
* **Warm path** (``render_to_png(request, pool=BrowserPool)``), reuses a
  long-lived browser owned by a dedicated worker thread, creating a fresh
  ``context`` per render so state never leaks between pushes. ~200 ms per
  render after the first warm-up. The dedicated thread is required because
  Playwright's sync API isn't thread-safe.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import json
import logging
import os
import queue
import struct
import tempfile
import threading
import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final, Literal, TypeVar, cast
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.sax.saxutils import escape as xml_escape

from playwright.sync_api import Browser, Playwright, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from app import browser_install
from app.state.settings_store import is_truthy

logger = logging.getLogger(__name__)


def _stamp_step_items(png: bytes, page: Any) -> bytes:
    """Keep item identity with its screenshot, including saved item previews."""
    try:
        items = page.evaluate("""() => {
          // A draw key is a fresh nonce per draw: stamping it would give the
          // same pixels a new digest every time. Fall through to what each
          // cell shows instead, which follows the content.
          const chosen = new URL(location.href).searchParams.get("item");
          if (chosen && !chosen.startsWith("draw:")) return {"*": [chosen]};
          const out = {};
          for (const el of document.querySelectorAll("[data-cell-id][data-data]")) {
            const data = JSON.parse(el.dataset.data || "{}");
            if (!data) continue;
            const keys = [data.filename, data.code, data.key, data.source_key]
              .filter(v => typeof v === "string" && v.length);
            if (Number.isInteger(data.index)) keys.push("#" + (data.index - 1));
            if (keys.length) out[el.dataset.cellId] = keys;
          }
          return out;
        }""")
    except PlaywrightError:
        return png
    if (
        not isinstance(items, dict)
        or not items
        or not all(
            isinstance(key, str)
            and isinstance(values, list)
            and all(isinstance(value, str) for value in values)
            for key, values in items.items()
        )
    ):
        return png
    return _with_png_text(png, "tesserae_items", json.dumps(items))


_PNG_SIGNATURE: Final[bytes] = b"\x89PNG\r\n\x1a\n"


def _with_png_text(png: bytes, keyword: str, text: str) -> bytes:
    """Splice a tEXt chunk in before the first IDAT without decoding the image.

    Every composer render passes through here, so re-encoding through PIL
    would cost a full decode and deflate per render on every display. The
    chunk goes ahead of the image data because PIL (and most readers) only
    fill ``info`` from chunks before IDAT until the pixels are loaded. The
    text is ASCII (``json.dumps`` escapes the rest), which tEXt requires."""
    if not png.startswith(_PNG_SIGNATURE):
        return png
    pos = len(_PNG_SIGNATURE)
    while pos + 8 <= len(png):
        (length,) = struct.unpack(">I", png[pos : pos + 4])
        if png[pos + 4 : pos + 8] == b"IDAT":
            break
        pos += 12 + length
    else:
        return png
    data = keyword.encode("latin-1") + b"\x00" + text.encode("ascii")
    chunk = (
        struct.pack(">I", len(data))
        + b"tEXt"
        + data
        + struct.pack(">I", zlib.crc32(b"tEXt" + data) & 0xFFFFFFFF)
    )
    return png[:pos] + chunk + png[pos:]


_R = TypeVar("_R")

DEFAULT_PANEL_W: Final[int] = 1600
DEFAULT_PANEL_H: Final[int] = 1200

# Floor for the ``__tesseraeComposed`` wait, independent of the request's
# navigation timeout. Sized to outlast the slowest legitimate widget wait:
# the webpage widget holds compose for up to settle (12s max) + load grace
# (10s, IFRAME_LOAD_GRACE_MS in plugins/webpage/client.js) = 22s. With only
# the old 15s wait the screenshot fired mid-settle and captured the iframe
# blank. Widgets that hang forever still get cut off here; the screenshot
# then proceeds on whatever painted.
_COMPOSE_SIGNAL_TIMEOUT_MS: Final[int] = 25_000

WaitUntil = Literal["load", "domcontentloaded", "networkidle", "commit"]

_CHROMIUM_SIDECAR: Final[Path] = (
    Path(__file__).resolve().parent.parent / "data" / "core" / ".chromium"
)


CHROMIUM_ARGS: tuple[str, ...] = ("--disable-dev-shm-usage",)


# -- crisp text (#682) -------------------------------------------------------
#
# Chromium on Linux takes text anti-aliasing from fontconfig, not from the
# page (``-webkit-font-smoothing`` only does anything on macOS). On a panel
# with no greys, the grey edge pixels round each glyph are quantised to ink
# or paper, which frays straight strokes. With the server-wide "Crisp text"
# switch on, Chromium is started with a fontconfig of its own: the system's
# configuration, then glyphs drawn without anti-aliasing.

#: The settings store, bound at app start, so the pool's worker thread (which
#: has no Flask app context) can read the switch before each render.
_BOUND_SETTINGS: Any = None

_CRISP_FONTCONFIG: Final[str] = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <include ignore_missing="yes">{base}</include>
  <match target="font">
    <edit name="antialias" mode="assign"><bool>false</bool></edit>
    <edit name="rgba" mode="assign"><const>none</const></edit>
    <edit name="hinting" mode="assign"><bool>true</bool></edit>
    <edit name="hintstyle" mode="assign"><const>hintfull</const></edit>
  </match>
</fontconfig>
"""


def bind_settings(store: Any) -> None:
    """Remember the settings store for :func:`crisp_text`."""
    global _BOUND_SETTINGS
    _BOUND_SETTINGS = store


def crisp_text() -> bool:
    """Whether the server-wide "Crisp text (no anti-aliasing)" switch is on."""
    store = _BOUND_SETTINGS
    if store is None:
        return False
    try:
        value = store.get_section("app").get("crisp_text", False)
    except Exception:
        return False
    return is_truthy(value)


def _crisp_fontconfig_file() -> Path:
    """The fontconfig file Chromium is pointed at when text is crisp. It
    includes the configuration Chromium would otherwise read, so the fonts and
    the rest of the system's rules are unchanged."""
    base = os.environ.get("FONTCONFIG_FILE", "").strip() or "/etc/fonts/fonts.conf"
    text = _CRISP_FONTCONFIG.format(base=xml_escape(base))
    path = Path(tempfile.gettempdir()) / "tesserae-crisp-fonts.conf"
    try:
        if path.read_text(encoding="utf-8") == text:
            return path
    except OSError:
        pass
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path


def _chromium_launch_kwargs(crisp: bool | None = None) -> dict[str, Any]:
    """Resolve the Chromium binary in order: ``TESSERAE_CHROMIUM_PATH`` env
    var → ``data/core/.chromium`` sidecar (written by install.sh when
    Playwright has no prebuilt for the host's OS+arch) → empty (Playwright
    uses its bundled binary).

    ``--disable-dev-shm-usage`` moves Chromium's shared-memory files from
    ``/dev/shm`` to ``/tmp``. Docker gives a container a 64 MB ``/dev/shm``
    unless ``shm_size`` is set, and Chromium under that limit crashes or
    hangs mid-render on larger dashboards, which surfaces as a server that
    stops repainting with nothing in the log. Harmless outside Docker.

    With crisp text (``crisp``, else the switch as stored), Chromium gets the
    process environment plus ``FONTCONFIG_FILE`` naming the crisp fontconfig.
    Only Chromium on Linux reads it."""
    path = os.environ.get("TESSERAE_CHROMIUM_PATH", "").strip()
    if not path:
        try:
            path = _CHROMIUM_SIDECAR.read_text(encoding="utf-8").strip()
        except OSError:
            path = ""
    kwargs: dict[str, Any] = {"args": list(CHROMIUM_ARGS)}
    if path:
        kwargs["executable_path"] = path
    if crisp_text() if crisp is None else crisp:
        try:
            fontconfig = _crisp_fontconfig_file()
        except OSError:
            logger.warning("crisp text: could not write the fontconfig file", exc_info=True)
        else:
            kwargs["env"] = {**os.environ, "FONTCONFIG_FILE": str(fontconfig)}
    return kwargs


def _launch_chromium(playwright: Playwright, crisp: bool | None = None) -> Browser:
    """Start Chromium. When Playwright's own browser build is not on disk
    (the Playwright package moved and nothing fetched the build it now asks
    for, #773), start one download in the background and fail with words a
    person can act on, in place of a path into a cache folder. A browser
    named by ``TESSERAE_CHROMIUM_PATH`` or the sidecar is the host's to
    look after, so nothing is downloaded for it."""
    kwargs = _chromium_launch_kwargs(crisp)
    try:
        return playwright.chromium.launch(**kwargs)
    except PlaywrightError as err:
        if "executable_path" in kwargs or not browser_install.is_missing_browser(err):
            raise
        state = browser_install.start_background_install()
        raise PlaywrightError(
            "the renderer's browser (Chromium) is not installed for this version "
            f"of Playwright, which happens after an update. {state}."
        ) from err


def _strip_script_root(path: str) -> str:
    """Drop the app's SCRIPT_NAME prefix from a request-derived path.

    Under Home Assistant Ingress every in-app URL carries HA's
    ``/api/hassio_ingress/<token>`` prefix, because that's what the browser
    asked for. A loopback fetch bypasses HA's proxy, so Tesserae receives that
    prefix as part of the path: it matches no route, and the auth gate's
    ``/compose/`` loopback bypass never applies, so the renderer screenshots
    the setup / login page instead of the dashboard. Outside a request context
    (the scheduler's own pushes build URLs from ``base_url``) and outside
    Ingress, ``script_root`` is empty and this is a no-op.
    """
    from flask import has_request_context, request

    if not has_request_context():
        return path
    root = request.script_root or ""
    if root and path.startswith(root):
        return path[len(root) :] or "/"
    return path


def to_loopback_url(url: str) -> str:
    """Rewrite the host portion of ``url`` to the loopback literal while
    preserving the port + path + query.

    The renderer always runs in-process with Flask, so internal compose URLs
    should always resolve via loopback regardless of what the user set
    ``base_url`` to. Two reasons:

    1. **Auth gate (M3).** The single-password gate will have a loopback
       bypass for ``/compose/<id>`` so the renderer can fetch dashboards
       without juggling a session cookie. Going via the LAN-IP base_url
       would skip the bypass and screenshot the login page.
    2. **Routing.** A LAN-IP round-trip leaves the loopback interface on
       some OS/network configs, adding latency for no gain.

    ``base_url`` is still used as-is for OUTBOUND URLs (image entity in HA,
    public render links). This helper is for the in-process renderer only.
    """
    parts = urlsplit(url)
    path = _strip_script_root(parts.path)
    # Prefer the actual bind port the server is listening on internally,
    # since under HA the URL's port is the *host* mapping (e.g. 8766 for
    # edge) and nothing is listening on it inside the container, the
    # add-on always binds 8765 internally. ``TESSERAE_BIND_PORT`` is set
    # by the add-on config; fall back to the URL's port otherwise so a
    # bare-metal install with ``tesserae --port 5050`` keeps working.
    import os as _os

    bind_port_raw = _os.environ.get("TESSERAE_BIND_PORT", "").strip()
    bind_port = int(bind_port_raw) if bind_port_raw.isdigit() else None
    # Match the loopback literal to the bind family: an IPv6-only bind
    # (``--host ::``) has nothing listening on 127.0.0.1, so the fetch
    # must go to [::1] instead. ``TESSERAE_BIND_HOST`` is set by the CLI
    # from ``--host``; absent (tests, embedded use) we keep the IPv4
    # literal, matching the 0.0.0.0 default bind.
    bind_host = _os.environ.get("TESSERAE_BIND_HOST", "").strip()
    loopback = "[::1]" if ":" in bind_host else "127.0.0.1"
    netloc = loopback
    if bind_port:
        netloc = f"{loopback}:{bind_port}"
    elif parts.port:
        netloc = f"{loopback}:{parts.port}"
    # Always plain http: the in-process server never terminates TLS (that is
    # the reverse proxy's job), so carrying an https scheme from base_url /
    # the incoming request would stall the TLS handshake against waitress
    # until page.goto's timeout.
    return urlunsplit(("http", netloc, path, parts.query, parts.fragment))


@dataclass(frozen=True)
class RenderRequest:
    url: str
    viewport_w: int = DEFAULT_PANEL_W
    viewport_h: int = DEFAULT_PANEL_H
    timeout_ms: int = 15_000
    wait_until: WaitUntil = "networkidle"
    # Total attempts (1 = no retry). Each attempt gets a fresh context, so
    # a transient slow goto / Chromium hiccup doesn't sink the whole push.
    # The intermittent failure mode this exists for is HA-driven pushes
    # where a Playwright ``Page.goto: Timeout 15000ms exceeded`` surfaces
    # under no obvious cause, most commonly a brief loopback contention
    # or a background-thread GC pause that ate the navigation window.
    max_attempts: int = 3
    # Extra full renders allowed when a composer page finished with images that
    # failed to load (separate from ``max_attempts``, which only counts
    # timeouts). A CDN that errors a request for no lasting reason (Google's
    # lh3 does, from a headless client) usually serves the same URL a moment
    # later on a fresh connection, so one more pass after a short backoff turns
    # most blank frames into good ones. 0 disables. Composer renders only: an
    # arbitrary webpage almost always has a dead tracker pixel somewhere.
    image_retries: int = 1
    image_retry_backoff_s: float = 1.5
    # IANA zone name (e.g. ``"Europe/London"``) forwarded to Chromium so
    # widgets' client-side ``new Date()`` matches the app's configured
    # timezone, NOT the Docker container's ``TZ`` env var (which defaults
    # to UTC). ``None`` leaves Chromium on its default behaviour, which
    # is what unit tests + the local dev server want.
    timezone_id: str | None = None
    # True when this URL points at our own ``/compose/<id>`` page, False
    # for arbitrary external URLs from the Send → Webpage tab. The two
    # cases need different wait strategies:
    #
    # * Composer renders own the page, so we can rely on
    #   ``window.__tesseraeComposed = true`` as the "screenshot now"
    #   signal, AND we deliberately use ``wait_until="load"`` for the
    #   initial nav because composer pages keep network busy long after
    #   they're visually ready (widget client.js + font + Phosphor CSS
    #   fetches).
    # * External URLs (``is_composer=False``) have no composer signal,
    #   so we'd just stall 15s waiting for a flag that never fires; AND
    #   they're often SPAs that don't paint anything meaningful until
    #   their JS hydrates the page (Reddit's the obvious example), so
    #   ``wait_until="load"`` screenshots an empty React shell. For
    #   external URLs we honour the request's declared ``wait_until``
    #   (defaulting to ``networkidle`` so JS-driven hydration completes
    #   before screenshot), and skip the composer-signal wait.
    is_composer: bool = True
    # When False, refuse any Chromium request (navigation or subresource) to a
    # loopback / private / link-local / reserved host, including redirect hops
    # the browser follows internally. Set by untrusted callers (the Companion
    # /webpages route) so a paired token can't screenshot the operator's LAN or
    # cloud metadata. Operator flows (Web-UI Server preview, HA push) leave it
    # True to keep same-host / LAN capture working.
    allow_local: bool = True
    # Per-origin request headers (#234), keyed by ``scheme://host[:port]`` as
    # :func:`origin_of` produces. Injected by the request interceptor rather
    # than set on the context, because a context header goes to EVERY origin
    # the page touches: on a composer render that is every widget's upstream,
    # and an ``Authorization`` meant for one internal dashboard would be handed
    # to all of them. Keying by origin makes "never forward credentials
    # cross-origin" a property of the mechanism rather than a rule someone has
    # to remember, and it covers redirect hops for free since each hop is a
    # fresh request with its own URL. ``None`` installs no interception, so a
    # render with no headers configured stays byte-identical to before.
    headers_by_origin: Mapping[str, Mapping[str, str]] | None = None
    # Context-level user-agent override, for the single-target paths (Send →
    # Webpage, the Companion route). Context level rather than per-request so
    # ``navigator.userAgent`` agrees with what goes on the wire, which matters
    # for sites that gate on the client-side value. Multi-origin callers (the
    # webpage widget) leave this None and put ``User-Agent`` in
    # ``headers_by_origin`` instead, accepting that page JavaScript still reads
    # the default. When None, external renders keep the #178
    # ``external_user_agent`` default.
    user_agent: str | None = None
    # JavaScript run in every new document of the context before the page's
    # own scripts (Playwright ``add_init_script``). The Home Assistant
    # dashboard widget uses it to seed ``localStorage`` with a session so the
    # frontend opens straight onto a dashboard instead of the login screen.
    # It can carry a credential, so nothing here ever logs it.
    init_script: str | None = None
    # External renders only: a JS function polled after the networkidle wait
    # until it returns truthy, so a single-page app can be captured once it
    # reports itself loaded rather than after a guessed delay. Best effort: a
    # timeout logs and the capture goes ahead with what has painted.
    ready_js: str | None = None
    ready_timeout_ms: int = 10_000
    # Fixed pause after the ready wait, for apps that keep painting after
    # they say they are done (external renders only).
    settle_ms: int = 0
    # Accept a self-signed or mismatched certificate on the context. Off by
    # default; the HA dashboard widget sets it from ha_core's ``verify_tls``
    # so a home server on its own CA renders the way its REST calls already
    # work.
    ignore_https_errors: bool = False


def origin_of(url: str) -> str:
    """``scheme://host[:port]`` for ``url``, lowercased, or ``""`` if it has no
    host. The key :attr:`RenderRequest.headers_by_origin` is looked up by, so
    both sides of the comparison have to be built here rather than formatted by
    hand at each call site. Default ports are left as written: Chromium reports
    request URLs without them, and a caller that wrote one explicitly would not
    match, which is why callers derive the key from the same helper."""
    parts = urlsplit(url)
    if not parts.hostname:
        return ""
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme.lower()}://{parts.hostname.lower()}{port}"


@dataclass(frozen=True)
class FetchRequest:
    """An out-of-band fetch through Chromium's network stack, used by
    widgets whose upstream blocks vanilla ``urllib`` (Reddit, CDNs
    behind JA3 / TLS-fingerprint gates). A fresh context per fetch keeps
    cookies from leaking between widgets / sites; the browser is the
    pool's warm Chromium so cost is one ``new_context`` per call, not
    a full launch."""

    url: str
    timeout_ms: int = 15_000
    user_agent: str | None = None
    accept: str | None = None
    # When False, the URL and every redirect hop must be a public host: the
    # fetch follows redirects itself and checks each one, because Chromium
    # would otherwise follow a public URL's 302 to a loopback / LAN / metadata
    # address unseen. Set by a widget fetching a URL the user chose (RSS);
    # a widget whose host is fixed (Reddit) leaves it True.
    allow_local: bool = True


@dataclass(frozen=True)
class InspectRequest:
    """Navigate a composed page (same hydration waits as a screenshot) and return
    the JSON-serialisable result of evaluating ``script`` in it, instead of a
    screenshot. Powers the MCP structured render report and text measurement, so
    an agent can read what actually rendered (values, overflow, computed colours)
    rather than eyeballing a PNG.

    With ``diagnostics=True`` the attempt also records what went wrong INSIDE
    the page: console error/warning output (all frames, including code-element
    sandboxes), uncaught page errors, failed / 4xx-5xx network requests, and
    the settle record from :func:`_navigate_and_settle`. The return shape then
    becomes ``{"result": <script result>, "diagnostics": {...}}`` so the silent
    failure modes (a throwing element script, a 404 font) surface as data."""

    render: RenderRequest
    script: str
    diagnostics: bool = False


# Cap per diagnostics stream so a console-spamming page can't balloon the
# report (or the JSON response carrying it).
_DIAG_MAX_EVENTS: Final = 100


@dataclass(frozen=True)
class CaptureRequest:
    """A screenshot AND a script evaluation from the same page session.

    Powers touch-region extraction (issue #49): the region map must be
    measured against the exact DOM the screenshot captured, so running a
    second ``InspectRequest`` navigation isn't equivalent (live widget
    data could differ between the two loads). The script runs after the
    screenshot; a script failure degrades to ``result=None`` rather than
    failing the render, pixels always win."""

    render: RenderRequest
    script: str


@dataclass(frozen=True)
class ImageFailure:
    """One image the page asked for and never got, with what the network said.

    ``url`` has no query string (see ``_IMAGE_WAIT_JS``). ``status`` is the HTTP
    status when a response arrived (a 429 / 403 from the CDN), ``error`` the
    Chromium failure text when none did (``net::ERR_HTTP2_PROTOCOL_ERROR``,
    ``net::ERR_BLOCKED_BY_ORB``, ...). Both None means the request itself left
    no trace on the page (a cached failure, or the src was never fetched)."""

    url: str
    host: str = ""
    status: int | None = None
    status_text: str = ""
    error: str | None = None

    def describe(self) -> str:
        bits = [f"host {self.host}" if self.host else "host ?"]
        if self.status is not None:
            bits.append(f"HTTP {self.status} {self.status_text}".strip())
        if self.error:
            bits.append(self.error)
        if self.status is None and not self.error:
            bits.append("no network error seen")
        return f"{self.url} ({', '.join(bits)})"


class RenderedPng(bytes):
    """A screenshot's bytes, plus the images that failed to load in it.

    Behaves as plain ``bytes`` everywhere; the publish path reads
    ``failed_images`` to decide whether an automated send should go out."""

    failed_images: tuple[ImageFailure, ...] = ()

    def __new__(cls, data: bytes, failed_images: tuple[ImageFailure, ...] = ()) -> RenderedPng:
        obj = super().__new__(cls, data)
        obj.failed_images = failed_images
        return obj


def failed_images_of(png: object) -> tuple[ImageFailure, ...]:
    """The failed images a render carries (empty for plain bytes)."""
    found = getattr(png, "failed_images", ())
    return tuple(found) if isinstance(found, tuple) else ()


def _query_free(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def _watch_image_requests(page: Any) -> dict[str, dict[str, Any]]:
    """Record, per query-free URL, how each image request ended, so a failed
    ``<img>`` can be reported with the response status or Chromium failure
    text instead of just its address. Never raises into the page."""
    seen: dict[str, dict[str, Any]] = {}

    def _on_response(resp: Any) -> None:
        try:
            if resp.request.resource_type != "image":
                return
            entry = seen.setdefault(_query_free(resp.url), {})
            # A later 200 for the same URL must not hide an earlier error.
            if entry.get("status") is None or resp.status >= 400:
                entry["status"] = resp.status
                entry["status_text"] = str(getattr(resp, "status_text", "") or "")
        except Exception:
            logger.debug("image response watch failed", exc_info=True)

    def _on_requestfailed(req: Any) -> None:
        try:
            if req.resource_type != "image":
                return
            seen.setdefault(_query_free(req.url), {})["error"] = str(req.failure or "failed")[:200]
        except Exception:
            logger.debug("image requestfailed watch failed", exc_info=True)

    page.on("response", _on_response)
    page.on("requestfailed", _on_requestfailed)
    return seen


def _image_failures(
    images: Any, net: Mapping[str, Mapping[str, Any]] | None
) -> tuple[ImageFailure, ...]:
    """The failed images in an image-wait status object, joined with the
    network record ``_watch_image_requests`` kept."""
    if not isinstance(images, dict):
        return ()
    failed = images.get("failed")
    urls = images.get("failed_urls")
    if not isinstance(failed, int) or failed <= 0:
        return ()
    if not isinstance(urls, list) or not urls:
        urls = ["?"]
    slow = images.get("slow_urls")
    slow = set(slow) if isinstance(slow, list) else set()
    out: list[ImageFailure] = []
    for raw in urls:
        url = str(raw)
        info = (net or {}).get(url, {})
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            host = ""
        status = info.get("status")
        out.append(
            ImageFailure(
                url=url,
                host=host,
                status=status if isinstance(status, int) else None,
                status_text=str(info.get("status_text") or ""),
                error=info.get("error") or ("still loading after 5 s" if url in slow else None),
            )
        )
    return tuple(out)


_IMAGE_WAIT_JS: Final[str] = """async () => {
    // Walk every <img> across the page AND every shadow root (each
    // widget lives in its own shadow tree), then resolve once they've
    // all either loaded or errored. Without this, widgets that fetch
    // remote images via a normal <img src> tag (HA camera snapshots,
    // Spotify album art, Unsplash pictures) often hadn't finished
    // their download by the time the composer signals "mounted",
    // and the screenshot captured an empty / broken-image frame.
    // Capped at 5 s so a single hung CDN doesn't block the whole
    // render, we ship the best frame we have.
    // Returns a status object for the diagnostics path; the screenshot
    // path ignores it.
    function* allImages(root) {
        for (const img of root.querySelectorAll('img')) yield img;
        for (const el of root.querySelectorAll('*')) {
            if (el.shadowRoot) yield* allImages(el.shadowRoot);
        }
    }
    // An image that ERRORS also settles, so waiting alone cannot tell a
    // loaded frame from one full of broken-image glyphs. Failures are
    // collected by URL so a render that looks fine to the server but wrong
    // on the panel says so in the log (issue #255).
    //
    // Query strings are stripped before reporting: an HA entity_picture
    // carries its auth token there, and a diagnostic is not a place to
    // write someone's credential.
    const seen = [];
    let total = 0;
    const pending = [];
    function record(img) {
        try {
            const u = new URL(img.currentSrc || img.src, document.baseURI);
            seen.push(u.origin + u.pathname);
        } catch { seen.push('(unparsable src)'); }
    }
    // A loaded picture is not yet a painted one: Chromium decodes a big
    // picture (a widget's own data-URL JPEG, a camera frame) off the main
    // thread and paints it when that is done, and a screenshot taken before
    // then has the picture's box empty. ``img.decode()`` resolves once the
    // bitmap is ready, so each loaded picture is decoded too before the
    // frame is captured; a picture that fails to decode is left as it is.
    const decoded = [];
    let undecodable = 0;
    // Pictures not yet loaded and decoded. Any still here when the wait
    // gives up count as failed: the frame would show their boxes empty.
    const waiting = new Set();
    const decode = (img) => {
        if (typeof img.decode !== 'function') return;
        waiting.add(img);
        decoded.push(
            img.decode()
                .catch(() => { undecodable += 1; })
                .finally(() => waiting.delete(img))
        );
    };
    for (const img of allImages(document)) {
        total += 1;
        if (img.complete && img.naturalWidth > 0) { decode(img); continue; }
        if (img.complete && !img.naturalWidth) { record(img); continue; }
        waiting.add(img);
        pending.push(new Promise((resolve) => {
            const done = () => { waiting.delete(img); decode(img); resolve(); };
            const failed = () => { waiting.delete(img); record(img); resolve(); };
            img.addEventListener('load', done, { once: true });
            img.addEventListener('error', failed, { once: true });
        }));
    }
    // ... and then a frame is let through, so what was just decoded is painted
    const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    const settle = Promise.all(pending).then(() => Promise.all(decoded)).then(frame);
    const outcome = await Promise.race([
        settle.then(() => 'done'),
        new Promise((r) => setTimeout(() => r('timeout'), 5000)),
    ]);
    const slow = [];
    if (outcome === 'timeout') {
        for (const img of waiting) { record(img); slow.push(seen[seen.length - 1]); }
    }
    return {
        total,
        awaited: pending.length,
        decoded: decoded.length,
        undecodable,
        timed_out: outcome === 'timeout',
        failed: seen.length,
        failed_urls: seen.slice(0, 8),
        slow_urls: slow.slice(0, 8),
    };
}"""


_FONT_WAIT_JS: Final[str] = """async () => {
    if (!document.fonts || !document.fonts.load) return { families: [] };
    const families = new Set();
    // Take both the cell's inline font-family (the page/per-cell font
    // picker) AND the cell's cascaded --font-family (the active Spectra
    // style, which paints inside the shadow root). Reading the property
    // direct via getPropertyValue is unreliable for inherited custom
    // properties in some shadow-host edge cases (same gotcha that drove
    // the spectra-chart.js probe), so we probe via a real CSS property:
    // a hidden child with font-family: var(--font-family) inherits the
    // cell's cascade and getComputedStyle resolves the actual family.
    document.querySelectorAll('.cell').forEach((cell) => {
        const inline = getComputedStyle(cell).fontFamily;
        if (inline) {
            const first = inline.split(',')[0].trim()
                .replace(/^['\"]|['\"]$/g, '');
            if (first) families.add(first);
        }
        const probe = document.createElement('span');
        probe.style.cssText = 'position:absolute;visibility:hidden;width:0;height:0;font-family:var(--font-family)';
        cell.appendChild(probe);
        const cascaded = getComputedStyle(probe).fontFamily;
        probe.remove();
        if (cascaded) {
            const first = cascaded.split(',')[0].trim()
                .replace(/^['\"]|['\"]$/g, '');
            if (first) families.add(first);
        }
    });
    const loads = [];
    for (const family of families) {
        for (const weight of [400, 500, 600, 700]) {
            loads.push(
                document.fonts.load(
                    weight + ' 100px \"' + family + '\"'
                ).catch(() => {})
            );
        }
    }
    // Capped at 5 s like the image wait: document.fonts.load() never
    // settles on a font request that hangs without an answer, and
    // page.evaluate has no timeout of its own, so an uncapped wait holds
    // the pool's only worker for good (every later render then times out).
    await Promise.race([
        Promise.all(loads).then(() => document.fonts.ready),
        new Promise((r) => setTimeout(r, 5000)),
    ]);
    // Status for the diagnostics path (screenshot path ignores it):
    // which families the wait force-loaded, and the FontFaceSet's
    // state once ready resolved (failed faces count as "done", so a
    // 404 font face still shows up as status "error" in the per-face
    // report, not here).
    return { families: [...families] };
}"""


# Sleep between a render that finished with failed images and its retry.
# Module-level so tests can replace it.
_image_retry_sleep = time.sleep


def _run_attempts(
    request: RenderRequest,
    run: Callable[[int], _R],
    png_of: Callable[[_R], object],
    what: str,
) -> _R:
    """Run ``run(attempt)`` with the renderer's two kinds of retry.

    * Playwright ``TimeoutError`` (the typical mode: ``Page.goto: Timeout
      15000ms exceeded``): another attempt, up to ``max_attempts`` in total.
      Each attempt opens a fresh ``new_context`` + ``new_page``, so a
      half-loaded page from the previous timeout doesn't carry into the retry.
      Other Playwright errors (invalid URL, browser-side crash, etc.) surface
      immediately, retrying them just wastes the deadline.
    * A finished composer render with images that failed to load: up to
      ``image_retries`` more renders after ``image_retry_backoff_s``. If they
      still fail, the last render is returned (carrying ``failed_images``) and
      the caller decides whether to publish it."""
    last_err: PlaywrightTimeoutError | None = None
    timeouts = 0
    image_retries_left = max(0, request.image_retries) if request.is_composer else 0
    attempt = 0
    while True:
        attempt += 1
        try:
            result = run(attempt)
        except PlaywrightTimeoutError as err:
            last_err = err
            timeouts += 1
            if timeouts >= request.max_attempts:
                logger.error(
                    "%s failed after %d attempts: %s (url=%s)",
                    what,
                    attempt,
                    err,
                    request.url,
                )
                raise
            logger.warning(
                "%s attempt %d/%d hit a timeout (will retry): %s (url=%s)",
                what,
                timeouts,
                request.max_attempts,
                err,
                request.url,
            )
            continue
        failures = failed_images_of(png_of(result))
        if failures and image_retries_left > 0:
            image_retries_left -= 1
            logger.warning(
                "%s: %d image(s) failed to load; rendering again in %.1f s (url=%s)",
                what,
                len(failures),
                request.image_retry_backoff_s,
                request.url,
            )
            _image_retry_sleep(request.image_retry_backoff_s)
            continue
        if failures:
            logger.warning(
                "%s: images still failing after %d render(s) (url=%s)",
                what,
                attempt,
                request.url,
            )
        return result
    # Unreachable: the loop returns on success or raises on the last timeout.
    assert last_err is not None  # pragma: no cover
    raise last_err  # pragma: no cover


def _screenshot_one(browser: Browser, request: RenderRequest) -> bytes:
    """Retry shell around ``_screenshot_attempt`` (see ``_run_attempts``)."""
    return _run_attempts(
        request,
        lambda attempt: _screenshot_attempt(browser, request, attempt),
        lambda png: png,
        "render",
    )


def _install_request_policy(page: Any, request: RenderRequest) -> None:
    """Install the per-request interceptor: block non-public hosts when the
    request is strict, and attach per-origin headers when any are configured.

    Blocking. Chromium follows redirects and loads subresources internally,
    outside net_guard's urllib path, so this interceptor is the only place a
    webpage render can enforce a public-only policy on every hop. Matches
    net_guard's guarantee level (each distinct host is resolved and checked;
    no IP pinning against DNS rebinding, same as the fetch path). The result is
    cached for this page attempt so a site with many same-host assets does not
    spend its navigation deadline repeating the same DNS lookup. A retry gets
    a fresh page and cache. Resolution failures and handler errors are cached
    as blocked rather than failing open.

    Headers (#234). Attached only to requests whose origin matches, so a
    credential for one internal dashboard is never handed to a third-party
    font CDN, to another widget's upstream on the same composer page, or to
    wherever a redirect points next. Ordering is load-bearing: the block
    decision runs first and an aborted request is never given headers, so a
    misconfigured header for a private host can't turn into a credential sent
    to something the SSRF guard was about to refuse.

    Installs nothing when the request is permissive and configures no headers,
    which keeps the common render path free of interception entirely.
    """
    strict = not request.allow_local
    headers_by_origin = {
        origin: dict(headers)
        for origin, headers in (request.headers_by_origin or {}).items()
        if headers
    }
    if not strict and not headers_by_origin:
        return

    from app.net_guard import host_is_blocked

    host_blocked: dict[str, bool] = {}

    def _route(route: Any) -> None:
        url = ""
        blocked = False
        if strict:
            host: str | None = None
            try:
                url = route.request.url
                host = urlsplit(url).hostname or ""
                if host not in host_blocked:
                    host_blocked[host] = host_is_blocked(host, allow_local=False)
                blocked = host_blocked[host]
            except Exception:
                blocked = True
                if host is not None:
                    host_blocked[host] = True
        # Page/context may be torn down mid-flight; nothing to do then.
        with contextlib.suppress(PlaywrightError):
            if blocked:
                route.abort()
                return
            extra: Mapping[str, str] | None = None
            if headers_by_origin:
                try:
                    extra = headers_by_origin.get(origin_of(url or route.request.url))
                except Exception:
                    extra = None
            if extra:
                # ``continue_`` REPLACES the header set, so merge onto what
                # Chromium already built rather than handing it ours alone.
                route.continue_(headers={**route.request.headers, **extra})
            else:
                route.continue_()

    page.route("**/*", _route)


def _log_failed_images(
    settle: Any, net: Mapping[str, Mapping[str, Any]] | None = None
) -> tuple[ImageFailure, ...]:
    """Say so when a render finished with images that never loaded, and return
    them (with the response status / failure text from ``net``).

    The wait resolves on ``error`` as well as ``load``, which is correct (a
    dead CDN must not hold a render) but meant a page full of broken-image
    glyphs completed silently: the frame reached the panel, the server logged
    a success, and the only evidence was on the glass (issue #255). URLs
    arrive already stripped of their query string, so an HA entity_picture
    token never lands in a log.
    """
    if not isinstance(settle, dict):
        return ()
    bad = settle.get("undecodable")
    if isinstance(bad, int) and bad > 0:
        logger.warning(
            "render: %d image(s) loaded but would not decode (too big for the "
            "browser, or not the picture their type says); the frame may show "
            "them empty.",
            bad,
        )
    if settle.get("timed_out"):
        logger.warning(
            "render: the image wait gave up after 5 s with pictures still "
            "loading or decoding; the frame was captured as it was."
        )
    failed = settle.get("failed")
    if not isinstance(failed, int) or failed <= 0:
        return ()
    failures = _image_failures(settle, net)
    listed = ", ".join(f.describe() for f in failures) or "?"
    logger.warning(
        "render: %d of %s image(s) failed to load: %s",
        failed,
        settle.get("total", "?"),
        listed,
    )
    return failures


def _context_extras(request: RenderRequest) -> dict[str, Any]:
    """Context kwargs a request adds on top of the viewport / scheme set."""
    extras: dict[str, Any] = {}
    if request.ignore_https_errors:
        extras["ignore_https_errors"] = True
    return extras


def _prime_context(context: Any, request: RenderRequest) -> None:
    """Install the request's init script, if any, before the first page."""
    if request.init_script:
        context.add_init_script(request.init_script)


def _external_ready_wait(page: Any, request: RenderRequest) -> str:
    """After the networkidle wait on an external render, poll ``ready_js``
    (best effort) and then hold for ``settle_ms``. Returns the outcome
    (``fired`` / ``timeout`` / ``skipped``) for the settle record."""
    outcome = "skipped"
    if request.ready_js:
        try:
            page.wait_for_function(request.ready_js, timeout=request.ready_timeout_ms)
            outcome = "fired"
        except PlaywrightError as err:
            logger.warning("external ready wait timed out: %s", str(err).splitlines()[0][:200])
            outcome = "timeout"
    if request.settle_ms > 0:
        page.wait_for_timeout(request.settle_ms)
    return outcome


def _new_composer_page(browser: Browser, request: RenderRequest) -> tuple[Any, Any]:
    """Open a fresh context + page sized to the request and return
    ``(context, page)``. Caller owns closing the context."""
    context_kwargs: dict[str, Any] = {
        "viewport": {"width": request.viewport_w, "height": request.viewport_h},
        "device_scale_factor": 1,
        "color_scheme": "light",
    }
    if request.timezone_id:
        context_kwargs["timezone_id"] = request.timezone_id
    if request.user_agent:
        context_kwargs["user_agent"] = request.user_agent
    context_kwargs.update(_context_extras(request))
    context = browser.new_context(**context_kwargs)
    _prime_context(context, request)
    page = context.new_page()
    _install_request_policy(page, request)
    page.set_default_timeout(request.timeout_ms)
    page.set_default_navigation_timeout(request.timeout_ms)
    return context, page


def _navigate_and_settle(
    page: Any,
    request: RenderRequest,
    attempt: int,
    net: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Navigate to the request URL and wait until the composed page is ready to
    read (compose-done signal, images, fonts). Shared by the screenshot and the
    inspect paths so both see the same fully-hydrated DOM.

    Returns a settle record naming what actually gated the capture: per-phase
    elapsed ms plus each wait's outcome (``fired`` / ``timeout`` / ``skipped``
    and the image/font wait's own status object). The screenshot path ignores
    it; the diagnostics path surfaces it so a race shows up as data instead of
    needing to be inferred from pixel diffs."""
    settle: dict[str, Any] = {"attempt": attempt}
    t0 = time.monotonic()
    if not request.is_composer:
        page.goto(request.url, wait_until="load")
        try:
            page.wait_for_load_state("networkidle", timeout=8_000)
        except PlaywrightError:
            logger.debug("external url networkidle wait gave up", exc_info=True)
        settle["ready"] = _external_ready_wait(page, request)
    elif request.wait_until == "networkidle":
        page.goto(request.url, wait_until="load")
    else:
        page.goto(request.url, wait_until=request.wait_until)
    t_goto = time.monotonic()
    settle["goto_ms"] = int((t_goto - t0) * 1000)
    if request.is_composer:
        try:
            page.wait_for_function(
                "window.__tesseraeComposed === true",
                timeout=max(request.timeout_ms, _COMPOSE_SIGNAL_TIMEOUT_MS),
            )
            settle["compose_signal"] = "fired"
        except PlaywrightError as err:
            logger.warning("composer mount wait timed out: %s", err)
            settle["compose_signal"] = "timeout"
    else:
        settle["compose_signal"] = "skipped"
    t1 = time.monotonic()
    settle["compose_ms"] = int((t1 - t_goto) * 1000)
    try:
        settle["images"] = page.evaluate(_IMAGE_WAIT_JS)
        failures = _log_failed_images(settle["images"], net)
        if failures and isinstance(settle["images"], dict):
            settle["images"]["failed_detail"] = [asdict(f) for f in failures]
    except PlaywrightError as err:
        logger.warning("image wait skipped: %s", err)
        settle["images"] = {"error": str(err).splitlines()[0][:200]}
    t_img = time.monotonic()
    settle["images_ms"] = int((t_img - t1) * 1000)
    try:
        settle["fonts"] = page.evaluate(_FONT_WAIT_JS)
    except PlaywrightError as err:
        logger.warning("font wait skipped: %s", err)
        settle["fonts"] = {"error": str(err).splitlines()[0][:200]}
    settle["fonts_ms"] = int((time.monotonic() - t_img) * 1000)
    logger.info(
        "render nav (s): attempt=%d goto=%.2f compose=%.2f images=%.2f fonts=%.2f (url=%s)",
        attempt,
        t_goto - t0,
        t1 - t_goto,
        t_img - t1,
        time.monotonic() - t_img,
        request.url,
    )
    return settle


def external_user_agent(browser: Browser | None = None) -> str:
    """UA for external-site renders, derived from the real engine version.

    Headless Chromium's default UA contains ``HeadlessChrome/…``, which
    Akamai/Cloudflare-class bot filters block on sight (#178) - the same
    engine with the honest version string minus the headless marker gets
    through. The TLS fingerprint underneath is genuinely Chromium's, so
    unlike a urllib request this isn't pretending to be something it isn't.
    Falls back to a pinned version when the browser handle can't say
    (``playwright`` pins the bundled Chromium per minor, so it goes stale
    slowly and only affects the label, not the engine)."""
    version = ""
    if browser is not None:
        with contextlib.suppress(Exception):
            version = str(browser.version).strip().split(" ")[0]
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{version or '140.0.0.0'} Safari/537.36"
    )


def _screenshot_attempt(browser: Browser, request: RenderRequest, attempt: int) -> bytes:
    """A single render pass, opens a fresh context on ``browser``,
    navigates, screenshots, and disposes. Reused by both cold and warm
    paths so the ``networkidle`` timeout / font-load / pixel-exact viewport
    behaviour stays identical regardless of which path the caller took.

    ``attempt`` is the 1-indexed retry counter, surfaced in the phase log
    so a "render took 30s" investigation can spot when a goto failure
    burned the first attempt + 15s before the second one succeeded."""
    context_kwargs: dict[str, Any] = {
        "viewport": {"width": request.viewport_w, "height": request.viewport_h},
        "device_scale_factor": 1,
        "color_scheme": "light",
    }
    if request.timezone_id:
        context_kwargs["timezone_id"] = request.timezone_id
    if request.user_agent:
        # Explicit per-render override (#234), for a service that expects a
        # particular or vendor-specific client. Wins over the #178 default
        # below, and applies to composer renders too so a caller can pin the
        # UA for one push without touching the global identity.
        context_kwargs["user_agent"] = request.user_agent
    elif not request.is_composer:
        # External site: don't advertise HeadlessChrome (#178). Composer
        # self-renders keep the default UA; nothing gates localhost.
        context_kwargs["user_agent"] = external_user_agent(browser)
    context_kwargs.update(_context_extras(request))
    context = browser.new_context(**context_kwargs)
    try:
        _prime_context(context, request)
        page = context.new_page()
        _install_request_policy(page, request)
        image_net = _watch_image_requests(page)
        page.set_default_timeout(request.timeout_ms)
        # ``set_default_timeout`` covers actions (evaluate, click, …) but
        # NOT navigation, ``goto`` uses Playwright's 30s default unless
        # we override it. Without this, ``goto + fallback + evaluate +
        # screenshot`` can sum to ~75s, which races the BrowserPool's
        # outer 75s deadline and surfaces as an empty-message TimeoutError.
        page.set_default_navigation_timeout(request.timeout_ms)
        # Per-phase timing, surfaces in the add-on log so a future
        # "render took 70s" investigation can point at the specific
        # Playwright stage that timed out instead of guessing.
        t0 = time.monotonic()
        # ``load`` fires when the main document + critical subresources
        # have downloaded, fast and deterministic. ``networkidle`` was
        # the previous default for composer renders but routinely timed
        # out (widget client.js imports, font fetches, and Phosphor CSS
        # keep network busy long after the page is visually ready). When
        # goto's networkidle timed out, Playwright aborted the navigation
        # and the next ``page.evaluate`` stalled for ~60s waiting for
        # stability, which is how a normal render ballooned to 73s.
        #
        # External URLs (``is_composer=False``) are a different beast.
        # SPAs like reddit.com render only an empty shell at ``load`` and
        # don't paint real content until JS has hydrated, so screenshotting
        # at ``load`` captures a blank page. But picking ``networkidle``
        # for the goto itself hard-fails on ad-heavy news sites (Guardian,
        # arstechnica) where the network never idles. The compromise is
        # a hybrid: nav on ``load`` so we never hard-fail, then a brief
        # best-effort wait for ``networkidle`` so JS-driven SPAs get a
        # chance to settle. Sites whose networks won't idle hit the
        # ``wait_for_load_state`` timeout and we screenshot what we have.
        if not request.is_composer:
            # External URL: goto on "load" so ad-heavy sites don't hard-
            # fail at the navigation step, then a brief best-effort wait
            # for networkidle so SPAs get time to hydrate.
            page.goto(request.url, wait_until="load")
            try:
                page.wait_for_load_state("networkidle", timeout=8_000)
            except PlaywrightError:
                logger.debug("external url networkidle wait gave up", exc_info=True)
            _external_ready_wait(page, request)
        elif request.wait_until == "networkidle":
            # Composer render: translate the dataclass default
            # ``networkidle`` to ``load`` because widget CSS/JS keep
            # network busy long after the page is visually ready.
            page.goto(request.url, wait_until="load")
        else:
            page.goto(request.url, wait_until=request.wait_until)
        t_goto = time.monotonic()
        # composer.js sets ``window.__tesseraeComposed = true`` after
        # every cell's mount() promise resolves. That's a far cleaner
        # "page is ready to screenshot" signal than networkidle. The
        # poll is best-effort: if it times out (a stuck widget mount)
        # we screenshot whatever's rendered rather than failing.
        #
        # Skipped entirely for external URLs: ``__tesseraeComposed`` is a
        # composer.js-only signal that has no meaning on reddit.com /
        # bbc.com / any other site, and waiting 15s for a flag that
        # never fires is the bulk of why Send → Webpage felt slow.
        if request.is_composer:
            try:
                page.wait_for_function(
                    "window.__tesseraeComposed === true",
                    timeout=max(request.timeout_ms, _COMPOSE_SIGNAL_TIMEOUT_MS),
                )
            except PlaywrightError as err:
                logger.warning("composer mount wait timed out: %s", err)
        t1 = time.monotonic()
        # Block on every <img> the page (including shadow roots) has
        # already issued a request for, capped at 5 s. The compose-
        # done signal only proves widget JS finished writing markup
        # , slow remote images (HA cameras, Spotify art, Unsplash
        # CDN) keep downloading after that, and the screenshot would
        # otherwise capture a half-loaded / broken-image frame.
        failures: tuple[ImageFailure, ...] = ()
        try:
            failures = _log_failed_images(page.evaluate(_IMAGE_WAIT_JS), image_net)
        except PlaywrightError as err:
            logger.warning("image wait skipped: %s", err)
        t_img = time.monotonic()
        # Block screenshot until every cell's font is actually loaded.
        # ``document.fonts.ready`` only awaits fonts already pending;
        # ``document.fonts.load()`` triggers the request and waits.
        #
        # Best-effort: if the page is mid-navigation when we hit evaluate
        # ("Execution context was destroyed"), or the font CSS itself
        # raises, fall through to the screenshot anyway. Most cells have
        # already settled by this point; a missed font wait beats a
        # whole-render failure on what's a cosmetic refinement.
        try:
            page.evaluate(_FONT_WAIT_JS)
        except PlaywrightError as err:
            logger.warning("font wait skipped: %s", err)
        t2 = time.monotonic()
        png: bytes = page.screenshot(
            full_page=False,
            type="png",
            animations="disabled",
            omit_background=False,
        )
        t3 = time.monotonic()
        logger.info(
            "render phases (s): attempt=%d goto=%.2f compose=%.2f images=%.2f fonts=%.2f screenshot=%.2f (url=%s)",
            attempt,
            t_goto - t0,
            t1 - t_goto,
            t_img - t1,
            t2 - t_img,
            t3 - t2,
            request.url,
        )
        return RenderedPng(_stamp_step_items(png, page) if request.is_composer else png, failures)
    finally:
        # Closing the context tears down the page, cookies, localStorage,
        # font cache, so the next render starts clean even though the
        # browser itself stays alive on the warm path.
        try:
            context.close()
        except Exception:
            logger.debug("context close failed (continuing)", exc_info=True)


# Redirect hops a public-only fetch follows before giving up; urllib's own
# limit is 10, and a feed behind more than a handful is a loop.
FETCH_MAX_REDIRECTS = 5


def _get_public_only(context: Any, request: FetchRequest) -> Any:
    """GET ``request.url`` with every hop checked against the SSRF guard.

    ``context.request`` is Playwright's APIRequestContext, which page
    interception does not see, so the redirect policy that guards a render
    (:func:`_install_request_policy`) can't cover it. Redirects are turned off
    and followed here instead, each target validated before it is requested.
    Same guarantee level as the render interceptor: the host is resolved and
    checked, with no IP pinning against DNS rebinding."""
    from app.net_guard import BlockedURLError, assert_public_url

    url = request.url
    for _ in range(FETCH_MAX_REDIRECTS + 1):
        assert_public_url(url)
        response = context.request.get(url, timeout=request.timeout_ms, max_redirects=0)
        if response.status not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("location", "")
        if not location:
            return response
        url = urljoin(url, location)
    raise BlockedURLError("too many redirects")


def _fetch_one(browser: Browser, request: FetchRequest) -> str:
    """One-shot fetch through a fresh incognito context's APIRequest
    pipeline. We don't navigate a page (Reddit serves RSS as XML, the
    browser would render a tree but the response body is the only thing
    we want), we just use the context's network stack to GET the URL.

    Going via Chromium gets us the browser's TLS/JA3 fingerprint and
    realistic HTTP/2 frame ordering, which is what upstreams like Reddit
    actually fingerprint on. ``urllib`` looks bot-shaped at that layer
    even with a Safari User-Agent.

    Raises on non-2xx so the caller can decide whether to fall back."""
    extra_headers: dict[str, str] = {}
    if request.accept:
        extra_headers["Accept"] = request.accept
    context_kwargs: dict[str, Any] = {}
    if request.user_agent:
        context_kwargs["user_agent"] = request.user_agent
    if extra_headers:
        context_kwargs["extra_http_headers"] = extra_headers
    context = browser.new_context(**context_kwargs)
    try:
        if request.allow_local:
            response = context.request.get(request.url, timeout=request.timeout_ms)
        else:
            response = _get_public_only(context, request)
        if not response.ok:
            raise RuntimeError(f"HTTP {response.status} {response.status_text}")
        return response.text()
    finally:
        try:
            context.close()
        except Exception:
            logger.debug("fetch context close failed (continuing)", exc_info=True)


def _attach_diag_listeners(page: Any) -> dict[str, list[dict[str, Any]]]:
    """Wire Playwright page events into capped event lists and return them.

    Console + pageerror events aggregate across every frame of the page,
    including the origin-less code-element sandboxes (same page target), so a
    script throwing inside a sandbox surfaces here without any bridge into the
    frame. Network events catch hard failures (DNS, aborts) AND soft ones
    (a 404 font URL returns a response, not a failure)."""
    events: dict[str, list[dict[str, Any]]] = {"console": [], "page_errors": [], "network": []}

    def _add(stream: str, entry: dict[str, Any]) -> None:
        bucket = events[stream]
        if len(bucket) < _DIAG_MAX_EVENTS:
            bucket.append(entry)

    # Non-error console levels get their own smaller budget. They were dropped
    # entirely, so a code element's own ``console.log`` never reached
    # render_report(debug=1) and print-debugging a sandboxed element was
    # impossible. Letting them share the single bucket is not enough either: a
    # chatty element would fill it and push out the errors, which are the
    # entries the report exists for. Separate budgets mean a flood of logs can
    # never cost a stack trace.
    _chatty = {"count": 0}
    _DIAG_MAX_CHATTY = max(1, _DIAG_MAX_EVENTS // 2)

    def _on_console(msg: Any) -> None:
        level = msg.type
        if level not in ("error", "warning"):
            if _chatty["count"] >= _DIAG_MAX_CHATTY:
                return
            _chatty["count"] += 1
        loc = msg.location or {}
        _add(
            "console",
            {
                "level": level,
                "text": msg.text[:500],
                "url": str(loc.get("url", ""))[:300],
                "line": loc.get("lineNumber"),
            },
        )

    def _on_pageerror(err: Any) -> None:
        _add("page_errors", {"message": str(err)[:500]})

    def _on_requestfailed(req: Any) -> None:
        _add(
            "network",
            {
                "url": req.url[:300],
                "resource_type": req.resource_type,
                "error": str(req.failure or "failed")[:200],
            },
        )

    def _on_response(resp: Any) -> None:
        if resp.status < 400:
            return
        _add(
            "network",
            {
                "url": resp.url[:300],
                "resource_type": resp.request.resource_type,
                "status": resp.status,
            },
        )

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("requestfailed", _on_requestfailed)
    page.on("response", _on_response)
    return events


def _inspect_attempt(browser: Browser, request: InspectRequest, attempt: int) -> Any:
    """Navigate the composed page and return ``page.evaluate(script)``. Fresh
    context per attempt, same hydration waits the screenshot path uses. With
    ``request.diagnostics`` the result is wrapped as
    ``{"result": ..., "diagnostics": ...}`` (see :class:`InspectRequest`)."""
    context, page = _new_composer_page(browser, request.render)
    try:
        events = _attach_diag_listeners(page) if request.diagnostics else None
        settle = _navigate_and_settle(page, request.render, attempt)
        result = page.evaluate(request.script)
        if events is None:
            return result
        return {"result": result, "diagnostics": {"settle": settle, **events}}
    finally:
        try:
            context.close()
        except Exception:
            logger.debug("inspect context close failed (continuing)", exc_info=True)


def _capture_attempt(browser: Browser, request: CaptureRequest, attempt: int) -> tuple[bytes, Any]:
    """One render pass that returns ``(png, script_result)`` from a single
    page session. Navigation + settle mirror the screenshot path exactly;
    the script evaluation is best-effort (``None`` on failure) so touch
    extraction can never sink a push."""
    context, page = _new_composer_page(browser, request.render)
    try:
        image_net = _watch_image_requests(page)
        settle = _navigate_and_settle(page, request.render, attempt, image_net)
        images = settle.get("images")
        detail = images.get("failed_detail") if isinstance(images, dict) else None
        failures = tuple(ImageFailure(**d) for d in detail) if isinstance(detail, list) else ()
        png: bytes = page.screenshot(
            full_page=False,
            type="png",
            animations="disabled",
            omit_background=False,
        )
        result: Any = None
        try:
            result = page.evaluate(request.script)
        except PlaywrightError as err:
            logger.warning("capture script skipped: %s", err)
        return RenderedPng(_stamp_step_items(png, page), failures), result
    finally:
        try:
            context.close()
        except Exception:
            logger.debug("capture context close failed (continuing)", exc_info=True)


def _capture_one(browser: Browser, request: CaptureRequest) -> tuple[bytes, Any]:
    """Retry shell around ``_capture_attempt`` (see ``_run_attempts``)."""
    return _run_attempts(
        request.render,
        lambda attempt: _capture_attempt(browser, request, attempt),
        lambda out: out[0],
        "capture",
    )


def capture_composed(
    request: CaptureRequest, *, pool: BrowserPool | None = None
) -> tuple[bytes, Any]:
    """Screenshot the composed URL and evaluate the script in the same page
    session; returns ``(png, script_result)``. Warm path via ``pool`` when
    supplied, else a one-shot Chromium launch."""
    if pool is not None:
        return pool.capture(request)
    with sync_playwright() as playwright:
        browser = _launch_chromium(playwright)
        try:
            return _capture_one(browser, request)
        finally:
            browser.close()


def _inspect_one(browser: Browser, request: InspectRequest) -> Any:
    """Retry shell around ``_inspect_attempt`` (mirrors ``_screenshot_one``)."""
    last_err: PlaywrightTimeoutError | None = None
    for attempt in range(1, request.render.max_attempts + 1):
        try:
            return _inspect_attempt(browser, request, attempt)
        except PlaywrightTimeoutError as err:
            last_err = err
            if attempt >= request.render.max_attempts:
                raise
            logger.warning("inspect attempt %d hit a timeout (will retry): %s", attempt, err)
    assert last_err is not None
    raise last_err


def inspect_composed(request: InspectRequest, *, pool: BrowserPool | None = None) -> Any:
    """Open the composed URL and return the JSON result of evaluating its script.
    Warm path via ``pool`` when supplied, else a one-shot Chromium launch."""
    if pool is not None:
        return pool.inspect(request)
    with sync_playwright() as playwright:
        browser = _launch_chromium(playwright)
        try:
            return _inspect_one(browser, request)
        finally:
            browser.close()


def render_to_png(request: RenderRequest, *, pool: BrowserPool | None = None) -> bytes:
    """Open the URL in headless Chromium and return a PNG screenshot.

    The browser viewport matches viewport_w/h exactly so the screenshot is
    pixel-equal to what the panel will receive (after each renderer
    transforms it).

    If ``pool`` is supplied the render runs against its long-lived browser
    (cheap, ~200 ms steady-state). Otherwise a fresh ``sync_playwright`` +
    ``chromium.launch()`` is spun up per call (~1–2 s, but zero idle RAM)."""
    if pool is not None:
        return pool.render(request)
    with sync_playwright() as playwright:
        browser = _launch_chromium(playwright)
        try:
            return _screenshot_one(browser, request)
        finally:
            browser.close()


# -- warm path: long-lived browser owned by a dedicated thread -----------


_PoolRequest = RenderRequest | FetchRequest | InspectRequest | CaptureRequest


class _PoolWorker:
    """One generation of the pool's worker: its thread, its queue, and what
    it is running right now. The pool swaps in a fresh generation when this
    one is stuck on a single task past that task's deadline."""

    def __init__(self) -> None:
        # Items are (request, future, budget_s), or the empty-tuple
        # sentinel that tells the worker to exit.
        self.q: queue.Queue[
            tuple[_PoolRequest, concurrent.futures.Future[Any], float] | tuple[()]
        ] = queue.Queue()
        self.thread: threading.Thread | None = None
        self.retired = threading.Event()
        # Monotonic start of the task in hand, and how long its caller
        # waits for it. None while the worker is idle.
        self.busy_since: float | None = None
        self.busy_budget_s: float = 0.0


class BrowserPool:
    """Long-running Chromium owned by a single worker thread.

    Playwright's sync API binds objects (Playwright, Browser, Page) to the
    OS thread that created them, so the pool routes every render request
    through one dedicated worker that owns the ``sync_playwright`` instance
    and the launched Chromium handle. Callers from any other thread enqueue
    a (request, Future) pair and block on the future.

    Each render still uses a fresh ``context``, so cookies / localStorage /
    runtime font cache never leak between dashboards. Only the browser
    process is reused, which is where the ~1.5 s of cold-start lives.

    Crash recovery: if Chromium dies under us, the next render relaunches
    it. A caller that gives up cancels its task so the worker skips it
    instead of rendering for nobody. If the worker is still inside one task
    past that task's own deadline, a Playwright call has hung (one with no
    timeout of its own), so the pool retires that worker, moves the queued
    tasks to a fresh worker with its own Chromium, and lets the stuck one
    exit whenever its call returns. Before this, one hung call made every
    later render time out until the process restarted."""

    _SENTINEL: Final = ()  # signal the worker to drain + exit

    def __init__(self) -> None:
        self._worker: _PoolWorker | None = None
        self._lock = threading.Lock()
        self._stopped = False

    @property
    def _thread(self) -> threading.Thread | None:
        worker = self._worker
        return worker.thread if worker is not None else None

    def start(self) -> None:
        with self._lock:
            if self._worker is not None or self._stopped:
                return
            self._worker = self._spawn_locked()

    def stop(self, *, timeout: float = 10.0) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            worker = self._worker
        if worker is None or worker.thread is None:
            return
        worker.q.put(self._SENTINEL)
        worker.thread.join(timeout=timeout)
        if worker.thread.is_alive():
            logger.warning("browser pool worker did not exit within %.1fs", timeout)

    def render(self, request: RenderRequest) -> bytes:
        # Allow the request's own timeout × max_attempts (so retries fit)
        # plus generous slack for launch + context setup.
        return cast(
            bytes, self._submit(request, (request.timeout_ms * request.max_attempts) / 1000 + 60)
        )

    def inspect(self, request: InspectRequest) -> Any:
        """Run an inspect (evaluate) task on the pooled browser and return its
        JSON result. Same lazy-start + timeout envelope as ``render``."""
        return self._submit(
            request, (request.render.timeout_ms * request.render.max_attempts) / 1000 + 60
        )

    def capture(self, request: CaptureRequest) -> tuple[bytes, Any]:
        """Run a screenshot + script capture on the pooled browser. Same
        lazy-start + timeout envelope as ``render``."""
        return cast(
            tuple[bytes, Any],
            self._submit(
                request, (request.render.timeout_ms * request.render.max_attempts) / 1000 + 60
            ),
        )

    def fetch_text(self, request: FetchRequest) -> str:
        """Fetch a URL through the pooled Chromium's network stack.
         Returns the response body as text. Each call spawns a fresh
         incognito context so cookies don't carry between widgets / sites
        , important for Reddit, which keys its rate-limit / challenge on
         the cookie jar."""
        return cast(str, self._submit(request, request.timeout_ms / 1000 + 60))

    def _submit(self, request: _PoolRequest, budget_s: float) -> Any:
        # Lazy start on first request, the App settings toggle decides
        # whether the caller routes here at all, so the pool stays cold
        # (no Chromium spawned) if it's never asked.
        with self._lock:
            if self._stopped:
                raise RuntimeError("browser pool has been stopped")
            if self._worker is None:
                self._worker = self._spawn_locked()
            worker = self._worker
            fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
            worker.q.put((request, fut, budget_s))
        try:
            return fut.result(timeout=budget_s)
        except concurrent.futures.TimeoutError:
            # Nobody is waiting any more: drop the task if it hasn't
            # started, then check whether the worker is stuck.
            fut.cancel()
            self._replace_if_stuck()
            raise TimeoutError(f"browser pool gave no result within {budget_s:.0f}s") from None

    def _spawn_locked(self) -> _PoolWorker:
        worker = _PoolWorker()
        t = threading.Thread(
            target=self._run, args=(worker,), name="tesserae-browser-pool", daemon=True
        )
        worker.thread = t
        t.start()
        return worker

    def _replace_if_stuck(self) -> None:
        with self._lock:
            worker = self._worker
            if worker is None or self._stopped:
                return
            since = worker.busy_since
            if since is None:
                return
            busy_for = time.monotonic() - since
            if busy_for <= worker.busy_budget_s:
                # Busy on a task still inside its deadline: a backlog,
                # not a hang. Cancelling our own task was enough.
                return
            logger.warning(
                "browser pool worker stuck on one task for %.0fs (deadline %.0fs); "
                "starting a fresh worker and Chromium",
                busy_for,
                worker.busy_budget_s,
            )
            worker.retired.set()
            fresh = self._spawn_locked()
            while True:
                try:
                    item = worker.q.get_nowait()
                except queue.Empty:
                    break
                if item != self._SENTINEL:
                    fresh.q.put(item)
            # The stuck worker exits on this once its call returns, and
            # closes its Chromium on the way out.
            worker.q.put(self._SENTINEL)
            self._worker = fresh

    def _handoff(self, item: tuple[_PoolRequest, concurrent.futures.Future[Any], float]) -> None:
        """Pass a task a retired worker dequeued to the current worker."""
        with self._lock:
            current = self._worker
            if current is None or self._stopped:
                item[1].cancel()
                return
            current.q.put(item)

    def _run(self, worker: _PoolWorker) -> None:
        pw: Playwright | None = None
        browser: Browser | None = None
        # The crisp-text switch the running browser was started with: a
        # change takes a new browser, since fontconfig is read at launch.
        launched_crisp = False
        try:
            pw = sync_playwright().start()
            while True:
                item = worker.q.get()
                if item == self._SENTINEL:
                    break
                # Narrow the type, non-sentinel items are always
                # (request, future, budget) tuples per the put() contract.
                request, fut, budget_s = item  # type: ignore[misc]
                if worker.retired.is_set():
                    self._handoff((request, fut, budget_s))
                    break
                # False when the caller already gave up and cancelled it.
                if not fut.set_running_or_notify_cancel():
                    continue
                worker.busy_since = time.monotonic()
                worker.busy_budget_s = budget_s
                try:
                    crisp = crisp_text()
                    if browser is None or not browser.is_connected() or crisp != launched_crisp:
                        if browser is not None:
                            with contextlib.suppress(Exception):
                                browser.close()
                        browser = _launch_chromium(pw, crisp)
                        launched_crisp = crisp
                    if isinstance(request, FetchRequest):
                        fut.set_result(_fetch_one(browser, request))
                    elif isinstance(request, InspectRequest):
                        fut.set_result(_inspect_one(browser, request))
                    elif isinstance(request, CaptureRequest):
                        fut.set_result(_capture_one(browser, request))
                    else:
                        fut.set_result(_screenshot_one(browser, request))
                except Exception as exc:
                    fut.set_exception(exc)
                    # Force a relaunch if the browser is actually dead, OR
                    # if Playwright reported "Execution context was
                    # destroyed", that error indicates the page-level
                    # state is corrupted in ways the next ``new_context``
                    # might not recover from. ``is_connected()`` returns
                    # True on a dead-but-still-attached Chromium, so we
                    # need both checks.
                    exc_str = str(exc).lower()
                    poisoned = (
                        "execution context was destroyed" in exc_str
                        or "target page, context or browser has been closed" in exc_str
                    )
                    if browser is not None and (not browser.is_connected() or poisoned):
                        with contextlib.suppress(Exception):
                            browser.close()
                        browser = None
                finally:
                    worker.busy_since = None
        finally:
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    logger.debug("browser close on shutdown failed", exc_info=True)
            if pw is not None:
                try:
                    pw.stop()
                except Exception:
                    logger.debug("playwright stop on shutdown failed", exc_info=True)


def keep_browser_warm(settings: Any) -> bool:
    """Return True when ``settings.app.keep_browser_warm`` is enabled (default True)."""
    if settings is None:
        return True
    return is_truthy(settings.get_section("app").get("keep_browser_warm", True))


def active_browser_pool(app: Any) -> BrowserPool | None:
    """Return the warm :class:`BrowserPool` when configured and enabled by
    ``settings.app.keep_browser_warm``, else ``None`` (cold per-render launch).

    ``app.config["BROWSER_POOL"]`` stays populated whenever Chromium
    rendering is available (capability checks such as companion previews
    check its presence), while every render / capture / inspect call site
    routes through this helper so turning ``keep_browser_warm`` off keeps
    Playwright and Chromium at zero idle RAM across the entire app.
    """
    pool: BrowserPool | None = app.config.get("BROWSER_POOL")
    if pool is None:
        return None
    return pool if keep_browser_warm(app.config.get("SETTINGS_STORE")) else None
