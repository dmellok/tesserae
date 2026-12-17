"""The MCP tokens, one for each computer (``app.mcp_tokens``): the old single
key read as the first token, the list on disk, constant-time matching, and
the time of use that is written at most once a minute."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import mcp_tokens
from app.mcp_api import mcp_token, rotate_token
from app.secret_box import SecretBox
from app.state.settings_store import SettingsStore


@pytest.fixture
def store(tmp_path: Path) -> SettingsStore:
    return SettingsStore(tmp_path / "settings.json")


def _disk(store: SettingsStore) -> dict:
    return dict(json.loads(store._path.read_text(encoding="utf-8")).get("app", {}))


def test_no_token_at_all(store: SettingsStore) -> None:
    assert mcp_tokens.list_tokens(store) == []
    assert mcp_token(store) is None
    assert mcp_tokens.match(store, "anything") is None
    assert mcp_tokens.match(store, "") is None
    assert mcp_tokens.match(store, None) is None


def test_the_old_key_is_read_as_the_first_token_without_a_write(store: SettingsStore) -> None:
    store.patch_section("app", {"mcp_token_secret": " old-token ", "other": 1})
    before = store._path.read_text(encoding="utf-8")

    (only,) = mcp_tokens.list_tokens(store)
    assert (only.id, only.name, only.token) == ("first", "First token", "old-token")
    assert (only.created_at, only.last_used_at) == (0.0, 0.0)
    assert mcp_token(store) == "old-token"
    assert mcp_tokens.match(store, "old-token") == only
    assert store._path.read_text(encoding="utf-8") == before


def test_the_first_change_moves_the_old_key_into_the_list(store: SettingsStore) -> None:
    store.patch_section("app", {"mcp_token_secret": "old-token", "other": 1})
    laptop = mcp_tokens.add_token(store, "Laptop")

    disk = _disk(store)
    assert disk["mcp_token_secret"] == ""
    assert disk["other"] == 1
    assert set(disk["mcp_tokens"]) == {"first", laptop.id}
    assert disk["mcp_tokens"]["first"]["token_secret"] == "old-token"
    assert disk["mcp_tokens"][laptop.id]["name"] == "Laptop"
    assert [t.name for t in mcp_tokens.list_tokens(store)] == ["First token", "Laptop"]
    # Both still open the door.
    assert mcp_tokens.match(store, "old-token") is not None
    assert mcp_tokens.match(store, laptop.token) == laptop


def test_an_old_key_put_back_beside_the_list_still_counts(store: SettingsStore) -> None:
    """A restore or a hand edit can leave both. Neither is dropped, and the
    same value in both is one token, not two."""
    laptop = mcp_tokens.add_token(store, "Laptop")
    store.patch_section("app", {"mcp_token_secret": "old-token"})
    assert {t.token for t in mcp_tokens.list_tokens(store)} == {"old-token", laptop.token}

    store.patch_section("app", {"mcp_token_secret": laptop.token})
    assert mcp_tokens.list_tokens(store) == [laptop]


def test_two_tokens_both_match_and_a_wrong_one_does_not(store: SettingsStore) -> None:
    a = mcp_tokens.add_token(store, "Laptop")
    b = mcp_tokens.add_token(store, "Work Mac")
    assert a.token != b.token
    assert mcp_tokens.match(store, a.token) == a
    assert mcp_tokens.match(store, b.token) == b
    assert mcp_tokens.match(store, a.token[:-1]) is None
    assert mcp_tokens.match(store, a.token + "x") is None


def test_match_looks_at_every_token_in_constant_time(
    store: SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens = [mcp_tokens.add_token(store, f"T{i}") for i in range(3)]
    seen: list[str] = []
    real = mcp_tokens.secrets.compare_digest

    def spy(a: str, b: str) -> bool:
        seen.append(b)
        return real(a, b)

    monkeypatch.setattr(mcp_tokens.secrets, "compare_digest", spy)
    # The first one matches, and the other two are still compared.
    assert mcp_tokens.match(store, tokens[0].token) == tokens[0]
    assert sorted(seen) == sorted(t.token for t in tokens)


def test_non_ascii_is_refused_and_not_an_error(store: SettingsStore) -> None:
    good = mcp_tokens.add_token(store, "Laptop")
    assert mcp_tokens.match(store, "caf\u00e9") is None
    # A key edited by hand into something compare_digest would not take.
    store.patch_section("app", {"mcp_token_secret": "caf\u00e9"})
    assert mcp_tokens.match(store, "caf\u00e9") is None
    assert mcp_tokens.match(store, good.token) == good


def test_revoke_one_and_revoke_all(store: SettingsStore) -> None:
    a = mcp_tokens.add_token(store, "Laptop")
    b = mcp_tokens.add_token(store, "Work Mac")

    assert mcp_tokens.revoke_token(store, "no-such-id") is None
    assert mcp_tokens.revoke_token(store, a.id) == a
    assert mcp_tokens.match(store, a.token) is None
    assert mcp_tokens.match(store, b.token) == b

    assert mcp_tokens.revoke_all(store) == 1
    assert mcp_tokens.list_tokens(store) == []
    assert mcp_tokens.match(store, b.token) is None


def test_revoking_the_old_single_token_empties_the_old_key(store: SettingsStore) -> None:
    store.patch_section("app", {"mcp_token_secret": "old-token"})
    gone = mcp_tokens.revoke_token(store, "first")
    assert gone is not None and gone.token == "old-token"
    assert _disk(store)["mcp_token_secret"] == ""
    assert mcp_tokens.match(store, "old-token") is None


def test_names_are_cleaned_defaulted_and_kept_apart(store: SettingsStore) -> None:
    first = mcp_tokens.add_token(store)
    second = mcp_tokens.add_token(store, "")
    third = mcp_tokens.add_token(store, "  Work\n\tMac \x00 ")
    fourth = mcp_tokens.add_token(store, "work mac")
    long = mcp_tokens.add_token(store, "x" * 200)
    assert [first.name, second.name, third.name, fourth.name] == [
        "First token",
        "Token 2",
        "Work Mac",
        "work mac 2",
    ]
    assert len(long.name) == mcp_tokens.NAME_MAX

    assert mcp_tokens.rename_token(store, second.id, "") is None
    assert mcp_tokens.rename_token(store, "no-such-id", "Shed") is None
    renamed = mcp_tokens.rename_token(store, second.id, "Shed")
    assert renamed is not None and renamed.name == "Shed"
    assert renamed.token == second.token
    # Its own name again is not a clash with itself.
    again = mcp_tokens.rename_token(store, second.id, "shed")
    assert again is not None and again.name == "shed"


def test_the_list_has_a_limit(store: SettingsStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_tokens, "TOKENS_MAX", 2)
    mcp_tokens.add_token(store, "A")
    mcp_tokens.add_token(store, "B")
    with pytest.raises(mcp_tokens.TooManyTokensError):
        mcp_tokens.add_token(store, "C")
    assert len(mcp_tokens.list_tokens(store)) == 2


def test_replace_keeps_the_name_and_ends_the_old_value(store: SettingsStore) -> None:
    a = mcp_tokens.add_token(store, "Laptop")
    b = mcp_tokens.add_token(store, "Work Mac")
    new = mcp_tokens.replace_token(store, a.id)
    assert new is not None
    assert (new.id, new.name) == (a.id, "Laptop")
    assert new.token != a.token
    assert mcp_tokens.match(store, a.token) is None
    assert mcp_tokens.match(store, b.token) == b
    assert mcp_tokens.replace_token(store, "no-such-id") is None


def test_rotate_token_keeps_its_old_meaning(store: SettingsStore) -> None:
    made = rotate_token(store)
    assert mcp_token(store) == made
    other = mcp_tokens.add_token(store, "Laptop")

    again = rotate_token(store)
    assert again != made
    assert mcp_token(store) == again
    assert mcp_tokens.match(store, made) is None
    assert mcp_tokens.match(store, other.token) == other


def test_last_used_is_recorded_at_most_once_a_minute(
    store: SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = mcp_tokens.add_token(store, "Laptop")
    b = mcp_tokens.add_token(store, "Work Mac")
    writes: list[dict] = []
    real = store.patch_section

    def counting(section: str, values: dict) -> None:
        writes.append(values)
        real(section, values)

    monkeypatch.setattr(store, "patch_section", counting)

    def use(token_value: str, at: float) -> bool:
        found = mcp_tokens.match(store, token_value)
        assert found is not None
        return mcp_tokens.note_used(store, found, now=at)

    assert use(a.token, 1000.0) is True
    # A burst of calls inside the minute: no further write.
    for at in (1000.5, 1010.0, 1059.9):
        assert use(a.token, at) is False
    assert len(writes) == 1
    assert mcp_tokens.get_token(store, a.id).last_used_at == 1000.0  # type: ignore[union-attr]
    # The other token has its own minute.
    assert use(b.token, 1010.0) is True
    assert mcp_tokens.get_token(store, b.id).last_used_at == 1010.0  # type: ignore[union-attr]
    # After the minute it is written again.
    assert use(a.token, 1060.0) is True
    assert len(writes) == 3
    assert mcp_tokens.get_token(store, a.id).last_used_at == 1060.0  # type: ignore[union-attr]
    assert mcp_tokens.get_token(store, b.id).last_used_at == 1010.0  # type: ignore[union-attr]


def test_last_used_is_not_recorded_for_a_token_that_has_gone(store: SettingsStore) -> None:
    a = mcp_tokens.add_token(store, "Laptop")
    held = mcp_tokens.match(store, a.token)
    assert held is not None
    mcp_tokens.replace_token(store, a.id)
    assert mcp_tokens.note_used(store, held, now=5000.0) is False
    assert mcp_tokens.get_token(store, a.id).last_used_at == 0.0  # type: ignore[union-attr]
    mcp_tokens.revoke_token(store, a.id)
    assert mcp_tokens.note_used(store, held, now=5000.0) is False


def test_a_store_error_while_recording_use_is_swallowed(
    store: SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = mcp_tokens.add_token(store, "Laptop")

    def broken(section: str, values: dict) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "patch_section", broken)
    assert mcp_tokens.note_used(store, a, now=9000.0) is False


def test_a_wrapped_value_in_the_list_is_read(tmp_path: Path) -> None:
    """The store unwraps a ``token_secret`` inside the list, so a value that
    is encrypted there (by a later version, or by hand) still authorises."""
    box = SecretBox.from_session_secret(b"k" * 32)
    store = SettingsStore(tmp_path / "settings.json", secret_box=box)
    store.patch_section(
        "app",
        {"mcp_tokens": {"abc": {"name": "Laptop", "token_secret": box.wrap("plain-value")}}},
    )
    (only,) = mcp_tokens.list_tokens(store)
    assert only.token == "plain-value"
    assert mcp_tokens.match(store, "plain-value") == only
