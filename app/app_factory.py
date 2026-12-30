"""Flask app factory.

Wires the plugin / renderer / device registries, composer, settings
store, auth gate, admin routes, MQTT transport (rebuildable on broker
setting changes via :func:`app.transport_wiring._rebuild_transport`),
push manager, and device-status subscriptions.

Usage::

    from app.main import create_app
    app = create_app()
    app.run(host="0.0.0.0", port=8765)

For tests, ``create_app(testing=True)`` swaps in a tmp data root, skips
the broker connection (via the no-op MQTT client in
``transport_wiring``), and short-circuits the auth gate so test
clients can hit /settings without juggling sessions.
"""

from __future__ import annotations

import atexit
import hashlib
import logging
import mimetypes
import os
import time
import weakref
from collections.abc import Callable
from datetime import tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import (
    Flask,
    abort,
    has_request_context,
    redirect,
    request,
    send_from_directory,
    url_for,
)
from flask.json.provider import DefaultJSONProvider
from markupsafe import escape
from pydantic import BaseModel
from werkzeug.wrappers import Response

from app import (
    artwork,
    artwork_routes,
    auth,
    bloomin8_api,
    clock_text,
    commons,
    composer,
    device_battery_routes,
    device_loader,
    events_routes,
    experiments,
    genai,
    history_routes,
    logs_routes,
    native_routes,
    onboarding,
    online,
    page_routes,
    plugin_loader,
    renderer_loader,
    schedule_routes,
    send_routes,
    server_identity,
    settings_routes,
    stats_routes,
    themes_routes,
    touch_monitor_routes,
    trmnl_api,
    webhook_routes,
)
from app import (
    install_id as install_id_module,
)
from app import mcp_bridge as _mcp_bridge
from app import version_check as _version_check
from app import widget_updates as _widget_updates
from app.discovery import DiscoveryCache
from app.ha_discovery import HomeAssistantDiscovery
from app.scheduler import Scheduler
from app.state.event_log import EventLog
from app.state.page_store import PageStore, migrate_canvases_to_pages
from app.state.room_store import RoomStore
from app.state.settings_store import SettingsStore
from app.transport_wiring import _is_reloader_watcher, _rebuild_transport

logger = logging.getLogger(__name__)

REPO_ROOT: Path = Path(__file__).resolve().parent.parent


_MAX_THUMB_HEIGHT_MULTIPLIER: int = 8


def _collect_discovered(app: Flask) -> list[dict[str, Any]]:
    """Devices that announced themselves but are not registered yet, for
    the topbar "new devices" chip. Reads the discovery cache only, so it
    is cheap enough to run on every page render; never raises."""
    cache = app.config.get("DISCOVERY_CACHE")
    registry = app.config.get("DEVICE_REGISTRY")
    if cache is None or registry is None:
        return []
    try:
        known = set(registry.devices)
        return [{"id": d.id, "kind": d.kind, "ip": d.ip} for d in cache.all() if d.id not in known]
    except Exception:
        return []


def _collect_nav_devices(app: Flask) -> list[dict[str, str]]:
    """Registered device instances as ``{id, name}``, sorted by name."""

    registry = app.config.get("DEVICE_REGISTRY")

    if registry is None:
        return []

    found = [{"id": d.id, "name": d.display_name} for d in registry.all() if d.kind_of is not None]

    return sorted(found, key=lambda d: d["name"].lower())


def _collect_battery_status(app: Flask) -> list[dict[str, Any]]:
    """Snapshot of every registered device instance that reported a
    battery_pct in its last heartbeat. Returns a list of ``{id, name,
    pct, tone}`` dicts sorted worst-charge-first so the topbar
    indicator + popover always lead with the device that needs
    attention. ``tone`` is one of ``"critical"`` / ``"low"`` / ``"ok"``
    so the template can colour-code without re-doing the math.

    Per-device ``battery_offset`` manifests (see
    :mod:`app.battery_offset`) apply here as well as on the
    /devices/battery dashboard, so the topbar number, the popover
    list, and the dashboard all read the same calibrated value.
    Without this the user could set an offset on the device card and
    still see the topbar showing the raw firmware reading.

    Mains-powered devices (no battery, the Pi paths) are omitted, the
    indicator doesn't render at all when the list is empty so a
    panel-only deployment stays uncluttered."""
    from app.battery_offset import apply_to_pct, get_offset

    registry = app.config.get("DEVICE_REGISTRY")
    status_cache: dict[str, dict[str, Any]] = app.config.get("DEVICE_STATUS") or {}
    if registry is None:
        return []
    out: list[dict[str, Any]] = []
    for device in registry.devices.values():
        # Built-in kinds aren't real targets; only user-registered
        # instances heartbeat to the status cache.
        if device.kind_of is None:
            continue
        status = status_cache.get(device.id) or {}
        parsed = status.get("parsed") or {}
        raw_pct = parsed.get("battery_pct")
        raw_mv = parsed.get("battery_mv")
        if raw_pct is None and raw_mv is None:
            continue
        try:
            raw_pct_int: int | None = int(raw_pct) if raw_pct is not None else None
        except (TypeError, ValueError):
            continue
        try:
            raw_mv_int: int | None = int(raw_mv) if raw_mv is not None else None
        except (TypeError, ValueError):
            raw_mv_int = None
        mv_off, pct_off = get_offset(device.manifest)
        pct = apply_to_pct(raw_pct_int, mv_off, pct_off, raw_mv=raw_mv_int)
        if pct is None:
            continue
        if pct <= 10:
            tone = "critical"
        elif pct <= 30:
            tone = "low"
        else:
            tone = "ok"
        out.append(
            {
                "id": device.id,
                "name": device.display_name,
                "pct": pct,
                "tone": tone,
            }
        )
    out.sort(key=lambda entry: entry["pct"])
    return out


def _serve_render_thumbnail(renders_dir: Path, filename: str, width: int) -> Response | None:
    """Return a downscaled cached variant of ``filename`` at the requested
    width, or ``None`` if anything goes wrong (caller falls through to the
    full image).

    Thumbnails live under ``<renders_dir>/.thumbs/<digest>-w<width>.png``
    so they share filesystem permissions with the originals + get cleaned
    up alongside them. Naming is content-addressed: the source PNG is
    immutable (its digest IS its filename), so a thumbnail can be cached
    forever without invalidation. Aspect ratio is preserved; the only
    height cap is a safety guard against a maliciously tall input.
    """
    src = renders_dir / filename
    if not src.is_file():
        return None
    thumbs_dir = renders_dir / ".thumbs"
    base = Path(filename).stem
    suffix = Path(filename).suffix or ".png"
    thumb_name = f"{base}-w{width}{suffix}"
    thumb_path = thumbs_dir / thumb_name
    if not thumb_path.is_file():
        try:
            from PIL import Image

            thumbs_dir.mkdir(parents=True, exist_ok=True)
            from app.lineup_thumbs import exact_fit

            with Image.open(src) as source:
                fmt = source.format
                im = source.resize(
                    exact_fit(source.size, width, width * _MAX_THUMB_HEIGHT_MULTIPLIER),
                    Image.Resampling.LANCZOS,
                )
                # Pass format= explicitly so Pillow doesn't try to
                # infer it from the temp path's extension. The tmp
                # filename has ``.tmp`` appended for atomic-rename
                # discipline, which used to break Pillow's
                # extension-based format guess with
                # ``unknown file extension: .tmp``.
                tmp_path = thumb_path.with_name(thumb_path.name + ".tmp")
                im.save(tmp_path, format=fmt or "PNG", optimize=True)
                tmp_path.replace(thumb_path)
        except Exception:
            logger.warning("thumbnail render failed for %s", filename, exc_info=True)
            return None
    return send_from_directory(thumbs_dir, thumb_name)


def _resolve_app_timezone(app: Flask) -> tzinfo | None:
    """The configured app timezone via the resolver the factory registers
    under ``RESOLVE_TIMEZONE``; None (host-local) when it isn't wired."""
    resolver = app.config.get("RESOLVE_TIMEZONE")
    if not callable(resolver):
        return None
    try:
        tz = resolver()
    except Exception:
        return None
    return tz if isinstance(tz, tzinfo) else None


def _stop_at_exit(method: Callable[[], object]) -> None:
    """Run a bound ``stop``/``shutdown`` on interpreter exit without keeping
    its object alive. ``atexit`` holds what it is given until exit, so a
    plain ``atexit.register(obj.stop)`` pins ``obj`` and, through it, the
    whole app; every ``create_app`` in a test process then stayed in memory
    for good, and the CI coverage job ran its 16 GB runner out of memory."""
    ref = weakref.WeakMethod(method)

    def _call() -> None:
        bound = ref()
        if bound is not None:
            bound()

    atexit.register(_call)


def _static_digest(root: Path) -> str:
    """A short digest of every file under ``root`` (relative path, size and
    modification time), for the static URLs' cache-busting version. Empty
    when there is nothing to read."""
    h = hashlib.sha256()
    try:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            st = path.stat()
            h.update(f"{path.relative_to(root)}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    except OSError:
        return ""
    return h.hexdigest()[:10]


def create_app(
    *,
    testing: bool = False,
    dev: bool = False,
    data_root: Path | None = None,
    plugins_dir: Path | None = None,
    renderers_dir: Path | None = None,
    devices_dir: Path | None = None,
) -> Flask:
    """Construct the Flask app with everything wired."""
    # Modern Python registers ``.webmanifest`` → ``application/manifest+json``
    # in the standard mimetypes module, but Alpine-based containers and
    # Windows installs sometimes ship without that entry, which makes
    # browsers ignore the manifest. Register defensively at startup.
    mimetypes.add_type("application/manifest+json", ".webmanifest")
    app = Flask(
        __name__,
        template_folder=str(REPO_ROOT / "templates"),
        static_folder=str(REPO_ROOT / "static"),
        static_url_path="/static",
    )
    app.testing = testing

    # Pydantic models in templates: Flask's tojson filter (and jsonify)
    # round-trip values through ``app.json.dumps``, which doesn't know
    # how to serialize Pydantic v2 BaseModel instances by default. The
    # rotation + schedule edit forms hand the live model's
    # ``conditions: list[Condition]`` straight to ``| tojson``, so the
    # second a step gains a condition the next edit re-render 500s.
    # Patching the JSON provider once here fixes that for every caller.
    class _PydanticJSONProvider(DefaultJSONProvider):
        def default(self, o: Any) -> Any:
            if isinstance(o, BaseModel):
                return o.model_dump()
            return super().default(o)

    app.json = _PydanticJSONProvider(app)

    # Home Assistant Add-on / Ingress support is split in two:
    #
    # * The URL-prefix middleware always wraps the WSGI app. It only
    #   acts when ``X-Ingress-Path`` is present on a request, a no-op
    #   for every non-HA install, so wrapping unconditionally is safe
    #   and avoids the "I set the env var but URLs still 404" footgun
    #   when only one of the two knobs is configured.
    #
    # * The auth-gate bypass requires the ``TESSERAE_HA_INGRESS=1`` env
    #   var, the header on the live request, AND that the request came
    #   from the Supervisor's ingress proxy (app.auth.is_ha_ingress_request).
    #   The header by itself is not proof of anything: the app's port is
    #   published on the host too, so any LAN client can send it.
    app.config["HA_INGRESS_MODE"] = os.environ.get("TESSERAE_HA_INGRESS", "").strip() in {
        "1",
        "true",
        "yes",
        "on",
    }
    # Extra networks the auth gate treats as local, on top of the fixed
    # private ranges (comma-separated CIDRs). Merged with the Settings UI
    # list at request time; see app.auth._is_private_client.
    app.config["TRUSTED_NETWORKS"] = os.environ.get("TESSERAE_TRUSTED_NETWORKS", "").strip()
    # Extra proxy peers allowed to supply forwarding/ingress metadata. This
    # does not grant client access; TRUSTED_NETWORKS controls that separately.
    app.config["TRUSTED_PROXIES"] = os.environ.get("TESSERAE_TRUSTED_PROXIES", "").strip()

    class _IngressPrefixMiddleware:
        """Read the public path HA Supervisor proxied this request from
        and patch the WSGI environ so Flask's ``url_for`` emits URLs
        the iframe can follow. Header looks like
        ``X-Ingress-Path: /api/hassio_ingress/<token>``; some Supervisor
        versions strip it from PATH_INFO, some don't, so we tolerate
        both."""

        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __call__(self, environ: dict[str, Any], start_response: Any) -> Any:
            prefix = environ.get("HTTP_X_INGRESS_PATH", "").rstrip("/")
            if prefix:
                environ["SCRIPT_NAME"] = prefix
                path = environ.get("PATH_INFO", "")
                if path.startswith(prefix):
                    environ["PATH_INFO"] = path[len(prefix) :] or "/"
            return self._inner(environ, start_response)

    app.wsgi_app = _IngressPrefixMiddleware(app.wsgi_app)  # type: ignore[method-assign]

    # Operator-supplied ``Public URL`` override (Settings → App). Force-
    # overrides the scheme + host + port Flask sees on every request, so
    # ``url_for(..., _external=True)`` builds URLs from the configured
    # public URL even when the upstream reverse proxy isn't sending the
    # ``X-Forwarded-*`` headers ProxyFix expects. Empty value = no-op,
    # falls back to ProxyFix + request auto-detection.
    class _PublicUrlOverrideMiddleware:
        """Inject ``wsgi.url_scheme`` / ``HTTP_HOST`` from the configured
        public URL so external link generation is reverse-proxy-agnostic.

        Reads the settings store per request rather than capturing at
        startup so the operator can change the value without a restart.
        Failing to parse the value (typo, missing scheme) silently
        falls back to the unchanged environ, keeping the appliance
        reachable while the bad value gets fixed.
        """

        def __init__(self, inner: Any, app_config: dict[str, Any]) -> None:
            self._inner = inner
            self._app_config = app_config

        def __call__(self, environ: dict[str, Any], start_response: Any) -> Any:
            # ProxyFix has resolved the request's actual origin by this point.
            # Keep it for provenance checks before public_url replaces it for
            # external link generation (direct LAN forms must keep working).
            from werkzeug.wrappers import Request

            environ["tesserae.request_origin"] = Request(environ).host_url
            store = self._app_config.get("SETTINGS_STORE")
            if store is None:
                return self._inner(environ, start_response)
            try:
                section = store.get_section("app") or {}
                raw = str(section.get("public_url") or "").strip().rstrip("/")
                if raw:
                    from urllib.parse import urlparse

                    parsed = urlparse(raw)
                    if parsed.scheme and parsed.netloc:
                        environ["wsgi.url_scheme"] = parsed.scheme
                        environ["HTTP_HOST"] = parsed.netloc
            except Exception:
                pass
            return self._inner(environ, start_response)

    app.wsgi_app = _PublicUrlOverrideMiddleware(app.wsgi_app, app.config)  # type: ignore[method-assign]

    # Trust ``X-Forwarded-*`` headers when a reverse proxy (NGINX Proxy
    # Manager, Caddy, Cloudflare Tunnel, an HA Ingress sidecar) is in
    # front of us. Without this, plugin OAuth callbacks ``url_for(...,
    # _external=True)`` build URLs from the internal HTTP / port-8765
    # connection instead of the real public ``https://...:8443`` the
    # browser saw, and the redirect URI registered with Spotify /
    # Google / etc. won't match.
    #
    # We trust ONE hop by default; that's the standard "behind one
    # reverse proxy" topology Tesserae is run in. Operators stacking
    # multiple proxies can override via the env var. Bare-metal
    # deployments without any reverse proxy still work cleanly: the
    # headers won't be present and ProxyFix becomes a no-op.
    from werkzeug.middleware.proxy_fix import ProxyFix

    try:
        _forwarded_hops = max(0, int(os.environ.get("TESSERAE_FORWARDED_HOPS", "1")))
    except ValueError:
        _forwarded_hops = 1
    if _forwarded_hops > 0:
        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app,
            x_for=_forwarded_hops,
            x_proto=_forwarded_hops,
            x_host=_forwarded_hops,
            x_port=_forwarded_hops,
            x_prefix=_forwarded_hops,
        )

    class _TrustedProxyMiddleware:
        """Accept proxy metadata from private peers or configured proxy CIDRs.

        Run before ProxyFix, the Public URL origin capture and HA ingress.
        Host/proto now participate in provenance checks, so they need the
        same peer trust boundary as the forwarded client address.
        """

        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __call__(self, environ: dict[str, Any], start_response: Any) -> Any:
            from app.auth import peer_is_ha_ingress, peer_may_forward

            peer = environ.get("REMOTE_ADDR")
            proxies = app.config.get("TRUSTED_PROXIES", "")
            # In ingress mode ``X-Ingress-Path`` signs the caller in, so it
            # is kept only from the ingress proxy. Dropping it here, before
            # anything reads it, also keeps a LAN client from steering the
            # URL prefix or the port capture with it.
            if (
                app.config.get("HA_INGRESS_MODE")
                and "HTTP_X_INGRESS_PATH" in environ
                and not peer_is_ha_ingress(peer, proxies)
            ):
                if not getattr(self, "_warned_ingress", False):
                    self._warned_ingress = True
                    logger.warning(
                        "Ignoring X-Ingress-Path from %s: in Home Assistant ingress mode "
                        "it is accepted only from the Supervisor's ingress proxy "
                        "(172.30.32.2). If your Supervisor proxies from another address, "
                        "add it to TESSERAE_TRUSTED_PROXIES.",
                        peer,
                    )
                environ.pop("HTTP_X_INGRESS_PATH", None)
            if not peer_may_forward(peer, proxies):
                for header in (
                    "HTTP_X_FORWARDED_FOR",
                    "HTTP_X_FORWARDED_HOST",
                    "HTTP_X_FORWARDED_PROTO",
                    "HTTP_X_FORWARDED_PORT",
                    "HTTP_X_FORWARDED_PREFIX",
                    "HTTP_X_INGRESS_PATH",
                ):
                    environ.pop(header, None)
            return self._inner(environ, start_response)

    app.wsgi_app = _TrustedProxyMiddleware(app.wsgi_app)  # type: ignore[method-assign]

    # Resolve the running package version. Prefer pyproject.toml on disk
    # (so a source checkout reflects post-pip-install bumps) and fall
    # back to importlib.metadata for installed wheels. Used by the
    # static asset cache-buster below.
    def _resolve_pkg_version() -> str:
        pyproject = REPO_ROOT / "pyproject.toml"
        if pyproject.exists():
            try:
                import tomllib

                return str(
                    tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
                )
            except (OSError, KeyError, ValueError):
                pass
        try:
            from importlib import metadata as _metadata

            return _metadata.version("tesserae")
        except Exception:
            return "0.0.0"

    pkg_version = _resolve_pkg_version()
    app.config["APP_VERSION"] = pkg_version

    # Bust browser caches on every ship. A release bumps the version, but a
    # build from a branch doesn't, and its stylesheets would then be held
    # for a year: so the version also carries a digest of the static files
    # (path, size and modification time), which changes with any of them.
    # In dev we suffix the startup time so each `--dev` restart also breaks
    # the cache without the user having to hard-reload after editing
    # client.js / .css.
    static_digest = _static_digest(Path(app.static_folder or ""))
    static_version = (
        f"{pkg_version}-{static_digest}" if not dev else f"{pkg_version}-{int(time.time())}"
    )
    app.config["STATIC_VERSION"] = static_version

    @app.url_defaults
    def _add_static_version(endpoint: str, values: dict[str, Any]) -> None:
        if endpoint == "static" and "v" not in values:
            values["v"] = static_version

    # Flask serves static files with ``Cache-Control: no-cache``, which
    # makes the browser revalidate every stylesheet, script and icon font
    # on every page: ~40 conditional requests per navigation, each a round
    # trip, with the render-blocking stylesheets and the icon font (which
    # hides its glyphs until it arrives) waiting on them. That read as lag
    # and a flash of missing icons on every page change. A URL carrying
    # the current version can be cached for good, since every ship changes
    # the version (and every dev restart, above). Files reached without
    # one (the icon font and images that stylesheets refer to by relative
    # path) are cached for a day; dev keeps them revalidated. With no
    # version to go on (neither pyproject nor package metadata) nothing is
    # held for good, since an upgrade would not change the URL.
    @app.after_request
    def _cache_static(resp: Response) -> Response:
        if request.endpoint != "static" or resp.status_code not in (200, 304):
            return resp
        if pkg_version != "0.0.0" and request.args.get("v") == static_version:
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif not dev:
            resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    # Human-readable timestamp filter for templates. Used by the events
    # page so each row reads as "Jun  1 14:23:45" (local time) instead
    # of a raw unix float. Same shape on the client streamer.
    def _fmt_time(ts: float | int) -> str:
        from datetime import datetime as _dt

        from app.clock_text import clock_of

        try:
            moment = _dt.fromtimestamp(float(ts))
        except (TypeError, ValueError, OSError):
            return ""
        return f"{moment:%b} {moment.day} {clock_of(moment, seconds=True)}"

    app.jinja_env.filters["fmt_time"] = _fmt_time
    clock_text.register(app)

    # Surfaced to templates so the admin UI can flag a --dev instance
    # (reddish-orange accent) and the mDNS advertiser picks tesserae-dev.local.
    app.config["DEV_MODE"] = dev

    # Data root resolution order: explicit ``data_root=`` kwarg (tests),
    # then the ``TESSERAE_DATA_ROOT`` env var (HA Add-on sets this to
    # ``/data`` so Supervisor's per-add-on persistent volume holds
    # Tesserae's state across upgrades), then the in-repo default.
    if data_root is None:
        env_root = os.environ.get("TESSERAE_DATA_ROOT", "").strip()
        data_root = Path(env_root) if env_root else REPO_ROOT / "data"
    plugins_dir = plugins_dir or REPO_ROOT / "plugins"
    renderers_dir = renderers_dir or REPO_ROOT / "renderers"
    devices_dir = devices_dir or REPO_ROOT / "devices"
    hardware_dir = REPO_ROOT / "hardware"
    plugin_schema = REPO_ROOT / "schema" / "plugin.schema.json"
    renderer_schema = REPO_ROOT / "schema" / "renderer.schema.json"
    device_schema = REPO_ROOT / "schema" / "device.schema.json"
    hardware_schema = REPO_ROOT / "schema" / "hardware.schema.json"

    plugin_data_root = data_root / "plugins"
    plugin_data_root.mkdir(parents=True, exist_ok=True)
    renderer_data_root = data_root / "renderers"
    renderer_data_root.mkdir(parents=True, exist_ok=True)
    device_data_root = data_root / "devices"
    device_data_root.mkdir(parents=True, exist_ok=True)
    renders_dir = data_root / "core" / "renders"
    renders_dir.mkdir(parents=True, exist_ok=True)
    # Marketplace-installed widgets land under the persistent data
    # volume so they survive Docker / HA Add-on image upgrades (which
    # replace the bundled plugins_dir at /app/plugins/). Added in
    # 0.42.2; see https://github.com/dmellok/tesserae/issues/11 (if any).
    user_plugins_dir = data_root / "marketplace"
    user_plugins_dir.mkdir(parents=True, exist_ok=True)
    # Widgets pushed by an authoring client (Tesserae Studio) over the MCP
    # push API land here, isolated from catalog installs (different
    # lifecycle: dev pushes, no InstalledRecord). Walked ahead of the
    # marketplace dir so a pushed widget being actively edited wins over an
    # installed copy of the same id; bundled ids still win over both.
    authored_dir = data_root / "authored"
    authored_dir.mkdir(parents=True, exist_ok=True)

    settings = SettingsStore(data_root / "core" / "settings.json")
    app.config["SETTINGS_STORE"] = settings

    # Install identifier: a random UUID generated on first startup and
    # persisted at ``data/core/install_id.json``. Widgets that declare
    # ``needs_install_id`` or ``needs_scoped_id`` in their manifest read
    # this off the app config through the composer's render context.
    # v0.70.0.
    app.config["INSTALL_ID"] = install_id_module.load_or_create(data_root)
    # When running as an HA Add-on, Supervisor's options.json is the
    # canonical place for MQTT connection + log level. Apply it before
    # auth.secret_key / the transport wiring read the broker section,
    # so they see the HA-supplied values on every restart. No-op
    # outside HA (no options.json present).
    if app.config.get("HA_INGRESS_MODE"):
        from app.ha_options import apply_ha_options

        apply_ha_options(settings)
    app.secret_key = auth.secret_key(settings)

    # Session cookie attributes, set rather than inherited (#251). The
    # provenance hook below also blocks cross-origin admin mutations:
    # SameSite alone permits requests from another port on the same host.
    #
    # ``Lax`` and not ``Strict``: Strict also withholds the cookie on a
    # top-level GET arriving from another origin, so following a link to the
    # dashboard from Home Assistant or a chat message would land the operator
    # on a login page. Lax blocks the cross-site POST, which is the shape that
    # matters here.
    #
    # ``Secure`` is deliberately NOT set. These installs are overwhelmingly
    # plain HTTP on a LAN or a Pi, and a Secure cookie is simply not sent over
    # HTTP -- pinning it would log every one of them out rather than protect
    # anything. An operator terminating TLS in front can set it themselves.
    # Assigned, not ``setdefault``: Flask ships ``SESSION_COOKIE_SAMESITE``
    # already present and set to ``None``, so a setdefault silently leaves the
    # attribute off the cookie -- which is the same "inherited a default"
    # failure this block exists to close. An operator who wants ``Strict`` or
    # ``Secure`` sets them after ``create_app`` returns.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True

    from app.csrf import install_protection

    install_protection(app)

    # v0.49: at-rest encryption for manifest-declared ``secret: true``
    # fields. Resolve the SecretBox after ``auth.secret_key`` has run
    # (so the session secret is guaranteed to exist) and inject it
    # back into the store; legacy plaintext values keep reading and
    # get migrated to ciphertext on the next save.
    from app.secret_box import SecretBox

    # The HA App has no environment block to put the key in, so it gets the
    # note at info rather than a warning it cannot act on.
    secret_box = SecretBox.resolve(
        app.secret_key,
        warn=not app.config.get("HA_INGRESS_MODE"),
        secrets_stored=settings.has_wrapped_secrets(),
    )
    settings.set_secret_box(secret_box)
    app.config["SECRET_BOX"] = secret_box
    if secret_box.pinned:
        # Secrets saved before TESSERAE_SECRET_KEY was set are wrapped with
        # the key derived from the session secret, which the pinned key
        # can't open. Move them to the pinned key, once (#717).
        try:
            derived = SecretBox.from_session_secret(app.secret_key)
        except ValueError:
            derived = None
        if derived is not None:
            moved, unreadable = settings.adopt_secrets(derived)
            if moved:
                logger.warning(
                    "moved %d stored secret(s) to TESSERAE_SECRET_KEY from the key "
                    "derived from the session secret. Keep the variable set from now "
                    "on: without it they no longer open.",
                    moved,
                )
            if unreadable:
                logger.warning(
                    "%d stored secret(s) open with neither TESSERAE_SECRET_KEY nor the "
                    "key derived from the session secret, so they read as empty: %s. "
                    "Re-enter them on their Settings pages.",
                    len(unreadable),
                    ", ".join(unreadable),
                )

    def _rediscover_plugins() -> plugin_loader.PluginRegistry:
        """Rebuild the plugin registry from the same sources used at startup.
        The MCP widget-push API calls this for an in-process reload after a
        push, so an authored widget goes live without a restart."""
        return plugin_loader.discover(
            plugins_dir,
            schema_path=plugin_schema,
            data_root=plugin_data_root,
            additional_plugins_dirs=[authored_dir, user_plugins_dir],
            disabled_ids=plugin_loader.disabled_ids(settings),
            settings_store=settings,
        )

    plugins = _rediscover_plugins()
    for perr in plugins.errors:
        logger.warning("plugin loader: %s, %s", perr.plugin_id, perr.message)
    # Stashed for the MCP push API (install / reload / list authored widgets).
    app.config["AUTHORED_DIR"] = authored_dir
    app.config["PLUGINS_DIR"] = plugins_dir
    app.config["PLUGIN_SCHEMA"] = plugin_schema
    app.config["REDISCOVER_PLUGINS"] = _rediscover_plugins

    renderers = renderer_loader.discover(
        renderers_dir,
        schema_path=renderer_schema,
        data_root=renderer_data_root,
    )
    for rerr in renderers.errors:
        logger.warning("renderer loader: %s, %s", rerr.renderer_id, rerr.message)

    # Backfill firmware-native panel dims on ESP32 instance manifests
    # that predate the v0.20.x PanelPreset refactor. Without this, a
    # Waveshare 13.3" added before the refactor (which has no
    # native_w / native_h on disk) gets misclassified at runtime as an
    # Inky 13.3" by the dims-only matching loop, packs at the wrong row
    # stride, and prints a distorted-looking frame. Idempotent, does
    # nothing on a fresh install or for already-migrated manifests.
    from app.device_service import (
        backfill_native_panel_dims,
        migrate_retired_sticky_kinds,
        refine_inherited_gamuts,
        relocate_orphan_instance_files,
        restore_rest_only_transports,
    )

    # Heal instance manifests a pre-fix REST /register wrote to the data
    # root instead of data/devices/ (issue #127), so they load here and
    # the id is re-pairable. Runs before the loader scan below.
    _moved_ids = relocate_orphan_instance_files(
        data_root=data_root, device_data_root=device_data_root
    )
    if _moved_ids:
        logger.info(
            "device migration: relocated orphaned instance file(s) into data/devices/: %s",
            ", ".join(_moved_ids),
        )

    _patched_ids = backfill_native_panel_dims(device_data_root)
    if _patched_ids:
        logger.info(
            "device migration: backfilled native panel dims on %s",
            ", ".join(_patched_ids),
        )

    # Move Sticky instances off the retired CrossInk kinds. Runs before the
    # loader scan below: an instance pointing at a kind the catalog no
    # longer carries doesn't load, and the device 404s.
    _sticky_ids = migrate_retired_sticky_kinds(device_data_root)
    if _sticky_ids:
        logger.info(
            "device migration: moved %s onto %s",
            ", ".join(_sticky_ids),
            "seeed_reterminal_sticky",
        )

    devices = device_loader.discover(
        devices_dir,
        schema_path=device_schema,
        data_root=device_data_root,
        hardware_dir=hardware_dir,
        hardware_schema_path=hardware_schema,
    )
    for derr in devices.errors:
        logger.warning("device loader: %s, %s", derr.device_id, derr.message)

    # An instance of a REST-only kind (native ESP32 firmware, KOReader,
    # PicPak) that an older version let the operator "switch to MQTT" is
    # put back on REST; the client never left it (#341).
    _restored_ids = restore_rest_only_transports(devices)
    if _restored_ids:
        logger.info(
            "device migration: restored REST transport on %s (the client speaks REST only)",
            ", ".join(_restored_ids),
        )

    # Instances that carry a gamut their kind now describes more precisely
    # (an Inkplate 10 created as gray_16 before the kind became gray_8) move
    # onto the kind's value, or the packer keeps dithering against levels
    # the panel cannot show.
    _refined_ids = refine_inherited_gamuts(devices)
    if _refined_ids:
        logger.info(
            "device migration: moved %s onto their kind's gamut",
            ", ".join(_refined_ids),
        )

    # Multi-head: for each user-created device instance, clone the
    # renderers of its kind with the instance's id substituted into
    # the topic pattern. After this, each physical device has its own
    # MQTT topics even when it inherits from a shared kind. The seed
    # call carries legacy renderer-wide values for ``device_setting``
    # fields (dither/saturation/contrast) into the clone if it hasn't
    # been tuned yet, keeps upgrades invisible and gives new devices
    # the same defaults as the rest of the fleet.
    renderer_loader.clone_for_instances(renderers, devices)
    renderer_loader.seed_device_settings_from_base(renderers, settings)

    page_store = PageStore(data_root / "core" / "pages.json")
    # Free a dashboard's cached image folder when the page is deleted, on every
    # delete path (issue: per-dashboard asset catalog).
    from app import page_assets as _page_assets

    page_store.add_delete_listener(lambda pid: _page_assets.delete_all(data_root, pid))
    # #167 Phase 2b: decks.json is the one store for timed content. Legacy
    # schedules.json / rotations.json records are migrated in once at startup
    # and the source files renamed to *.json.migrated (rollback artifact, and
    # the guard against deleted records resurrecting on reboot). The old
    # store APIs live on as projections over the deck store, so the
    # Rotations / Schedules UIs, MCP tools, ButtonService, and scheduler
    # passes keep working unchanged against projected objects.
    from app.state.deck_migration import migrate_legacy_stores
    from app.state.deck_store import DeckStore
    from app.state.legacy_projections import RotationProjection, ScheduleProjection

    deck_store = DeckStore(data_root / "core" / "decks.json")
    legacy_report = migrate_legacy_stores(
        deck_store=deck_store,
        schedules_path=data_root / "core" / "schedules.json",
        rotations_path=data_root / "core" / "rotations.json",
    )
    if legacy_report["migrated"]:
        logger.info(
            "migrated %d legacy schedule/rotation record(s) into the deck store",
            len(legacy_report["migrated"]),
        )
    schedule_store = ScheduleProjection(deck_store)
    rotation_store = RotationProjection(deck_store)
    # Per-device rotation position + button dedup state. Written by the
    # button service on every non-dedup'd button wake; read on every
    # /frame call to decide whether to serve the manual step or the
    # time-based one.
    from app.state.device_rotation_state_store import DeviceRotationStateStore

    device_rotation_state_store = DeviceRotationStateStore(
        data_root / "core" / "device_rotation_state.json"
    )
    from app.state.album_store import AlbumStore
    from app.state.collection_resync_store import CollectionResyncStore
    from app.state.deck_nav_store import DeckNavStore

    # deck_store constructed above (before the legacy migration).
    deck_nav_store = DeckNavStore(data_root / "core" / "deck_nav.json")
    album_store = AlbumStore(data_root / "core" / "albums.json")
    collection_resync_store = CollectionResyncStore(data_root / "core" / "collection_resync.json")
    # User themes live alongside core stores at ``data/themes/user.json``.
    # The store creates the directory on first save so a fresh install
    # without any custom themes leaves no empty directory behind.
    from app.state.community_themes import CommunityThemeStore
    from app.state.user_themes import UserThemeStore

    user_themes_store = UserThemeStore(data_root / "themes" / "user.json")
    # Community themes installed from the marketplace live next door.
    # Each install drops a ``<id>/theme.json`` + ``<id>/theme.css``
    # under this dir; the store walks it lazily on every request.
    community_themes_store = CommunityThemeStore(data_root / "themes" / "community")
    # Global cap 2000; device heartbeats get a 500-row sub-cap so a busy
    # fleet can't evict push / scheduler / auth history. We also only log a
    # device event when the status actually changed (below), so steady
    # idle heartbeats don't churn the log at all.
    event_log = EventLog(data_root / "core" / "events.db", cap=2000, device_cap=500)

    # Cache of the most recent parsed status heartbeat per device. The
    # MQTT subscription updates it; the settings page reads it. Plain dict
    # , single-writer (the broker dispatcher) so no lock needed for reads.
    status_cache: dict[str, dict[str, Any]] = {}
    # Wildcard listener on tesserae/+/status feeds this cache for every
    # device id we don't yet know about; the Settings → Devices page
    # surfaces it as a "Discovered" strip with one-click register.
    discovery_cache = DiscoveryCache()

    app.config["PLUGIN_REGISTRY"] = plugins
    # Install the capability hooks once the registry is built. Idempotent,
    # so a hot-reload from the dev server re-entering create_app() doesn't
    # stack hooks. The hooks are a no-op when no widget is on the call
    # stack (see app/capabilities.py:_active for the contextvar gate).
    from app.capabilities import install as _install_capability_hooks

    _install_capability_hooks()
    app.config["RENDERER_REGISTRY"] = renderers
    app.config["DEVICE_REGISTRY"] = devices

    # Transport registry (v0.52 Phase 1c). Discovers every
    # transports/<id>/transport.json at boot and exposes the
    # metadata so the Settings UI can list MQTT + REST (and any
    # future transport someone drops in) without each transport
    # having to register itself in code. The actual MQTT and REST
    # implementations live in app/transport.py + app/rest_api.py
    # respectively; the loader is metadata + visibility, not a
    # rewrite of the working wiring.
    from app import transport_loader

    transports_dir = REPO_ROOT / "transports"
    transport_schema = REPO_ROOT / "schema" / "transport.schema.json"
    transports = transport_loader.discover(transports_dir, schema_path=transport_schema)
    for terr in transports.errors:
        logger.warning("transport loader: %s, %s", terr.transport_id, terr.message)
    app.config["TRANSPORT_REGISTRY"] = transports
    app.config["DEVICE_DATA_ROOT"] = device_data_root
    app.config["DEVICE_SCHEMA_PATH"] = device_schema
    app.config["DISCOVERY_CACHE"] = discovery_cache
    app.config["PAGE_STORE"] = page_store
    # Legacy standalone canvas store (issue #60). Canvases are now Page(
    # layout_kind="canvas") in the PageStore; this only survives to read old
    # data + serve /compose/canvas until the parallel routes retire. Migrate
    # any existing canvas docs into the PageStore once, non-destructively.
    from app.state.panel_store import CanvasStore

    panel_store = CanvasStore(data_root / "core" / "panels.json")
    app.config["PANEL_STORE"] = panel_store
    migrated = migrate_canvases_to_pages(panel_store, page_store)
    if migrated:
        logger.info("migrated %d legacy canvas(es) into the page store", migrated)

    # Deleting a page must also drop any same-id legacy canvas doc: the
    # migration above runs on every startup and re-creates any canvas whose
    # page id is free, so without this a deleted canvas-born dashboard
    # resurrects on the next restart (every update, in practice). Nothing
    # writes canvases anymore (the panels routes save straight to the
    # PageStore), so the doc is purely migration fuel at this point.
    def _drop_legacy_canvas(page_id: str) -> None:
        panel_store.delete(page_id)

    page_store.add_delete_listener(_drop_legacy_canvas)
    app.config["SCHEDULE_STORE"] = schedule_store
    app.config["ROTATION_STORE"] = rotation_store
    # Rooms (#90). Configuration only: the store holds which feed and
    # which panels a room uses, never a booking.
    app.config["ROOM_STORE"] = RoomStore(data_root / "core" / "rooms.json")
    app.config["DEVICE_ROTATION_STATE_STORE"] = device_rotation_state_store
    app.config["DECK_STORE"] = deck_store
    app.config["DECK_NAV_STORE"] = deck_nav_store
    app.config["ALBUM_STORE"] = album_store
    app.config["COLLECTION_RESYNC_STORE"] = collection_resync_store
    app.config["USER_THEMES_STORE"] = user_themes_store
    app.config["COMMUNITY_THEMES_STORE"] = community_themes_store
    app.config["EVENT_LOG"] = event_log
    # Local-only daily counters behind /stats. The event log is capped,
    # so anything spanning months has to be aggregated as it happens;
    # the recorder listens to the log rather than instrumenting the push
    # path, so every event type is counted from one place. Nothing here
    # leaves the instance (app/state/stats_store.py).
    from app.state.stats_store import StatsStore
    from app.stats_recorder import StatsRecorder

    stats_store = StatsStore(data_root / "core" / "stats.db")
    stats_recorder = StatsRecorder(stats_store)
    event_log.add_listener(stats_recorder.on_event)
    app.config["STATS_STORE"] = stats_store
    app.config["STATS_RECORDER"] = stats_recorder
    # Smart-sync per-device telemetry (issue #10). Persisted under
    # data/core/device_telemetry.json. Step 1 only tracks heartbeats +
    # computes predictions; the scheduler hook that acts on them is
    # step 2 of the same feature.
    from app.state.battery_history import BatteryHistory
    from app.state.device_telemetry import TelemetryStore

    app.config["DEVICE_TELEMETRY"] = TelemetryStore(data_root / "core" / "device_telemetry.json")
    # Per-device battery history: one row per heartbeat with a
    # battery_pct field. Drives the device_battery widget's
    # "days-to-empty" projection and the /devices/battery admin page.
    app.config["BATTERY_HISTORY"] = BatteryHistory(data_root / "core" / "battery_history.db")
    # Pending OTA descriptors, staged per device and handed out on /status to
    # devices that advertise a compatible OTA schema (issue #121).
    from app.state.ota_release import OtaReleaseStore
    from app.state.ota_staging import OtaStagingStore

    app.config["OTA_STAGING"] = OtaStagingStore(data_root / "core" / "ota_pending.json")
    # Per-kind OTA releases (manual promote + canary), consulted after the
    # per-device staging override when a device asks for a frame/status.
    app.config["OTA_RELEASE"] = OtaReleaseStore(data_root / "core" / "ota_releases.json")
    # Last-known per-device facts (fw_version, OTA capability). Survives
    # restarts so the Firmware page doesn't misreport a sleeping device as
    # USB-only until its next heartbeat.
    from app.state.device_facts import DeviceFactsStore

    app.config["DEVICE_FACTS"] = DeviceFactsStore(data_root / "core" / "device_facts.json")
    # Device log upload: per-device collection window, last failure report
    # and the uploaded batches (data/core/device_logs/<id>/).
    from app.state.device_logs import DeviceLogStore

    app.config["DEVICE_LOGS"] = DeviceLogStore(data_root / "core")
    # Seed the in-memory status cache with the persisted overlay
    # capability so a patch-capable panel keeps getting patch reconciles
    # (not full-repaint fallbacks) between a server restart and its next
    # heartbeat. The sticky carry-forward in record_status_heartbeat then
    # preserves the seed through beats that omit the capability.
    for _dev_id, _fact in app.config["DEVICE_FACTS"].all().items():
        _seed = {k: _fact[k] for k in ("overlay", "proto") if isinstance(_fact.get(k), dict)}
        if _seed and _dev_id not in status_cache:
            status_cache[_dev_id] = _seed
    # Seed the last heartbeat itself (battery, signal, environment, with
    # its original received_at) so the status strip, the Devices card
    # tiles and per-device widget fetches show the last known readings
    # right after a restart instead of nothing until the next heartbeat.
    from app.state.device_status_snapshot import DeviceStatusSnapshotStore

    app.config["DEVICE_STATUS_SNAPSHOT"] = DeviceStatusSnapshotStore(
        data_root / "core" / "device_status.json"
    )
    for _dev_id, _snap in app.config["DEVICE_STATUS_SNAPSHOT"].all().items():
        status_cache.setdefault(_dev_id, {}).update(_snap)
    app.config["PREVIEW_CACHE"] = {}
    app.config["RENDERS_DIR"] = renders_dir
    app.config["DEVICE_STATUS"] = status_cache
    app.config["DATA_ROOT"] = data_root
    app.config["PLUGINS_DIR"] = plugins_dir

    # Audit-only community widget marketplace. Browse / install /
    # uninstall via Settings → Widgets → Browse. Index URL is a
    # settings switch so a user can fork the catalog or empty the
    # field to disable Browse entirely. See app/marketplace.py for
    # the trust model + sequencing notes.
    from app.marketplace import IndexUrlProvider as _IndexUrlProvider
    from app.marketplace import Marketplace as _Marketplace

    # Settings-backed callable. Falls back to the catalog default
    # when the user hasn't customised the URL (settings_store returns
    # only stored keys, defaults are resolved by the consumer per the
    # convention in app/push.py). The literal here MUST stay in sync
    # with the ``marketplace_index_url`` field in field_defs.py.
    _MARKETPLACE_INDEX_DEFAULT = (
        "https://raw.githubusercontent.com/dmellok/tesserae-widgets/main/widgets.json"
    )

    class _SettingsIndexUrlProvider(_IndexUrlProvider):
        def __call__(self) -> str:
            app_settings = settings.get_section("app") or {}
            url = app_settings.get("marketplace_index_url", _MARKETPLACE_INDEX_DEFAULT)
            return str(url) if isinstance(url, str) else ""

    app.config["MARKETPLACE"] = _Marketplace(
        # Install / uninstall writes go to the persistent dir so they
        # survive Docker / HA image upgrades.
        plugins_dir=user_plugins_dir,
        # Read-only image layer; checked on install so a marketplace
        # entry can't clash with a bundled widget folder name.
        bundled_plugins_dir=plugins_dir,
        # Plugin data dirs stay under data/plugins/<id>/ where they
        # already are; only the widget CODE moved to data/marketplace/.
        plugin_data_root=plugin_data_root,
        state_path=data_root / "core" / "marketplace.json",
        schema_path=plugin_schema,
        index_schema_path=REPO_ROOT / "schema" / "marketplace.schema.json",
        index_url_provider=_SettingsIndexUrlProvider(),
        # Community themes land alongside user-themes, next to the
        # community-themes store reading from the same path.
        themes_dir=community_themes_store.root,
    )
    # Self-update + backup live under Settings → System. Both are no-ops
    # under --dev (the reloader handles restarts there) and gated behind
    # admin auth.
    from app.updater import Updater as _Updater

    app.config["UPDATER"] = _Updater(REPO_ROOT, data_root)

    is_watcher = _is_reloader_watcher(dev) and not testing
    if is_watcher:
        logger.info("dev reloader parent: skipping MQTT/scheduler init (child process owns those)")

    # Long-running Chromium owned by a dedicated thread. The pool is
    # *created* unconditionally but only *started* when something calls
    # .render() on it, see ``_current_browser_pool`` in transport_wiring
    # for the App-settings toggle that gates routing. Tests + the dev
    # reloader parent skip it; the cold per-render path still works.
    from app.renderer import BrowserPool as _BrowserPool

    if testing or is_watcher:
        app.config["BROWSER_POOL"] = None
    else:
        _browser_pool = _BrowserPool()
        app.config["BROWSER_POOL"] = _browser_pool
        # Shut Chromium down cleanly on Python exit so the worker thread,
        # child Chromium process, and the playwright event loop unwind in
        # order. atexit fires for waitress + the dev reloader child alike.
        _stop_at_exit(_browser_pool.stop)

    # Physical button service. Built before the first rebuild_transport():
    # that call starts HA discovery, whose hooks capture BUTTON_SERVICE for
    # the per-display Input event entity, and built after it the entity
    # stayed unpublished until the next settings save. The push manager
    # is a getter, so PUSH_MANAGER needn't exist yet: button-driven page
    # changes still push synchronously once it does. The REST /frame +
    # /status handlers pull the service from app.config on every
    # button-carrying wake.
    from app.button_service import ButtonService

    app.config["BUTTON_SERVICE"] = ButtonService(
        rotation_store=rotation_store,
        state_store=device_rotation_state_store,
        settings_store=settings,
        page_store=page_store,
        # Getter so a transport rebuild (which swaps PUSH_MANAGER)
        # doesn't leave the service holding a stale reference.
        push_manager=lambda: app.config.get("PUSH_MANAGER"),
        # Feeds the History page: every button press writes a row so
        # dedup / unmapped / webhook / noop events are visible next to
        # the push rows PushManager already emits.
        event_log=event_log,
        # Decks: when a device is bound to a deck, a graph-link button / touch
        # navigates the deck (promoting a pre-warmed frame). ``devices`` is used
        # only to normalise a touch point against a deck's zones.
        deck_store=deck_store,
        deck_nav_store=deck_nav_store,
        devices=devices,
        # Sticky heartbeat capabilities (overlay schema) so the post-HA
        # reconcile can pick patch delivery over a full re-push.
        device_status=lambda: app.config.get("DEVICE_STATUS") or {},
        # Same Settings -> App -> Timezone the scheduler places its anchors
        # in, so a hold that expires "at the anchor" agrees with the tick.
        # Resolved lazily: the resolver is registered further down.
        timezone_provider=lambda: _resolve_app_timezone(app),
        # The scheduler's live step (conditions, priority order), read at each
        # press; the scheduler is built further down, so look it up lazily.
        live_step=lambda rotation: (
            sched.live_step_index(rotation)
            if (sched := app.config.get("SCHEDULER")) is not None
            else None
        ),
        step_ok=lambda rotation, index: (
            sched.step_conditions_pass(rotation, index)
            if (sched := app.config.get("SCHEDULER")) is not None
            else True
        ),
    )

    # Transport + push manager are (re)built from current broker settings.
    # Holding the rebuilder in app.config lets settings_routes call it on a
    # broker change without restarting the process. Device subscriptions
    # are re-issued on every rebuild because the transport instance changes.
    def rebuild_transport() -> None:
        _rebuild_transport(
            app,
            settings,
            renderers,
            devices,
            status_cache,
            discovery_cache,
            page_store,
            event_log,
            renders_dir,
            testing=testing,
            dev=dev,
        )

    app.config["REBUILD_TRANSPORT"] = rebuild_transport
    if not is_watcher:
        rebuild_transport()

    # A dashboard's "Device wake-up interval" is retired (#629): the interval
    # is set on the display only. Carry what dashboards had asked for onto
    # the displays once, so that none starts waking more often than it did.
    # After the transport is up, because the rule reads which dashboard is on
    # each display's glass (the push manager) and saving a display's config
    # delivers it. A no-op on every start after the first.
    if not is_watcher:
        from app import wake_interval_migration

        try:
            wake_interval_migration.run(app)
        except Exception:
            logger.exception("wake interval migration failed; no display was changed by it")

    # Docker bridge networking gives us an internal IP that LAN
    # clients can't reach. If TESSERAE_HOST_IP isn't set and the
    # auto-detected IP looks like a Docker bridge, panels will see
    # broken MQTT broker URLs AND broken render-frame URLs (both
    # flow through detect_local_ip). Log a loud warning at startup
    # so anyone reading `docker compose logs` sees it before
    # spending time debugging.
    from app.network import docker_bridge_ip_warning

    if docker_bridge_ip_warning() and not testing:
        logger.warning(
            "%s",
            "Docker bridge IP detected and TESSERAE_HOST_IP is not set. "
            "Panels won't be able to reach the broker or fetch render frames. "
            "Set TESSERAE_HOST_IP=<your-host-lan-ip> in docker-compose.yml "
            "or use network_mode: host. See "
            "https://dmellok.github.io/tesserae/install/docker/",
        )

    # The Scheduler doesn't hold a static PushManager reference because
    # rebuild_transport replaces it on broker setting changes. The factory
    # resolves from app.config at fire-time so the scheduler always sees
    # the current instance.
    def _resolve_timezone() -> tzinfo | None:
        # Read at every tick so a settings change picks up without
        # restarting the scheduler thread. 'system' (or empty) means
        # host-local; anything else is parsed as an IANA name.
        raw = str(settings.get_section("app").get("timezone") or "system").strip()
        if not raw or raw.lower() == "system":
            return None
        try:
            return ZoneInfo(raw)
        except ZoneInfoNotFoundError:
            logger.warning("settings.app.timezone=%r is not a known IANA zone", raw)
            return None

    # Shared with HA discovery (quiet-hours evaluation) so both read the
    # same Settings → App → Timezone value.
    app.config["RESOLVE_TIMEZONE"] = _resolve_timezone

    def _device_ids_for_page(page_id: str) -> list[str]:
        page = page_store.get(page_id)
        return list(page.device_ids) if page else []

    # v0.48 conditional schedules / rotations: the evaluator's HA cache
    # is refreshed by the scheduler on every tick via ``ha_get_states``.
    # ``ha_core`` is loaded as a plugin; reaching it via the registry
    # keeps the host loosely coupled (ha_core can be uninstalled and
    # the evaluator just degrades to "all conditions fail-open" with
    # an empty cache).
    def _ha_get_states() -> list[dict[str, Any]]:
        plugin = plugins.get("ha_core")
        if plugin is None or plugin.server_module is None:
            return []
        # ha_core.server reads its base_url / token via ``current_app``,
        # which only resolves inside a Flask request OR an active app
        # context. The scheduler tick runs in a background thread, so
        # without this push every refresh raises "Working outside of
        # application context", the closure swallows it, returns [],
        # and refresh_ha_states wipes the cache. That's the v0.51.x
        # "every condition fails open in prod but Test conditions
        # works fine" bug.
        try:
            with app.app_context():
                return list(plugin.server_module.get_states())
        except Exception:
            return []

    def _resolve_location() -> tuple[Any, Any]:
        app_section = settings.get_section("app") or {}
        return app_section.get("latitude"), app_section.get("longitude")

    from app.scheduler_conditions import ConditionEvaluator

    condition_evaluator = ConditionEvaluator(
        ha_get_states=_ha_get_states,
        timezone_provider=_resolve_timezone,
        location_provider=_resolve_location,
    )
    app.config["CONDITION_EVALUATOR"] = condition_evaluator

    def _listen_ha_states(stop: Any) -> None:
        retry_delay = 30.0
        connected = False

        def snapshot(states: list[dict[str, Any]]) -> None:
            nonlocal retry_delay, connected
            retry_delay = 30.0
            connected = True
            condition_evaluator.receive_ha_snapshot(states)
            scheduler.conditions_changed()

        while not stop.is_set():
            plugin = app.config["PLUGIN_REGISTRY"].get("ha_core")
            module = plugin.server_module if plugin else None
            watch = getattr(module, "watch_state_changes", None)
            delay = 30.0
            connected = False
            try:
                with app.app_context():
                    if (
                        scheduler.has_ha_lineup_conditions()
                        and module is not None
                        and callable(watch)
                        and module.is_configured()
                    ):
                        cooldown = module.auth_retry_after()
                        if cooldown > 0:
                            # Check for edited credentials/lineups without another login or warning.
                            stop.wait(min(30.0, cooldown))
                            continue
                        watch(
                            stop,
                            snapshot,
                            scheduler.on_ha_state_changed,
                            is_needed=scheduler.has_ha_lineup_conditions,
                        )
            except Exception as err:
                logger.warning("HA state events disconnected (%s); retrying", type(err).__name__)
                delay = retry_delay
                retry_delay = min(retry_delay * 2, 300.0)
            finally:
                # Only a session that got as far as its snapshot was feeding
                # the cache. A connection that never came up (a proxy that
                # does not forward WebSockets, say) must not mark the states
                # REST polling is still reading as stale on every retry.
                if connected:
                    condition_evaluator.ha_stream_disconnected()
                    scheduler.conditions_changed()
            stop.wait(delay)

    scheduler = Scheduler(
        store=schedule_store,
        rotation_store=rotation_store,
        rotation_state_store=device_rotation_state_store,
        deck_store=deck_store,
        deck_nav_store=deck_nav_store,
        page_store=page_store,
        plugin_registry=lambda: app.config["PLUGIN_REGISTRY"],
        push_manager=lambda: app.config["PUSH_MANAGER"],
        event_log=event_log,
        timezone_provider=_resolve_timezone,
        page_exists=lambda page_id: page_store.get(page_id) is not None,
        device_ids_for_page=_device_ids_for_page,
        device_telemetry=app.config["DEVICE_TELEMETRY"],
        condition_evaluator=condition_evaluator,
        ha_state_listener=_listen_ha_states,
        paused_provider=lambda: bool(settings.get_section("app").get("automation_paused")),
    )
    app.config["SCHEDULER"] = scheduler
    from app.data_change_refresh import DataChangeRefreshCoordinator

    def _refresh_data_change_pages(page_ids: set[str]) -> None:
        scheduler.refresh_pages_for_update(page_ids, source="data_change")

    data_change_coordinator = DataChangeRefreshCoordinator(
        page_store=page_store,
        plugin_registry=lambda: app.config["PLUGIN_REGISTRY"],
        refresh_pages=_refresh_data_change_pages,
    )
    app.config["DATA_CHANGE_COORDINATOR"] = data_change_coordinator
    from app import heartbeat

    app.after_request(heartbeat.record_view)
    if not testing and not is_watcher:
        scheduler.start()
        heartbeat.start(app)

    plugin_loader.register_routes(app, plugins, gate=False)
    # Marketplace mounts at /plugins/browse, AFTER plugin_loader's
    # blueprint so the static path wins over plugin_loader's
    # /<plugin_id>/<asset> parametric route by Flask's specificity
    # rules. Both blueprints share the /plugins prefix; their names
    # ('plugins' vs 'marketplace') keep them distinct.
    from app import marketplace_routes

    marketplace_routes.register(app)
    # Template marketplace (switch-gated inside the blueprints): the Share
    # flow on canvas pages and the hosted-catalog browse/install proxy.
    from app import bundle_routes, template_market_routes, template_share_routes

    app.register_blueprint(template_share_routes.bp)
    app.register_blueprint(bundle_routes.bp)
    app.register_blueprint(template_market_routes.bp)
    app.register_blueprint(composer.bp)
    from app import panels_routes

    panels_routes.register(app)
    settings_routes.register(app)
    from app import condition_routes

    condition_routes.register(app)
    schedule_routes.register(app)
    from app import rotation_routes

    rotation_routes.register(app)
    from app import deck_routes

    deck_routes.register(app)
    send_routes.register(app)
    history_routes.register(app)
    from app import gemini_images, image_server, kie_images, openai_images

    openai_images.bind_store(app.config.get("SETTINGS_STORE"))
    from app import renderer as _renderer

    _renderer.bind_settings(app.config.get("SETTINGS_STORE"))
    image_server.bind_store(app.config.get("SETTINGS_STORE"))
    gemini_images.bind_store(app.config.get("SETTINGS_STORE"))
    kie_images.bind_store(
        app.config.get("SETTINGS_STORE"), Path(app.config["DATA_ROOT"]) / "artwork" / "kie_tasks"
    )
    artwork_routes.register(app)
    artwork.host_configure(
        ledger=genai.Ledger(Path(app.config["DATA_ROOT"]) / "artwork"),
        ceilings=lambda: genai.ceilings(app.config.get("SETTINGS_STORE")),
    )
    commons.configure(
        Path(app.config["DATA_ROOT"]) / "commons",
        contact=lambda: str(genai.settings(app.config.get("SETTINGS_STORE")).get("contact") or ""),
        version=str(app.config.get("APP_VERSION") or ""),
    )
    device_battery_routes.register(app)
    stats_routes.register(app)
    events_routes.register(app)
    logs_routes.register(app)
    touch_monitor_routes.register(app)
    native_routes.register(app)
    if not testing and not is_watcher:
        native_routes.start_timetable(app)
    page_routes.register(app)
    onboarding.register(app)
    themes_routes.register(app)
    webhook_routes.register(app)
    from app import agent_activity, agent_page, jobs, mcp_api, whats_new

    # The activity bus must exist before mcp_api narrates its first call.
    agent_activity.register(app)
    agent_page.register(app)
    whats_new.register(app)
    jobs.register(app)
    mcp_api.register(app)
    trmnl_api.register(app)
    bloomin8_api.register(app)
    # New REST transport: per-device bearer-token HTTP endpoints under
    # /api/v1/device/*. Lives alongside MQTT (both transports active at
    # the same time); will become the new default for first-time
    # installs once Phase 2 lands. See notes/rest-transport-design.md.
    from app import rest_api
    from app.state.pairing_store import PairingStore

    app.config["PAIRING_STORE"] = PairingStore()
    # Rate limiter shielding /api/v1/device/register from pairing-code
    # brute force. 10 failed attempts per IP per 60s window; successful
    # registrations release the bucket (an attacker has to BURN codes,
    # not guess them). In-memory only; a restart wipes counters, which
    # is acceptable given the short window.
    from app.state.rate_limiter import RateLimiter

    app.config["REGISTER_RATE_LIMITER"] = RateLimiter(max_attempts=10, window_s=60)
    # The same per-caller limit for the companion's pairing endpoint, in a
    # bucket of its own so a phone's typo doesn't hold up a display.
    app.config["COMPANION_PAIR_RATE_LIMITER"] = RateLimiter(max_attempts=10, window_s=60)
    # Wrong codes from all callers together, device and companion alike.
    # The per-caller limits key on an address a LAN caller can make up;
    # this one doesn't look at the address. See app/pairing_guard.py.
    from app import pairing_guard

    app.config["PAIRING_GUESS_LIMITER"] = RateLimiter(
        max_attempts=pairing_guard.GUESS_BUDGET, window_s=pairing_guard.GUESS_WINDOW_S
    )
    rest_api.register(app)

    # Companion API: a separately versioned, stable adapter under
    # /api/app/v1 for community-built client apps (the iOS companion,
    # discussion #147). A different trust boundary from the firmware
    # device API, so it gets its own pairing-code purpose (a firmware
    # code can't mint a companion token) and its own credential registry
    # (scoped, revocable per-client bearer tokens, hashed at rest).
    from app import companion_api
    from app.companion_jobs import CompanionJobs
    from app.state.companion_token_store import CompanionTokenStore
    from app.state.idempotency_store import IdempotencyStore
    from app.state.job_store import JobStore
    from app.state.personal_data_store import PersonalDataSnapshotStore

    app.config["COMPANION_PAIRING_STORE"] = PairingStore()
    # Personal-data bridge (#176): latest-only, expiring Reminders and Health
    # snapshots published by Companion. The store is separate from History
    # and explicitly excluded from backups.
    app.config["PERSONAL_DATA_STORE"] = PersonalDataSnapshotStore(
        data_root / "core" / "companion_personal_data.json"
    )
    app.config["COMPANION_TOKENS"] = CompanionTokenStore(
        data_root / "core" / "companion_tokens.json"
    )
    # Async write path: dashboard / image pushes run on a small worker pool
    # and are polled as jobs; the idempotency ledger dedupes Share / Shortcut
    # resubmits. Both records persist with a 24h retention (server-advertised
    # via the capability probe).
    companion_job_store = JobStore(data_root / "core" / "companion_jobs.json")
    app.config["JOB_STORE"] = companion_job_store
    app.config["IDEMPOTENCY_STORE"] = IdempotencyStore(
        data_root / "core" / "companion_idempotency.json"
    )
    companion_jobs = CompanionJobs(app, companion_job_store)
    app.config["COMPANION_JOBS"] = companion_jobs
    _stop_at_exit(companion_jobs.shutdown)
    _stop_at_exit(data_change_coordinator.stop)
    companion_api.register(app)

    if not testing:
        auth.install_gate(app, settings)
    # After the login gate, so a signed-out visitor to a disabled plugin's
    # page is sent to log in first.
    plugin_loader.install_disabled_gate(app, plugins)

    @app.before_request
    def _capture_http_port() -> None:
        """Stash the actual HTTP port the server is bound to so the
        base_url emitted in MQTT payloads matches reality (the user
        might have started us with `flask run --port 5050` instead of
        the default 8765). On first request, also refresh HA discovery
        configs so HA's stored URLs pick up the new port."""
        from flask import request

        # Inside HA Ingress, ``request.host`` is the HA host's address
        # (e.g. ``homeassistant.local:8123``), that's HA's port, not
        # Tesserae's. Capturing it would emit panel URLs pointing at
        # ``http://<lan-ip>:8123/renders/…`` which 404s at HA. Fall
        # back to TESSERAE_HTTP_PORT / the default instead.
        if request.headers.get("X-Ingress-Path"):
            return
        # Same shape under a Public URL override (0.49.4): the middleware
        # rewrites ``HTTP_HOST`` to the public host:port the browser
        # sees, which is the reverse proxy's HTTPS port (e.g. ``:8443``),
        # not the actual Flask bind port (still ``:8765``). Capturing
        # ``8443`` here would emit LAN render URLs as
        # ``http://<lan-ip>:8443/renders/…`` which devices (pi / esp32)
        # can't fetch, NPM is HTTPS-only on that port and returns 400.
        # Skip the capture entirely; bind-port discovery falls back to
        # TESSERAE_HTTP_PORT / the 8765 default the device side expects.
        settings_store = app.config.get("SETTINGS_STORE")
        if settings_store is not None:
            public_url = str(
                (settings_store.get_section("app") or {}).get("public_url") or ""
            ).strip()
            if public_url:
                return
        previous = app.config.get("DETECTED_HTTP_PORT")
        port = request.host.split(":", 1)[1] if ":" in request.host else None
        if not port or not port.isdigit():
            return
        port_n = int(port)
        if port_n == previous:
            return
        app.config["DETECTED_HTTP_PORT"] = port_n
        # HA's stored entity configs include image_url / configuration_url
        # which embed the URL, re-publish if discovery is running.
        ha: HomeAssistantDiscovery | None = app.config.get("HA_DISCOVERY")
        if ha is not None:
            try:
                ha.refresh_entity_configs()
            except Exception:
                logger.exception("refreshing HA configs after port capture")

    def _mcp_bridge_update(store: SettingsStore | None) -> dict[str, Any] | None:
        """The bridge status for the topbar badge, or None when nothing is owed.

        Cheap: one settings read, no network. Gated on the MCP switch so a
        stale record left behind by a since-disabled MCP surface can't keep
        nagging, and on ``update_available`` so a current, unknown, or ahead
        bridge renders nothing at all."""
        if store is None or not experiments.is_enabled("mcp"):
            return None
        try:
            status = _mcp_bridge.status(store)
        except Exception:
            return None
        return status if status["update_available"] else None

    app.jinja_env.globals["server_colour_presets"] = server_identity.presets_for_picker
    from app.option_conditions import option_layout as _option_layout
    from app.option_conditions import option_sections as _option_sections
    from app.option_conditions import option_visible as _option_visible

    app.jinja_env.globals["option_visible"] = _option_visible
    app.jinja_env.globals["option_sections"] = _option_sections
    app.jinja_env.globals["option_layout"] = _option_layout

    def _choice_image(src: Any) -> str:
        """A select choice's picture (``choices[].image``) as the browser
        should ask for it: a path on this server (``/plugins/<id>/static/...``)
        gets the URL prefix the request came through, so it still loads under
        Home Assistant's ingress; an http(s) URL stays as it is; anything
        else is no picture."""
        s = str(src or "").strip()
        if s.startswith(("https://", "http://")):
            return s
        if s.startswith("/") and not s.startswith("//"):
            return (request.script_root.rstrip("/") if has_request_context() else "") + s
        return ""

    app.jinja_env.globals["choice_image"] = _choice_image

    def _device_base_url() -> str:
        """The address a panel reaches this server on, for setup text that
        a person copies into a device. The browser's own host is wrong for
        that whenever the admin UI is reached through a proxy: under Home
        Assistant ingress it is HA's address and port, which the device
        would then call instead of Tesserae (#344). The frame URLs already
        use the detected LAN address and bind port, so setup text does too;
        the request host stays as the fallback until that is known."""
        fn = app.config.get("BASE_URL_FN")
        if fn is not None:
            try:
                base = str(fn() or "").rstrip("/")
            except Exception:
                base = ""
            if base:
                return base
        return f"{request.scheme}://{request.host}"

    app.jinja_env.globals["device_base_url"] = _device_base_url
    from app.display_color import register_preview_color

    register_preview_color(app)

    def _safe_onboarded(store: SettingsStore) -> bool:
        try:
            return bool(onboarding.is_onboarded(store))
        except Exception:
            return False

    @app.context_processor
    def _inject_nav_data() -> dict[str, Any]:
        """Make the list of admin-equipped plugins available to every
        template, the top-nav Plugins dropdown enumerates them. Also
        forwards the ``app`` settings section so per-toggle UI knobs
        (e.g. mobile-zoom lock) can render conditional snippets in the
        base template without each route having to pass them in.

        ``nav_batteries`` is the registered device instances that
        reported a battery_pct in their last heartbeat, sorted by
        worst-charge-first. Powers the topbar battery indicator + its
        per-device popover."""
        registry = app.config["PLUGIN_REGISTRY"]
        store = app.config.get("SETTINGS_STORE")
        app_settings: dict[str, Any] = {}
        if store is not None:
            try:
                app_settings = dict(store.get_section("app") or {})
            except Exception:
                app_settings = {}
        # Sign-in and first-run setup seen without a session: render the
        # bare shell. Nothing that enumerates devices, plugins, or the
        # installed version reaches the template, so the login page can't
        # leak them to whoever can reach the port. Skipping the collectors
        # also keeps the unauthenticated path cheap.
        time_cycle = clock_text.app_cycle()
        if auth.shell_locked():
            return {
                "shell_locked": True,
                "time_cycle": time_cycle,
                "show_online_prompt": False,
                "nav_admin_plugins": [],
                "nav_batteries": [],
                "nav_devices": [],
                "nav_discovered": [],
                "app_settings": app_settings,
                "server_identity": server_identity.resolve(app_settings),
                "marketplace_restart_pending": False,
                "community_discussions_url": "https://github.com/dmellok/tesserae/discussions",
                "community_discord_url": "https://discord.gg/6qmwkGhGR7",
                "community_sponsor_url": "https://github.com/sponsors/dmellok",
                "community_kofi_url": "https://ko-fi.com/dmellok",
                "update_status": None,
                "mcp_bridge_update": None,
                "nav_widget_updates": None,
                "agent_watch_enabled": False,
                "agent_editor_enabled": False,
                "whats_new": None,
            }
        # The wizard has its own choice. Never offer it twice, or to an install
        # already participating through the old firmware setting.
        show_online_prompt = False
        if (
            store is not None
            and (not has_request_context() or request.blueprint != "onboarding")
            and online.can_offer_online_features(app_settings)
            and not online.is_ephemeral()
        ):
            try:
                show_online_prompt = onboarding.is_onboarded(store)
            except Exception:
                show_online_prompt = False
        nav_devices = _collect_nav_devices(app)
        return {
            "shell_locked": False,
            "time_cycle": time_cycle,
            "show_online_prompt": show_online_prompt,
            "nav_admin_plugins": sorted(
                (p for p in registry.plugins.values() if p.has_admin),
                key=lambda p: p.name.lower(),
            ),
            "nav_batteries": _collect_battery_status(app),
            # Every device instance by name: Settings > Devices lists them in
            # the sidebar for quick switching.
            "nav_devices": nav_devices,
            # Heard-but-unregistered devices; lights the topbar chip that
            # links to the Devices tab with the register rows opened.
            "nav_discovered": _collect_discovered(app),
            "app_settings": app_settings,
            "server_identity": server_identity.resolve(app_settings),
            # Lights the topbar "Restart required" button when set by
            # the marketplace install/uninstall routes. Cleared on
            # the next process start (Updater.restart re-execs).
            "marketplace_restart_pending": bool(
                app.config.get("MARKETPLACE_RESTART_PENDING", False)
            ),
            # Community + support outbound URLs. Injected globally so
            # the footer, the onboarding "wrap up" step, and the
            # Settings -> About card can all reference the same links
            # without each route having to plumb them through its own
            # context. Update in one place if a URL changes.
            "community_discussions_url": "https://github.com/dmellok/tesserae/discussions",
            "community_discord_url": "https://discord.gg/6qmwkGhGR7",
            "community_sponsor_url": "https://github.com/sponsors/dmellok",
            "community_kofi_url": "https://ko-fi.com/dmellok",
            # Cached "update available" status for the topbar icon. Reads the
            # last background-refreshed result (never blocks the render); off
            # entirely when online features are disabled. See app/version_check.
            "update_status": _version_check.status(app),
            # The connected tesserae-mcp bridge, only when it is behind the
            # release this repo ships. Mirrors the Agent page's bridge row
            # in the topbar so an operator notices without opening that
            # page; None (no badge) whenever there is nothing to do.
            "mcp_bridge_update": _mcp_bridge_update(store),
            # Installed catalog widgets with a newer release in the index, for
            # the count on the sidebar's Widgets entry. Answers from the
            # marketplace's cached index and refreshes it in the background;
            # None when online features or the badge itself are off, or when
            # everything is current. See app/widget_updates.
            "nav_widget_updates": _widget_updates.status(app),
            # Whether the admin shell should watch for agent activity (the
            # follow toast). Needs the MCP surface on (so the poll never hits
            # a route that would 404) and an agent to have connected at least
            # once, so an install with no agent never polls.
            "agent_watch_enabled": agent_activity.watch_wanted(),
            # Whether the toast may offer to open the canvas editor. The MCP
            # surface and the editor are separately gated, so with the editor
            # off the toast narrates but doesn't link anywhere.
            "control_panels_enabled": native_routes.is_on(),
            "agent_editor_enabled": experiments.is_enabled("composer"),
            # The pictured list of what a new version brought, raised as a
            # dialog once after an update. None on every other request. See
            # app/whats_new.
            "whats_new": whats_new.template_context(
                whats_new.for_shell(
                    store,
                    str(app.config.get("APP_VERSION") or ""),
                    onboarded=store is not None and _safe_onboarded(store),
                ),
                str(app.config.get("APP_VERSION") or ""),
                display_count=len(nav_devices),
            ),
        }

    @app.get("/")
    def index() -> Response:
        # Leave first run and classic installs on their existing paths.
        if not onboarding.is_onboarded(settings):
            return redirect(url_for("onboarding.index"))
        return redirect(onboarding.home_url(settings))

    @app.get("/renders/<path:filename>")
    def renders(filename: str) -> Response:
        # Content-addressed artifacts each renderer writes. Pi and ESP32
        # clients fetch them here on every MQTT publish. The auth gate
        # restricts this route to loopback at the network level.
        if "/" in filename or filename.startswith("."):
            abort(404)
        # Thumbnail mode: ``?w=<width>`` returns a downscaled cached
        # variant. The admin's History / Events pages display each push
        # at ~160 px wide, but the source is a 1600x1200 panel render -
        # that decodes to ~7.7 MB per IMG element in Chromium's bitmap
        # cache. Leaving an admin tab open overnight with frequent
        # push events accumulated multi-GB tabs in the wild. Thumbnails
        # cap each IMG at ~0.4 MB decoded.
        thumb_w = request.args.get("w", type=int)
        resp: Response
        if thumb_w and 16 <= thumb_w <= 800:
            response_or_none = _serve_render_thumbnail(renders_dir, filename, thumb_w)
            if response_or_none is not None:
                resp = response_or_none
            else:
                resp = send_from_directory(renders_dir, filename)
        else:
            resp = send_from_directory(renders_dir, filename)
        # CORS for browser-based callers (the device emulator at
        # emulator.tesserae.ink in particular). The image is already
        # fetchable from any origin via <img src> — no new data is
        # exposed — but without CORS headers the browser taints any
        # <canvas> the image is drawn into, blocking the per-pixel
        # palette quantization preview the emulator wants for
        # accurate Spectra 6 / mono / 4-grey simulation. Allow * is
        # safe here because the route already has no auth gate (the
        # auth.py LAN-bypass list lets any private-network client
        # reach it, same as a real device fetching MQTT-published
        # frame URLs).
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    @app.get("/page-fonts/<slug>/<name>")
    def page_font_file(slug: str, name: str) -> Response:
        """A cached webfont face (app/font_cache.py). Fetched over loopback by
        the renderer while composing a page, and by the editor preview. Slug and
        name are validated against the cache's own charsets; anything else 404s."""
        from app import font_cache as _fc

        if not _fc._FILE_RE.match(name) or name.startswith(".") or name.endswith(".json"):
            abort(404)
        try:
            directory = _fc.font_dir(data_root, slug)
        except _fc.FontCacheError:
            abort(404)
        if not (directory / name).is_file():
            abort(404)
        resp: Response = send_from_directory(directory, name)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.get("/page-assets/<page_id>/<name>")
    def page_asset(page_id: str, name: str) -> Response:
        # A dashboard's cached images (issue: per-dashboard asset catalog).
        # The headless renderer fetches these over loopback while composing a
        # canvas; the editor preview fetches them from an authed session. Both
        # bypass the auth gate via _LOOPBACK_PATHS. Names are content-addressed
        # (``<sha>.<ext>``); reject anything with a path separator or leading dot.
        from app import page_assets as _pa

        if "/" in name or name.startswith(".") or "/" in page_id or ".." in page_id:
            abort(404)
        try:
            directory = _pa.assets_dir(data_root, page_id)
        except _pa.AssetError:
            abort(404)
        if not (directory / name).is_file():
            abort(404)
        resp: Response = send_from_directory(directory, name)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    # Device ID validation mirrors device_service so a 404 reflects an
    # unknown device rather than a path-traversal attempt.
    from app.device_service import DEVICE_ID_RE as _DEVICE_ID_RE
    from app.device_service import awake_poll_interval_s as _awake_poll_interval_s

    @app.get("/preview/<device_id>.png")
    def preview_png(device_id: str) -> Response:
        """Stable per-device alias for the most-recent composition PNG.

        Unlike ``/renders/<digest>.png`` (where the URL changes every push
        because it's content-addressed), this URL stays the same as long
        as the device exists, drop it into Home Assistant's `generic`
        camera, a Grafana panel, or any wallboard and you get a
        self-updating preview without subscribing to MQTT.

        Always serves the composition PNG (what Playwright wrote before
        the per-renderer transform), so it stays viewable even when the
        device's actual artifact is a packed binary buffer (pi_bin,
        esp32_bin). Reachable from any private-network client; the
        ``/preview/`` prefix is on the LAN-bypass list in auth.py."""
        if not _DEVICE_ID_RE.match(device_id):
            abort(404)
        push_mgr = app.config.get("PUSH_MANAGER")
        if push_mgr is None:
            abort(503)
        # A patch divert holds the live slot at its anchor while the
        # freshest accepted render sits parked for delivery (#271). The
        # preview should show what History shows -- the newest content --
        # not the anchor the device is converging away from.
        held_fn = getattr(push_mgr, "held_render_for", None)
        latest = held_fn(device_id) if callable(held_fn) else None
        if not latest:
            latest = push_mgr.latest_render_for(device_id)
        if not latest:
            # No render yet for this device, return 404 rather than a
            # placeholder so HA's camera entity shows "unavailable",
            # which matches reality.
            abort(404)
        comp_digest = latest.get("composition_digest")
        if not isinstance(comp_digest, str) or not comp_digest:
            # Pre-0.8.6 entries don't carry the composition digest. They
            # get refreshed on the next push; until then, fall back to
            # the per-renderer artifact, which is at least the right
            # bytes even if not a .png on packed-binary devices.
            comp_digest = latest.get("digest")
            ext = latest.get("ext", "png")
            if not comp_digest:
                abort(404)
            resp = send_from_directory(renders_dir, f"{comp_digest}.{ext}")
        else:
            resp = send_from_directory(renders_dir, f"{comp_digest}.png")
        # The URL is stable but the bytes change every push, make sure
        # HA / browsers refetch instead of serving a cached frame.
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        # CORS for browser-based callers; see /renders/ route above for
        # the same reasoning. The image is already fetchable from any
        # origin; the header just unlocks canvas pixel access for the
        # emulator's palette-quantization preview.
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    @app.get("/mirror/<device_id>")
    def mirror(device_id: str) -> Response:
        """Browser-friendly mirror page that embeds ``/preview/<id>.png``
        with auto-refresh. Useful for old tablets, jailbroken Kindles,
        or any device that can run a browser but can't speak MQTT or the
        ``/api/v1/device`` REST surface, point Safari / a kiosk app at
        ``/mirror/<id>`` and the panel content keeps refreshing on its
        own.

        Equivalent in spirit to TRMNL's ``/mirror`` endpoint; we
        delegate the actual frame serving to ``/preview/<id>.png`` so
        there's one source-of-truth for "latest composition PNG".

        Query params:

        * ``refresh=N`` (seconds) overrides the auto-refresh cadence.
          Defaults to the device's ``sleep_interval_s`` config when
          set, then 60s. Clamped to ``[5, 86400]``.
        * ``rotate=N`` (degrees: 0, 90, 180, 270) applies a CSS
          rotation client-side, so an iPad mounted sideways shows the
          panel content the right way up. Defaults to 0.

        Same LAN-bypass auth as ``/preview/``."""
        if not _DEVICE_ID_RE.match(device_id):
            abort(404)
        devices = app.config["DEVICE_REGISTRY"]
        device = devices.get(device_id)
        if device is None:
            abort(404)

        # Default refresh: the same priority chain ``_configured_poll_s``
        # uses in ``app/rest_api.py``, settings-store device override →
        # kind's config_schema default → 60s fallback. We can't import
        # ``_configured_poll_s`` directly because it lives behind a
        # blueprint ``current_app`` lookup pattern, the inline duplication
        # is cheap and keeps the mirror endpoint independent.
        #
        # Deliberately the configured interval, not the projection-aware
        # ``_next_poll_s``: this is a browser tab on mains power, so a
        # steady grid beats chasing content changes.
        default_refresh = 60
        settings_store = app.config.get("SETTINGS_STORE")
        if settings_store is not None:
            devices_section = settings_store.get_section("devices") or {}
            stored = devices_section.get(device.id) if isinstance(devices_section, dict) else None
            awake_poll_s = _awake_poll_interval_s(stored)
            if awake_poll_s is not None:
                default_refresh = awake_poll_s
            elif isinstance(stored, dict) and isinstance(stored.get("sleep_interval_s"), int):
                default_refresh = int(stored["sleep_interval_s"])
            else:
                schema = device.config_schema or {}
                spec = schema.get("sleep_interval_s") if isinstance(schema, dict) else None
                if isinstance(spec, dict) and isinstance(spec.get("default"), int):
                    default_refresh = int(spec["default"])

        try:
            refresh = int(request.args.get("refresh") or default_refresh)
        except ValueError:
            refresh = default_refresh
        # Clamp: 5s minimum prevents accidental DoS via ``?refresh=1``,
        # 24h maximum is a sensible upper bound; if you want longer
        # you don't really need auto-refresh.
        refresh = max(5, min(refresh, 86400))

        try:
            rotate = int(request.args.get("rotate") or 0)
        except ValueError:
            rotate = 0
        if rotate not in (0, 90, 180, 270):
            rotate = 0

        # Cache-bust the image URL so iOS Safari (which sometimes ignores
        # Cache-Control: no-store) re-fetches on each page reload. The
        # timestamp is fresh on every page-load, which is what we want.
        import time as _time

        ts = int(_time.time())
        # ``request.script_root`` carries the ingress prefix (Home Assistant
        # serves the app under ``/api/hassio_ingress/<token>``), so the image
        # resolves there too instead of the server root.
        img_src = f"{request.script_root.rstrip('/')}/preview/{device_id}.png?_={ts}"

        # Inline template; no Jinja partial needed for ~25 lines of HTML.
        # The rotation transforms a square viewport, so the parent has to
        # account for the dimensions swap (90/270 turn the box on its
        # side). object-fit:contain handles aspect-ratio preservation.
        rotate_css = ""
        if rotate in (90, 270):
            # Swap width/height so the rotated image fills the viewport.
            rotate_css = (
                f"img {{ width:100vh; height:100vw; "
                f"transform:translate(-50%,-50%) rotate({rotate}deg); "
                f"position:absolute; top:50%; left:50%; }}"
            )
        elif rotate == 180:
            rotate_css = "img { transform: rotate(180deg); }"

        device_name = escape(device.name or device.id)
        img_src = escape(img_src)
        html = (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head>\n"
            f'<meta http-equiv="refresh" content="{refresh}">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
            f"<title>{device_name} · Tesserae mirror</title>\n"
            "<style>\n"
            "html, body { margin:0; padding:0; height:100%; background:#000; overflow:hidden; }\n"
            "img { display:block; width:100vw; height:100vh; object-fit:contain; }\n"
            f"{rotate_css}\n"
            "</style>\n"
            "</head>\n"
            "<body>\n"
            f'<img src="{img_src}" alt="{device_name}">\n'
            "</body>\n"
            "</html>\n"
        )
        resp = Response(html, mimetype="text/html; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    @app.get("/healthz")
    def healthz() -> tuple[str, int]:
        return "ok", 200

    return app
