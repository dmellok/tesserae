"""Pairing-code store for first-boot REST device registration.

A pairing code is a six-digit number the user generates in the
admin UI (Settings → Devices → Pair new device), notes down, and
flashes into the firmware. The firmware POSTs ``/api/v1/device/register``
carrying that code in ``X-Pairing-Code``; the server validates the code,
hands back a per-device access token, and marks the code consumed so
it can't be replayed.

Design constraints driving the implementation:

* **Single-use.** Each code maps to one successful registration, then
  is dropped. A stolen + replayed code can't register a second device.
* **Time-limited.** Codes expire ten minutes after issue (long enough
  for the user to flash the firmware, short enough that a forgotten
  code in someone's notes can't be redeemed weeks later).
* **In-memory only.** A restart wipes pending codes. That's fine, the
  user can just generate a new one. Persisting them across restart
  would invite the "I wrote this on a sticky note last month, why
  does it still work" footgun.
* **Constant-time compare.** Six digits is 20 bits of entropy, brute-
  forceable in seconds against an unrate-limited string-equality
  check. ``secrets.compare_digest`` neutralises the timing side-
  channel; rate-limiting (cap N failed attempts per minute) is the
  next step but deferred to the routing layer.

mypy --strict applies to this module, see pyproject.toml.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field

_CODE_TTL_S = 600  # ten minutes
_CODE_LENGTH = 6


@dataclass
class UsbSetup:
    """Transient progress for one board. No credentials go into the progress view."""

    kind: str
    mac: str
    welcome: bool
    ticket: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    device_id: str = ""
    page_id: str = ""
    digest: str = ""
    frame: str = "waiting"


@dataclass
class UsbHandoff:
    """The admin keeps setup.ticket. The other browser gets a single-use key."""

    setup: UsbSetup
    server: str
    expires_at: float
    key: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    claimed: bool = False


@dataclass(frozen=True)
class PairingCode:
    code: str
    issued_at: float
    expires_at: float
    note: str  # human-readable description ("for bedroom Pico"); admin UI only
    owner_key: str | None = None  # opaque issuer identity; never shown in the UI
    usb: UsbSetup | None = None


class PairingStore:
    """Thread-safe in-memory store of pending pairing codes.

    The lock guards both the dict and the GC sweep. Reads + writes are
    fast (no I/O) so coarse locking is fine."""

    def __init__(self, ttl_s: int = _CODE_TTL_S) -> None:
        self._ttl_s = ttl_s
        self._codes: dict[str, PairingCode] = {}
        self._lock = threading.RLock()
        self._setups: dict[str, PairingCode] = {}
        self._links: dict[str, UsbHandoff] = {}

    def issue(
        self, *, note: str = "", owner_key: str | None = None, usb: UsbSetup | None = None
    ) -> PairingCode:
        """Mint a fresh code. Returns the new PairingCode; the caller
        shows the ``code`` field to the admin so they can paste it
        into firmware.

        When ``owner_key`` is supplied, a new code replaces that owner's
        previous live code. This keeps automated issuers such as one paired
        Companion session from filling the shared pending-code list while
        preserving the admin UI's existing ability to issue multiple codes."""
        now = time.time()
        with self._lock:
            self._gc(now)
            if owner_key is not None:
                replaced = [
                    code for code, record in self._codes.items() if record.owner_key == owner_key
                ]
                for code in replaced:
                    self._discard(code)
            for _ in range(64):
                code = self._generate_code()
                if code not in self._codes:
                    record = PairingCode(
                        code=code,
                        issued_at=now,
                        expires_at=now + self._ttl_s,
                        note=note,
                        usb=usb,
                        owner_key=owner_key,
                    )
                    self._codes[code] = record
                    if usb:
                        self._setups[usb.ticket] = record
                    return record
        # Astronomically unlikely (would need 10**6 simultaneous live
        # codes). Falling through here means we couldn't find a free
        # code in 64 attempts, which is "something is very wrong";
        # raise rather than reuse.
        raise RuntimeError("pairing store full, cannot mint fresh code")

    def consume(self, code: str, *, board: tuple[str, str] | None = None) -> PairingCode | None:
        """Redeem a code. Returns the PairingCode if it was present and
        valid, ``None`` if not. Single-use: on success the code is
        removed from the store."""
        if not code or len(code) != _CODE_LENGTH or not code.isascii():
            return None
        now = time.time()
        with self._lock:
            self._gc(now)
            # Constant-time compare against every live code so a
            # timing leak doesn't reveal which codes are live.
            matched: PairingCode | None = None
            for stored in self._codes.values():
                if secrets.compare_digest(stored.code, code):
                    matched = stored
                    # Don't break; finish the loop for constant time.
            if matched is None:
                return None
            if matched.usb and (matched.usb.kind, matched.usb.mac) != board:
                return None
            self._codes.pop(matched.code, None)
            return matched

    def usb_link(self, server: str, welcome: bool) -> UsbHandoff:
        with self._lock:
            now = time.time()
            self._gc(now)
            setup = UsbSetup("", "", welcome, frame="link")
            link = UsbHandoff(setup, server, now + self._ttl_s)
            self._links[setup.ticket] = link
            return link

    def _link(self, key: str, *, claimed: bool) -> UsbHandoff | None:
        self._gc(time.time())
        if not key or not key.isascii() or len(key) != 43:
            return None
        return next(
            (
                link
                for link in self._links.values()
                if link.claimed == claimed and secrets.compare_digest(link.key, key)
            ),
            None,
        )

    def claim_usb_link(self, key: str) -> tuple[str, str] | None:
        """Exchange the URL fragment for a different, memory-only pairing grant."""
        with self._lock:
            link = self._link(key, claimed=False)
            if not link:
                return None
            link.claimed = True
            link.key = secrets.token_urlsafe(32)
            link.setup.frame = "claimed"
            link.expires_at = time.time() + self._ttl_s
            return link.server, link.key

    def usb_link_valid(self, key: str) -> bool:
        with self._lock:
            return self._link(key, claimed=True) is not None

    def bind_usb_link(self, key: str, kind: str, mac: str) -> PairingCode | None:
        """Claim exactly one board and carry the original progress ticket over."""
        with self._lock:
            link = self._link(key, claimed=True)
            if not link:
                return None
            setup = link.setup
            del self._links[setup.ticket]
            setup.kind, setup.mac, setup.frame = kind, mac, "waiting"
            # Keep issuance atomic with cancellation and concurrent redemption.
            return self.issue(owner_key="usb:" + mac, usb=setup)

    def usb_progress(self, ticket: str, *, cancel: bool = False) -> UsbSetup | None:
        with self._lock:
            self._gc(time.time())
            if ticket in self._links:
                if cancel:
                    del self._links[ticket]
                    return None
                return self._links[ticket].setup
            record = self._setups.get(ticket)
            if record and cancel and self._codes.get(record.code) is record:
                self._discard(record.code)
                return None
            return record.usb if record else None

    def take_welcome(self, device_id: str, mac: str) -> UsbSetup | None:
        """Only the first authenticated frame request starts the welcome render."""
        with self._lock:
            if not self._setups:
                return None
            self._gc(time.time())
            for record in self._setups.values():
                usb = record.usb
                if (
                    usb
                    and usb.device_id == device_id
                    and usb.mac == mac
                    and usb.welcome
                    and usb.frame == "waiting"
                ):
                    usb.frame = "drawing"
                    return usb
            return None

    def _discard(self, code: str) -> bool:
        record = self._codes.pop(code, None)
        if record and record.usb:
            self._setups.pop(record.usb.ticket, None)
        return record is not None

    def list_pending(self) -> list[PairingCode]:
        """Snapshot of currently-valid codes. Used by the admin UI to
        show "you have a pairing code waiting" so the user doesn't
        accidentally generate a second one. Returns a copy; safe to
        iterate after the lock is released."""
        now = time.time()
        with self._lock:
            self._gc(now)
            return [record for record in self._codes.values() if not record.usb]

    def revoke(self, code: str) -> bool:
        """Drop a pending code (user changed their mind). Returns True
        if the code was present, False otherwise."""
        with self._lock:
            return self._discard(code)

    def _gc(self, now: float) -> None:
        """Drop expired codes. Caller holds the lock."""
        for ticket in [t for t, link in self._links.items() if link.expires_at <= now]:
            del self._links[ticket]
        expired = [k for k, v in self._codes.items() if v.expires_at <= now]
        for k in expired:
            self._discard(k)
        for ticket in [t for t, r in self._setups.items() if r.expires_at <= now]:
            self._setups.pop(ticket, None)

    @staticmethod
    def _generate_code() -> str:
        """Random six-digit string with leading zeros preserved."""
        return f"{secrets.randbelow(10**_CODE_LENGTH):0{_CODE_LENGTH}d}"
