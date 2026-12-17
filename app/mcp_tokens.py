"""The MCP tokens: one for each computer an agent runs on.

There used to be one token (``app.mcp_token_secret``), so a second computer
shared it, and replacing it for one broke the other. Now each computer has a
token with a name, and one can be replaced or revoked alone.

Where they live: ``app.mcp_tokens`` in settings, an object keyed by the
token's id::

    "mcp_tokens": {
      "3f9a1c0e": {"name": "Laptop", "token_secret": "...",
                   "created_at": 1765000000.0, "last_used_at": 1765003600.0}
    }

An object and not a list, and ``token_secret`` and not ``token``, because that
is what the settings store and the backup walk: a ``*_secret`` string inside
nested objects is unwrapped on read and carried to a new key on restore, and
neither looks inside a list. The value is stored as the single token always
was: written through ``patch_section``, which does not encrypt.

The old key still counts. While ``app.mcp_token_secret`` holds a value it is a
token like the others, with the id ``first`` and the name "First token", so
an agent set up before this keeps working with nothing done. Reading never
writes. The first change to the list (a new token, a rename, a time of use)
moves the old value into the list and empties the old key.

Nothing here logs, returns to a caller outside the admin session, or puts in
an address a token's value.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import contextlib
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

from app.state.settings_store import SettingsStore
from app.webhook_routes import generate_token

# The list, and the single token it replaces.
TOKENS_KEY = "mcp_tokens"
LEGACY_KEY = "mcp_token_secret"

# The old single token, once it is read as one of several.
LEGACY_ID = "first"
DEFAULT_NAME = "First token"

NAME_MAX = 40
# More than anyone has computers; a stop on a form posted in a loop.
TOKENS_MAX = 24

# A token's time of use is written at most this often. A compose session makes
# dozens of calls a minute and the time only fills a "last used" line.
USED_REFRESH_SECONDS = 60.0

# One change to the list at a time: each is a read, an edit and a write.
_lock = threading.Lock()


@dataclass(frozen=True)
class Token:
    id: str
    name: str
    token: str
    created_at: float
    last_used_at: float


class TooManyTokensError(Exception):
    """The list is full: revoke one before adding another."""


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def clean_name(raw: object) -> str:
    """A name as it is kept: printable, one line, not too long."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(raw or ""))
    return " ".join(text.split())[:NAME_MAX].strip()


def _read(settings: SettingsStore) -> dict[str, dict[str, Any]]:
    """The list as stored plus the old single token, by id, oldest first."""
    section = settings.get_section("app")
    stored = section.get(TOKENS_KEY)
    out: dict[str, dict[str, Any]] = {}
    if isinstance(stored, dict):
        for token_id, entry in stored.items():
            if not isinstance(entry, dict):
                continue
            value = str(entry.get("token_secret") or "").strip()
            if not value:
                # Emptied by hand, or unreadable with the present key.
                continue
            out[str(token_id)] = {
                "name": clean_name(entry.get("name")) or "Token",
                "token_secret": value,
                "created_at": _as_float(entry.get("created_at")),
                "last_used_at": _as_float(entry.get("last_used_at")),
            }
    legacy = str(section.get(LEGACY_KEY) or "").strip()
    if legacy and all(e["token_secret"] != legacy for e in out.values()):
        token_id = LEGACY_ID
        while token_id in out:
            token_id = secrets.token_hex(4)
        # Made before tokens had a date: 0 sorts it first and reads as "earlier".
        out[token_id] = {
            "name": DEFAULT_NAME,
            "token_secret": legacy,
            "created_at": 0.0,
            "last_used_at": 0.0,
        }
    return dict(sorted(out.items(), key=lambda kv: (kv[1]["created_at"], kv[0])))


def _write(settings: SettingsStore, entries: dict[str, dict[str, Any]]) -> None:
    """Store the list. The old key is emptied in the same write: what it held
    is in the list now, or was just revoked."""
    settings.patch_section("app", {TOKENS_KEY: entries, LEGACY_KEY: ""})


def _token(token_id: str, entry: dict[str, Any]) -> Token:
    return Token(
        id=token_id,
        name=str(entry["name"]),
        token=str(entry["token_secret"]),
        created_at=float(entry["created_at"]),
        last_used_at=float(entry["last_used_at"]),
    )


def _free_name(entries: dict[str, dict[str, Any]], wanted: str, *, skip: str = "") -> str:
    """``wanted``, or ``wanted 2`` when another token has that name: a confirm
    that says "Revoke Laptop?" has to mean one token."""
    taken = {str(e["name"]).casefold() for tid, e in entries.items() if tid != skip}
    if wanted.casefold() not in taken:
        return wanted
    n = 2
    while True:
        suffix = f" {n}"
        name = wanted[: NAME_MAX - len(suffix)].rstrip() + suffix
        if name.casefold() not in taken:
            return name
        n += 1


def list_tokens(settings: SettingsStore) -> list[Token]:
    """Every token that authorises, oldest first."""
    return [_token(tid, entry) for tid, entry in _read(settings).items()]


def get_token(settings: SettingsStore, token_id: str) -> Token | None:
    entry = _read(settings).get(token_id)
    return _token(token_id, entry) if entry else None


def add_token(settings: SettingsStore, name: object = "") -> Token:
    """Make a token with a name and store it. The first is "First token" and
    a later one with no name "Token 2", "Token 3"."""
    with _lock:
        entries = _read(settings)
        if len(entries) >= TOKENS_MAX:
            raise TooManyTokensError
        wanted = clean_name(name) or (DEFAULT_NAME if not entries else f"Token {len(entries) + 1}")
        token_id = secrets.token_hex(4)
        while token_id in entries:
            token_id = secrets.token_hex(4)
        entries[token_id] = {
            "name": _free_name(entries, wanted),
            "token_secret": generate_token(),
            "created_at": time.time(),
            "last_used_at": 0.0,
        }
        _write(settings, entries)
        return _token(token_id, entries[token_id])


def replace_token(settings: SettingsStore, token_id: str) -> Token | None:
    """Give a token a new value and keep its name. The old value stops
    working at once. None when there is no such token."""
    with _lock:
        entries = _read(settings)
        entry = entries.get(token_id)
        if entry is None:
            return None
        # Its date stays: that is its place in the list, and the name's age.
        entry.update(token_secret=generate_token(), last_used_at=0.0)
        _write(settings, entries)
        return _token(token_id, entry)


def rename_token(settings: SettingsStore, token_id: str, name: object) -> Token | None:
    """None when there is no such token or the name is empty."""
    wanted = clean_name(name)
    with _lock:
        entries = _read(settings)
        entry = entries.get(token_id)
        if entry is None or not wanted:
            return None
        entry["name"] = _free_name(entries, wanted, skip=token_id)
        _write(settings, entries)
        return _token(token_id, entry)


def revoke_token(settings: SettingsStore, token_id: str) -> Token | None:
    """Remove one token. The others are not touched. Returns what was removed."""
    with _lock:
        entries = _read(settings)
        entry = entries.pop(token_id, None)
        if entry is None:
            return None
        _write(settings, entries)
        return _token(token_id, entry)


def revoke_all(settings: SettingsStore) -> int:
    """Remove every token, the old single one too. Returns how many."""
    with _lock:
        count = len(_read(settings))
        _write(settings, {})
        return count


def match(settings: SettingsStore, presented: str | None) -> Token | None:
    """The token ``presented`` is, or None.

    Compared in constant time against every token, without stopping at the
    one that matches, so the time taken says nothing about which did or how
    many there are before it. ``compare_digest`` takes only ASCII strings,
    and a key edited by hand may not be one.
    """
    if not presented or not presented.isascii():
        return None
    found: Token | None = None
    for token in list_tokens(settings):
        if not token.token.isascii():
            continue
        if secrets.compare_digest(presented, token.token) and found is None:
            found = token
    return found


def note_used(settings: SettingsStore, token: Token, *, now: float | None = None) -> bool:
    """Record that ``token`` just authorised a call, at most once a minute.

    Measured against the time already stored, as the connected bridge's
    record is (:mod:`app.mcp_bridge`), so nothing is kept in memory and a
    busy agent costs one settings write a minute. True when it wrote. A
    store error is swallowed: a "last used" line is never worth failing the
    agent's call over.
    """
    at = time.time() if now is None else now
    if 0 <= at - token.last_used_at < USED_REFRESH_SECONDS:
        return False
    with contextlib.suppress(Exception), _lock:
        entries = _read(settings)
        entry = entries.get(token.id)
        # Gone or replaced since it matched: nothing to record.
        if entry is None or entry["token_secret"] != token.token:
            return False
        if 0 <= at - float(entry["last_used_at"]) < USED_REFRESH_SECONDS:
            return False
        entry["last_used_at"] = at
        _write(settings, entries)
        return True
    return False
