"""Setting TESSERAE_SECRET_KEY on an install that already has secrets (#717).

Secrets saved before the variable was set are wrapped with the key derived
from the session secret. The pinned key can't open them, so following the
log's advice used to empty every stored credential. On a start with the
variable set, the app opens them with the derived key and wraps them again
under the pinned key, once.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from pathlib import Path

import pytest

from app.app_factory import create_app
from app.secret_box import ENV_KEY, KEY_BYTES, SecretBox
from app.state.settings_store import SettingsStore

REPO_ROOT = Path(__file__).resolve().parent.parent
SESSION = secrets.token_bytes(32)


def _store(tmp_path: Path, data: dict[str, object]) -> SettingsStore:
    path = tmp_path / "core" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return SettingsStore(path)


def test_secrets_under_the_derived_key_move_to_the_pinned_key(tmp_path: Path) -> None:
    derived = SecretBox.from_session_secret(SESSION)
    pinned = SecretBox(secrets.token_bytes(KEY_BYTES), pinned=True)
    store = _store(
        tmp_path,
        {
            "ha": {"token_secret": derived.wrap("ha-token"), "url": "http://ha"},
            "plugins": {"weather": {"api_key_secret": derived.wrap("wx-key")}},
        },
    )
    store.set_secret_box(pinned)

    moved, unreadable = store.adopt_secrets(derived)

    assert (moved, unreadable) == (2, [])
    assert store.get_section("ha")["token_secret"] == "ha-token"
    assert store.get_section("plugins")["weather"]["api_key_secret"] == "wx-key"
    on_disk = json.loads((tmp_path / "core" / "settings.json").read_text())
    assert pinned.unwrap(on_disk["ha"]["token_secret"]) == "ha-token"
    assert on_disk["ha"]["url"] == "http://ha"


def test_a_second_start_writes_nothing(tmp_path: Path) -> None:
    derived = SecretBox.from_session_secret(SESSION)
    pinned = SecretBox(secrets.token_bytes(KEY_BYTES), pinned=True)
    store = _store(tmp_path, {"ha": {"token_secret": pinned.wrap("ha-token")}})
    store.set_secret_box(pinned)
    before = (tmp_path / "core" / "settings.json").read_text()

    assert store.adopt_secrets(derived) == (0, [])
    assert (tmp_path / "core" / "settings.json").read_text() == before


def test_a_secret_neither_key_opens_is_named_and_left(tmp_path: Path) -> None:
    derived = SecretBox.from_session_secret(SESSION)
    pinned = SecretBox(secrets.token_bytes(KEY_BYTES), pinned=True)
    stray = SecretBox(secrets.token_bytes(KEY_BYTES)).wrap("lost")
    store = _store(tmp_path, {"broker": {"password_secret": stray}})
    store.set_secret_box(pinned)

    assert store.adopt_secrets(derived) == (0, ["broker.password_secret"])
    assert store.raw_section("broker")["password_secret"] == stray


def test_has_wrapped_secrets(tmp_path: Path) -> None:
    box = SecretBox.from_session_secret(SESSION)
    assert not _store(
        tmp_path / "a", {"app": {"session_secret_secret": "ab" * 32}}
    ).has_wrapped_secrets()
    assert _store(tmp_path / "b", {"x": {"y": {"k_secret": box.wrap("v")}}}).has_wrapped_secrets()


def test_the_app_moves_them_when_the_variable_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """End to end: a data folder from before the variable was set, then a
    start with it set. The secret reads back and the log says how many
    moved."""
    monkeypatch.delenv(ENV_KEY, raising=False)
    kwargs = {
        "testing": True,
        "data_root": tmp_path,
        "plugins_dir": REPO_ROOT / "plugins",
        "renderers_dir": REPO_ROOT / "renderers",
        "devices_dir": REPO_ROOT / "devices",
    }
    first = create_app(**kwargs)  # type: ignore[arg-type]
    store = first.config["SETTINGS_STORE"]
    box = first.config["SECRET_BOX"]
    assert not box.pinned
    store.patch_section("broker", {"password_secret": box.wrap("hunter2")})

    pinned_hex = secrets.token_hex(KEY_BYTES)
    monkeypatch.setenv(ENV_KEY, pinned_hex)
    with caplog.at_level(logging.WARNING):
        second = create_app(**kwargs)  # type: ignore[arg-type]

    assert second.config["SECRET_BOX"].pinned
    assert second.config["SETTINGS_STORE"].get_section("broker")["password_secret"] == "hunter2"
    on_disk = json.loads((tmp_path / "core" / "settings.json").read_text())
    pinned = SecretBox(bytes.fromhex(pinned_hex))
    assert pinned.unwrap(on_disk["broker"]["password_secret"]) == "hunter2"
    assert any("moved 1 stored secret" in r.getMessage() for r in caplog.records)


def test_the_warning_prints_no_key_once_secrets_are_stored(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A printed key changed every start, and one copied from a log that is
    later shared is given away. With secrets stored, say how to make one."""
    monkeypatch.delenv(ENV_KEY, raising=False)
    with caplog.at_level(logging.WARNING):
        SecretBox.resolve(SESSION, secrets_stored=True)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert not re.search(rf"{ENV_KEY}=[0-9a-f]{{{KEY_BYTES * 2}}}", text)
    assert "openssl rand -hex 32" in text
    assert "move" in text
