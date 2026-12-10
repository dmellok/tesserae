"""Crisp text (#682): the server-wide switch that starts the renderer's
Chromium with anti-aliasing off in fontconfig.

No browser here; the Linux browser check is test_crisp_text_browser.py."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from app import renderer
from app.renderer import BrowserPool, RenderRequest
from app.settings.field_defs import APP_FIELDS


class _Store:
    def __init__(self, value: Any = None) -> None:
        self.value = value

    def get_section(self, section: str) -> dict[str, Any]:
        assert section == "app"
        return {} if self.value is None else {"crisp_text": self.value}


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> _Store:
    s = _Store()
    monkeypatch.setattr(renderer, "_BOUND_SETTINGS", s)
    return s


def test_the_switch_is_an_app_setting_off_by_default() -> None:
    field = next(f for f in APP_FIELDS if f["name"] == "crisp_text")
    assert field["type"] == "switch"
    assert field["default"] is False
    assert field["label"] == "Crisp text (no anti-aliasing)"
    names = [f["name"] for f in APP_FIELDS]
    assert names.index("crisp_text") == names.index("keep_browser_warm") + 1


@pytest.mark.parametrize(
    ("stored", "on"),
    [(None, False), (False, False), (True, True), ("on", True), ("false", False), ("1", True)],
)
def test_crisp_text_reads_the_stored_switch(store: _Store, stored: Any, on: bool) -> None:
    store.value = stored
    assert renderer.crisp_text() is on


def test_off_without_a_bound_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(renderer, "_BOUND_SETTINGS", None)
    assert renderer.crisp_text() is False


def test_launch_is_unchanged_with_the_switch_off(store: _Store) -> None:
    store.value = False
    assert "env" not in renderer._chromium_launch_kwargs()


def test_launch_names_the_crisp_fontconfig_with_the_switch_on(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.value = True
    monkeypatch.delenv("FONTCONFIG_FILE", raising=False)
    monkeypatch.setenv("TESSERAE_CRISP_MARKER", "kept")
    env = renderer._chromium_launch_kwargs()["env"]
    # The rest of the environment still reaches Chromium.
    assert env["TESSERAE_CRISP_MARKER"] == "kept"
    assert env["PATH"] == os.environ["PATH"]
    conf = Path(env["FONTCONFIG_FILE"]).read_text(encoding="utf-8")
    # The system's configuration first, so the fonts and its other rules stay.
    assert '<include ignore_missing="yes">/etc/fonts/fonts.conf</include>' in conf
    for rule in (
        '<edit name="antialias" mode="assign"><bool>false</bool></edit>',
        '<edit name="rgba" mode="assign"><const>none</const></edit>',
        '<edit name="hinting" mode="assign"><bool>true</bool></edit>',
        '<edit name="hintstyle" mode="assign"><const>hintfull</const></edit>',
    ):
        assert rule in conf
    assert conf.index("<include") < conf.index("antialias")


def test_a_fontconfig_already_set_is_the_one_included(
    store: _Store, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store.value = True
    own = tmp_path / "my fonts & more.conf"
    monkeypatch.setenv("FONTCONFIG_FILE", str(own))
    env = renderer._chromium_launch_kwargs()["env"]
    conf = Path(env["FONTCONFIG_FILE"]).read_text(encoding="utf-8")
    assert f">{str(own).replace('&', '&amp;')}</include>" in conf


def test_an_explicit_argument_wins_over_the_store(store: _Store) -> None:
    store.value = True
    assert "env" not in renderer._chromium_launch_kwargs(False)
    store.value = False
    assert "FONTCONFIG_FILE" in renderer._chromium_launch_kwargs(True)["env"]


def test_the_warm_browser_is_relaunched_when_the_switch_changes(store: _Store) -> None:
    """fontconfig is read when Chromium starts, so the pool has to start a
    new browser for a change to show, and only then."""
    store.value = False
    pool = BrowserPool()
    with (
        patch("app.renderer.sync_playwright") as pw,
        patch("app.renderer._screenshot_one", return_value=b"\x89PNG"),
    ):
        launch: MagicMock = pw.return_value.start.return_value.chromium.launch
        launch.return_value.is_connected.return_value = True
        try:
            pool.start()
            pool.render(RenderRequest(url="http://x/1"))
            pool.render(RenderRequest(url="http://x/2"))
            assert launch.call_count == 1
            assert "env" not in launch.call_args.kwargs

            store.value = True
            pool.render(RenderRequest(url="http://x/3"))
            assert launch.call_count == 2
            assert "FONTCONFIG_FILE" in launch.call_args.kwargs["env"]
            pool.render(RenderRequest(url="http://x/4"))
            assert launch.call_count == 2

            store.value = False
            pool.render(RenderRequest(url="http://x/5"))
            assert launch.call_count == 3
            assert "env" not in launch.call_args.kwargs
        finally:
            pool.stop(timeout=5.0)


def test_the_app_binds_its_settings_store(app: Any) -> None:
    assert renderer._BOUND_SETTINGS is app.config["SETTINGS_STORE"]
