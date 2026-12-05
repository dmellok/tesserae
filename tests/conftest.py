"""Shared pytest fixtures.

Two jobs:

1. Keep the suite offline. An autouse guard wraps ``urllib.request.urlopen`` and
   refuses any request whose URL targets ``api.tesserae.ink`` (raising, which the
   app's best-effort egress helpers swallow into a no-op). This blocks the
   firmware check, the widget-install report, the install-count fetch, and the
   heartbeat in one place, and automatically covers any future egress that goes
   through urllib, so no per-function stub list has to be maintained. Modules
   that exercise the real fetch path against a mocked transport
   (``test_online.py``, ``test_firmware_check.py``) monkeypatch ``urlopen``
   themselves, which transparently overrides this guard for their scope. Real
   requests to any other host pass straight through.

2. Provide the reserved-prefix synthetic install UUID (see
   ``make_test_install_uuid``) so any test traffic that *does* reach the API can
   be culled by the API-side job (``DELETE ... WHERE install_uuid LIKE
   '7e57c0de-%'``). Real v4 UUIDs are random, so a real install can't collide
   with this fixed first group.
"""

from __future__ import annotations

import urllib.request
import uuid
from typing import Any
from unittest.mock import patch

import pytest

# Reserved first group ("testcode") on every synthetic install UUID, kept in one
# place so it stays in lockstep with the API cull job's LIKE pattern.
TEST_INSTALL_PREFIX = "7e57c0de"

# Captured once, before any patching, so the guard can delegate non-API traffic
# to the genuine implementation without recursing through its own patch.
_REAL_URLOPEN = urllib.request.urlopen


def make_test_install_uuid() -> str:
    """A v4-shaped install UUID whose first group is the reserved test marker,
    e.g. ``7e57c0de-1a2b-4c3d-8e4f-0123456789ab``. The rest stays random so
    dedup behaves like a real install."""
    return TEST_INSTALL_PREFIX + str(uuid.uuid4())[8:]


@pytest.fixture
def test_install_uuid() -> object:
    """Factory returning fresh reserved-prefix synthetic install UUIDs. Reuse
    one per simulated install; make a new one per install."""
    return make_test_install_uuid


def _guarded_urlopen(req: Any, *args: Any, **kwargs: Any) -> Any:
    url = getattr(req, "full_url", None) or (req if isinstance(req, str) else "")
    if "api.tesserae.ink" in str(url):
        raise RuntimeError("blocked a live api.tesserae.ink call during tests; mock the transport")
    return _REAL_URLOPEN(req, *args, **kwargs)


@pytest.fixture(autouse=True)
def _fresh_kie_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import kie_images

    monkeypatch.setattr(kie_images, "_BOUND_STORE", None)
    monkeypatch.setattr(kie_images, "_TASK_ROOT", None)
    monkeypatch.delenv("KIE_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _clear_ephemeral_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop the ephemeral-env markers for each test so ``online.online_enabled``
    logic is exercised as if on a normal install. In CI ``GITHUB_ACTIONS`` is
    set, which would otherwise force online_enabled False everywhere. Tests that
    want the ephemeral behaviour set a marker back with ``monkeypatch.setenv``."""
    for var in ("GITHUB_ACTIONS", "CODESPACES", "GITPOD_WORKSPACE_ID"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _fresh_item_hook_cache() -> None:
    """Each test starts with no remembered ``lineup_items`` answers
    (``app.step_items._HOOK_CACHE`` keeps them for a few seconds)."""
    from app import step_items

    step_items._HOOK_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_whats_new_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the "what's new" dialog from rising over every test app's pages.
    Test apps are finished installs with no version recorded as seen, which is
    the case the dialog is for, and it would cover what browser tests click.
    ``tests/test_whats_new.py`` turns it back on for itself."""
    monkeypatch.setattr("app.whats_new.AUTOSHOW", False)


@pytest.fixture(autouse=True)
def _no_visionect_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep ``app.visionect.register`` from binding TCP 11113 for any test app
    that holds a Visionect device. Tests that need a listener start one
    themselves on a port of their own."""
    monkeypatch.setattr("app.visionect.AUTOSTART", False)


@pytest.fixture(autouse=True)
def _stop_background_loops() -> Any:
    """Stop every tracked background loop after each test and fail the test
    that leaked one.

    Apps built with ``create_app(testing=False)`` start the scheduler, and a
    transport rebuild used to start the relay-pairing and OpenDisplay pollers
    with their threads on. Nothing stopped them, so each xdist worker piled up
    a full set of loops per app-building test until it wedged inside a
    ``Thread.start()``: the intermittent hour-long CI stall. Stopping them here
    keeps the worker clean; failing on a survivor keeps it that way."""
    yield
    import threading
    import time

    from app import background_loops

    background_loops.stop_all()
    deadline = time.monotonic() + 3.0
    alive: list[threading.Thread] = []
    while time.monotonic() < deadline:
        alive = [
            t
            for t in threading.enumerate()
            if t.name in background_loops.LOOP_THREAD_NAMES and t.is_alive()
        ]
        if not alive:
            break
        time.sleep(0.05)
    if alive:
        pytest.fail(
            "background loop threads still running after the test: "
            + ", ".join(sorted(t.name for t in alive))
            + " (start them with run_async=False, or stop() them in the fixture)"
        )


@pytest.fixture(scope="session", autouse=True)
def _block_live_api() -> Any:
    """Refuse live api.tesserae.ink traffic for the whole session.

    Session-scoped (not per-test) so it also covers background daemon threads
    that a fixture may have spun up and that fire between or after tests. Modules
    that drive the real fetch path monkeypatch ``urlopen`` per-test, which
    overrides this within their scope and restores it after.
    """
    with patch("urllib.request.urlopen", _guarded_urlopen):
        yield


def _closing(app: Any) -> Any:
    """``app`` as a WSGI app whose response is closed however the request ends."""

    def guarded(environ: Any, start_response: Any) -> Any:
        body = app(environ, start_response)
        try:
            yield from body
        finally:
            close = getattr(body, "close", None)
            if close is not None:
                close()

    return guarded


@pytest.fixture(scope="session", autouse=True)
def _live_servers_close_dropped_responses() -> Any:
    """A live test server closes a response the browser walked away from.

    Werkzeug's development server does not close the response when the client
    drops the connection part-way (a browser test closing its page while a
    thumbnail is still arriving), so the file ``send_file`` opened is left for
    the garbage collector, and its ResourceWarning fails whichever test is
    running by then. Every ``make_server`` a test calls serves through
    ``_closing``, which closes the response when the server lets go of it.
    """
    from werkzeug import serving

    real = serving.make_server

    def make_server(host: str, port: int, app: Any, *args: Any, **kwargs: Any) -> Any:
        return real(host, port, _closing(app), *args, **kwargs)

    with patch.object(serving, "make_server", make_server):
        yield
