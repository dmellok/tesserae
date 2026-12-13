"""Limits on guessing a pairing code.

A pairing code is six digits, a million values, and it is the only thing a
caller of ``POST /api/v1/device/register`` or ``POST /api/app/v1/pair`` has
to present. Two limits stand between that and a brute force:

* **Per caller.** A few failed attempts a minute from one address. It stops
  a single misbehaving client, and nothing more: on the local network the
  address is whatever the caller says it is, because a private peer is
  allowed to send ``X-Forwarded-For`` (a reverse proxy has to be).
* **Across all callers.** A small number of wrong codes a minute, counted
  whoever sent them. This is the one that holds against a caller who changes
  its address on every request, because it does not look at the address.

The second limit means somebody flooding the server with wrong codes can
keep a real display from pairing while the flood lasts. That is the trade:
pairing waits, and no code is guessed. Every refusal is logged.
"""

from __future__ import annotations

import logging

from flask import current_app, request

from app.state.rate_limiter import RateLimiter, RateLimitResult

logger = logging.getLogger(__name__)

#: Wrong codes allowed per minute from all callers together. A code lives
#: ten minutes, so at most 200 of a million values can be tried against it.
GUESS_BUDGET = 20
GUESS_WINDOW_S = 60

_EVERYONE = "*"


def client_key() -> str:
    """The address attempts are counted against: the one the connection
    came from, or the one the nearest proxy reported when a proxy relayed
    it. Never the left-most ``X-Forwarded-For`` entry, which is the part of
    the header the sender writes."""
    return request.remote_addr or "unknown"


def _guess_limiter() -> RateLimiter | None:
    limiter = current_app.config.get("PAIRING_GUESS_LIMITER")
    return limiter if isinstance(limiter, RateLimiter) else None


def guesses_refused() -> RateLimitResult | None:
    """The refusal to answer with when too many wrong codes have arrived
    lately, from anyone. ``None`` while guessing is still allowed."""
    limiter = _guess_limiter()
    if limiter is None:
        return None
    decision = limiter.check(_EVERYONE)
    if decision.allowed:
        return None
    logger.warning(
        "pairing: refusing codes for %ds, %d wrong ones in the last %ds (latest caller %s)",
        decision.retry_after_s,
        GUESS_BUDGET,
        GUESS_WINDOW_S,
        client_key(),
    )
    return decision


def record_wrong_code() -> None:
    """Count one wrong pairing code against the budget everyone shares."""
    limiter = _guess_limiter()
    if limiter is not None:
        limiter.record_failure(_EVERYONE)
