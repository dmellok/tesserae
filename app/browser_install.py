"""Download the Chromium build the installed Playwright asks for.

Each Playwright minor drives one Chromium build and looks for it by its
build number, so a ``pip install`` that moves Playwright leaves the renderer
with no browser until ``playwright install chromium`` has run. The image and
the install scripts run it; an update from Settings, or one done by hand
with ``git pull`` and ``pip install``, did not, and every render then failed
with "Executable doesn't exist" (#773).

Two callers: the updater, straight after it reinstalls the packages, and the
renderer, the first time a launch finds no browser.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading

logger = logging.getLogger(__name__)

#: A first download is about 170 MB; a Pi on slow Wi-Fi needs the room.
INSTALL_TIMEOUT_S = 900

#: What Playwright says when its browser build is not on disk.
MISSING_MARKER = "Executable doesn't exist"

_lock = threading.Lock()
_thread: threading.Thread | None = None
#: None until a background download has finished; then whether it worked.
_last_ok: bool | None = None


def install_command() -> list[str]:
    """The command that fetches the browser, for this interpreter."""
    return [sys.executable, "-m", "playwright", "install", "chromium"]


def install_hint() -> str:
    """The same command as a person would type it."""
    return f"{sys.executable} -m playwright install chromium"


def install_chromium(timeout: float = INSTALL_TIMEOUT_S) -> tuple[bool, str]:
    """Run ``playwright install chromium``. Returns ``(ok, detail)``; never
    raises, since a failed download must not undo an update. A browser that
    is already there makes this a quick no-op."""
    try:
        proc = subprocess.run(
            install_command(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"timed out after {int(timeout)}s"
    except OSError as err:
        return False, str(err)
    if proc.returncode == 0:
        return True, ""
    lines = (proc.stderr or proc.stdout or "").strip().splitlines()
    return False, lines[-1] if lines else f"exit {proc.returncode}"


def is_missing_browser(err: BaseException) -> bool:
    """Whether a launch failed because Playwright's browser is not on disk."""
    return MISSING_MARKER in str(err)


def _download() -> None:
    global _last_ok
    logger.warning(
        "renderer: no Chromium for the installed Playwright; downloading it (%s)",
        install_hint(),
    )
    ok, detail = install_chromium()
    _last_ok = ok
    if ok:
        logger.warning("renderer: Chromium installed; renders work again")
    else:
        logger.error("renderer: could not download Chromium (%s). Run: %s", detail, install_hint())


def start_background_install() -> str:
    """Start one download in the background, unless one is running or has
    already been tried, and say where things stand in words for a person.
    A download that failed is not tried again until the server restarts, so
    a host with no way out does not fetch on every render."""
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return "Tesserae is downloading it now; try again in a few minutes"
        if _last_ok is None and _thread is None:
            _thread = threading.Thread(target=_download, name="chromium-install", daemon=True)
            _thread.start()
            return "Tesserae is downloading it now; try again in a few minutes"
        if _last_ok:
            return "It has just been downloaded; try again"
        return f"The download failed, so run this on the server: {install_hint()}"
