"""The Chromium build follows the Playwright package (#773)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError

from app import browser_install, renderer
from app.updater import Updater

MISSING = (
    "BrowserType.launch: Executable doesn't exist at "
    "/home/tesserae/.cache/ms-playwright/chromium_headless_shell-1234/chrome"
)


class _Chromium:
    def __init__(self, error: str) -> None:
        self.error = error
        self.kwargs: dict[str, Any] = {}

    def launch(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        raise PlaywrightError(self.error)


class _Playwright:
    def __init__(self, error: str) -> None:
        self.chromium = _Chromium(error)


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(browser_install, "_thread", None)
    monkeypatch.setattr(browser_install, "_last_ok", None)
    monkeypatch.delenv("TESSERAE_CHROMIUM_PATH", raising=False)
    monkeypatch.setattr(renderer, "_CHROMIUM_SIDECAR", tmp_path / "no-sidecar")


def _join() -> None:
    thread = browser_install._thread
    if thread is not None:
        thread.join(timeout=5)


def test_install_runs_playwright_for_this_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(browser_install.subprocess, "run", run)
    assert browser_install.install_chromium() == (True, "")
    assert seen[0][1:] == ["-m", "playwright", "install", "chromium"]


def test_install_reports_a_failure_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, "", "first\nno route to host\n")

    monkeypatch.setattr(browser_install.subprocess, "run", fails)
    assert browser_install.install_chromium() == (False, "no route to host")

    def hangs(cmd: list[str], **_kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd, 5)

    monkeypatch.setattr(browser_install.subprocess, "run", hangs)
    ok, detail = browser_install.install_chromium(timeout=5)
    assert ok is False and "timed out" in detail


def test_missing_browser_starts_one_download_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    def install(timeout: float = 0) -> tuple[bool, str]:
        calls.append(1)
        return True, ""

    monkeypatch.setattr(browser_install, "install_chromium", install)
    with pytest.raises(PlaywrightError) as first:
        renderer._launch_chromium(_Playwright(MISSING))  # type: ignore[arg-type]
    assert "not installed" in str(first.value)
    assert "downloading it now" in str(first.value)
    assert ".cache" not in str(first.value)
    _join()
    # The download has finished: the next failure says to try again, and
    # nothing is fetched a second time.
    with pytest.raises(PlaywrightError) as second:
        renderer._launch_chromium(_Playwright(MISSING))  # type: ignore[arg-type]
    assert "try again" in str(second.value)
    assert calls == [1]


def test_failed_download_names_the_command_and_is_not_repeated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    def install(timeout: float = 0) -> tuple[bool, str]:
        calls.append(1)
        return False, "no route to host"

    monkeypatch.setattr(browser_install, "install_chromium", install)
    with pytest.raises(PlaywrightError):
        renderer._launch_chromium(_Playwright(MISSING))  # type: ignore[arg-type]
    _join()
    with pytest.raises(PlaywrightError) as err:
        renderer._launch_chromium(_Playwright(MISSING))  # type: ignore[arg-type]
    assert "-m playwright install chromium" in str(err.value)
    assert calls == [1]


def test_other_launch_errors_pass_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        browser_install, "start_background_install", lambda: pytest.fail("no download")
    )
    with pytest.raises(PlaywrightError, match="Target closed"):
        renderer._launch_chromium(_Playwright("Target closed"))  # type: ignore[arg-type]


def test_a_browser_of_the_hosts_own_is_never_downloaded_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TESSERAE_CHROMIUM_PATH", "/usr/bin/chromium")
    monkeypatch.setattr(
        browser_install, "start_background_install", lambda: pytest.fail("no download")
    )
    with pytest.raises(PlaywrightError, match="Executable doesn't exist"):
        renderer._launch_chromium(_Playwright(MISSING))  # type: ignore[arg-type]


def _updater(tmp_path: Path) -> Updater:
    data = tmp_path / "data"
    (data / "core").mkdir(parents=True)
    return Updater(repo_root=tmp_path, data_root=data)


def test_update_fetches_the_browser_after_the_packages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    order: list[str] = []

    def run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        order.append("pip")
        return subprocess.CompletedProcess(cmd, 0)

    def install(timeout: float = 0) -> tuple[bool, str]:
        order.append("browser")
        return False, "no route to host"  # a failure does not fail the update

    monkeypatch.setattr("app.updater.subprocess.run", run)
    monkeypatch.setattr(browser_install, "install_chromium", install)
    _updater(tmp_path)._pip_install()
    assert order == ["pip", "browser"]


def test_update_leaves_a_host_browser_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        browser_install, "install_chromium", lambda timeout=0: pytest.fail("no download")
    )
    u = _updater(tmp_path)
    (tmp_path / "data" / "core" / ".chromium").write_text("/usr/bin/chromium\n")
    u._install_browser()
    monkeypatch.setenv("TESSERAE_CHROMIUM_PATH", "/usr/bin/chromium")
    (tmp_path / "data" / "core" / ".chromium").unlink()
    u._install_browser()
