"""Guessing a pairing code: the limits a caller can't talk its way round.

A pairing code is six digits. The per-caller limit keys on an address,
and a caller on the local network may send ``X-Forwarded-For`` (a reverse
proxy has to be able to), so it can name a new address on every request.
These tests hold the server to the count that ignores the address, on
both endpoints that take a code, and to the stricter check on a
post-login ``next``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import pairing_guard
from app.main import REPO_ROOT, create_app
from app.settings._shared import safe_next
from app.state.rate_limiter import RateLimiter

_CLIENT = {
    "name": "Test iPhone",
    "platform": "ios",
    "app_version": "0.1.0",
    "installation_id": "A1B2C3D4-E5F6-47A8-9012-3456789ABCDE",
}


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    a = create_app(
        testing=False,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    a.config["TESTING"] = True
    return a


def _register(client: Any, code: str, *, forwarded_for: str | None = None) -> Any:
    headers = {"X-Pairing-Code": code, "Content-Type": "application/json"}
    if forwarded_for is not None:
        headers["X-Forwarded-For"] = forwarded_for
    return client.post(
        "/api/v1/device/register",
        headers=headers,
        data=json.dumps({"device_id": "guess_dev", "kind": "pico_bin_client"}),
    )


def _pair(client: Any, code: str, *, forwarded_for: str | None = None) -> Any:
    headers = {} if forwarded_for is None else {"X-Forwarded-For": forwarded_for}
    return client.post(
        "/api/app/v1/pair",
        data=json.dumps({"code": code, "client": _CLIENT}),
        content_type="application/json",
        headers=headers,
    )


# -- the limiter's two new calls ----------------------------------------


def test_check_does_not_spend_an_attempt() -> None:
    limiter = RateLimiter(max_attempts=2, window_s=60)
    for _ in range(10):
        assert limiter.check("k").allowed is True
    limiter.record_failure("k")
    assert limiter.check("k").remaining == 1
    limiter.record_failure("k")
    refused = limiter.check("k")
    assert refused.allowed is False
    assert refused.retry_after_s > 0


# -- device registration ------------------------------------------------


def test_register_guesses_are_capped_whatever_address_the_caller_names(app: Flask) -> None:
    """The reported attack: a new ``X-Forwarded-For`` on every request gave
    every guess a bucket of its own, so the cap was never reached."""
    client = app.test_client()
    statuses = [
        _register(client, f"{n:06d}", forwarded_for=f"203.0.113.{n}").status_code
        for n in range(pairing_guard.GUESS_BUDGET + 5)
    ]
    assert statuses[: pairing_guard.GUESS_BUDGET] == [403] * pairing_guard.GUESS_BUDGET
    assert statuses[pairing_guard.GUESS_BUDGET :] == [429] * 5


def test_register_refuses_the_right_code_while_guessing_is_shut(app: Flask) -> None:
    """Once the budget is spent the code is not looked at, so a guess that
    happens to be right gets nothing and the code is not used up."""
    client = app.test_client()
    code = app.config["PAIRING_STORE"].issue(note="t").code
    wrong = "000000" if code != "000000" else "111111"
    for n in range(pairing_guard.GUESS_BUDGET):
        _register(client, wrong, forwarded_for=f"203.0.113.{n}")
    resp = _register(client, code, forwarded_for="198.51.100.7")
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) > 0
    # The window passing lets the same code through: it was never consumed.
    app.config["PAIRING_GUESS_LIMITER"] = RateLimiter(max_attempts=5, window_s=60)
    assert _register(client, code, forwarded_for="198.51.100.7").status_code == 201


def test_register_keys_the_caller_on_the_nearest_proxy_entry(app: Flask) -> None:
    """Behind a real proxy the header is ``<what the client wrote>, <what
    the proxy saw>``. The bucket follows the last entry; the first is the
    client's to invent."""
    app.config["REGISTER_RATE_LIMITER"] = RateLimiter(max_attempts=3, window_s=60)
    app.config["PAIRING_GUESS_LIMITER"] = RateLimiter(max_attempts=1000, window_s=60)
    client = app.test_client()
    statuses = [
        _register(client, "000000", forwarded_for=f"10.0.0.{n}, 198.51.100.7").status_code
        for n in range(5)
    ]
    assert statuses == [403, 403, 403, 429, 429]


def test_a_malformed_register_does_not_spend_the_shared_budget(app: Flask) -> None:
    """Only a wrong code counts. A request that never reaches the code
    check must not be a way to shut pairing for everyone."""
    app.config["REGISTER_RATE_LIMITER"] = RateLimiter(max_attempts=1000, window_s=60)
    client = app.test_client()
    for _ in range(pairing_guard.GUESS_BUDGET + 5):
        resp = client.post(
            "/api/v1/device/register",
            headers={"X-Pairing-Code": "000000", "Content-Type": "application/json"},
            data=json.dumps({"device_id": "x", "kind": "no_such_kind"}),
        )
        assert resp.status_code == 400
    code = app.config["PAIRING_STORE"].issue(note="t").code
    assert _register(client, code).status_code == 201


# -- companion pairing --------------------------------------------------


def test_companion_pair_is_rate_limited_per_caller(app: Flask) -> None:
    """The reported gap: this endpoint had no limit at all."""
    app.config["COMPANION_PAIR_RATE_LIMITER"] = RateLimiter(max_attempts=3, window_s=60)
    client = app.test_client()
    statuses = [_pair(client, "000000").status_code for _ in range(5)]
    assert statuses == [400, 400, 400, 429, 429]
    refused = _pair(client, "000000")
    assert refused.get_json()["error"]["code"] == "temporarily_unavailable"
    assert int(refused.headers["Retry-After"]) > 0


def test_companion_pair_guesses_are_capped_whatever_address_the_caller_names(
    app: Flask,
) -> None:
    client = app.test_client()
    code = app.config["COMPANION_PAIRING_STORE"].issue(note="t").code
    wrong = "000000" if code != "000000" else "111111"
    statuses = [
        _pair(client, wrong, forwarded_for=f"203.0.113.{n}").status_code
        for n in range(pairing_guard.GUESS_BUDGET)
    ]
    assert statuses == [400] * pairing_guard.GUESS_BUDGET
    # Shut now, for the right code too, and no token comes back.
    resp = _pair(client, code, forwarded_for="198.51.100.7")
    assert resp.status_code == 429
    assert "token" not in resp.get_json()


def test_wrong_codes_on_one_endpoint_shut_the_other(app: Flask) -> None:
    """One budget for both: the count is of wrong codes, wherever they were
    sent, so two kinds of code out at once do not mean twice the guesses."""
    client = app.test_client()
    for n in range(pairing_guard.GUESS_BUDGET):
        _pair(client, "000000", forwarded_for=f"203.0.113.{n}")
    assert _register(client, "000000", forwarded_for="198.51.100.7").status_code == 429


def test_a_good_companion_pair_clears_the_callers_misses(app: Flask) -> None:
    app.config["COMPANION_PAIR_RATE_LIMITER"] = RateLimiter(max_attempts=3, window_s=60)
    client = app.test_client()
    code = app.config["COMPANION_PAIRING_STORE"].issue(note="t").code
    wrong = "000000" if code != "000000" else "111111"
    assert _pair(client, wrong).status_code == 400
    assert _pair(client, wrong).status_code == 400
    assert _pair(client, code).status_code == 201
    assert [_pair(client, wrong).status_code for _ in range(3)] == [400, 400, 400]


# -- the post-login redirect --------------------------------------------


@pytest.mark.parametrize(
    "target",
    [
        "/\t/evil.example",  # Werkzeug drops the tab: Location: //evil.example
        "/\n/evil.example",
        "/\r/evil.example",
        "/\\evil.example",  # browsers read a backslash as a slash
        "/%09/evil.example",
        "/%5Cevil.example",
        "//evil.example",
        "https://evil.example/",
        "evil.example",
        "/ok\x7f",
        "",
        None,
    ],
)
def test_safe_next_refuses_anything_but_a_plain_local_path(app: Flask, target: str | None) -> None:
    with app.test_request_context("/login"):
        assert safe_next(target) == "/settings"


@pytest.mark.parametrize("target", ["/", "/dashboards", "/settings/devices?tab=2#top"])
def test_safe_next_keeps_a_local_path(app: Flask, target: str) -> None:
    with app.test_request_context("/login"):
        assert safe_next(target) == target


def test_login_with_a_tab_in_next_stays_on_this_server(app: Flask) -> None:
    """End to end, as reported: a ``next`` of ``/<tab>/evil.example``, on
    the form a sign-in posts and on the link a signed-in visitor follows."""
    client = app.test_client()
    client.post("/setup", data={"password": "initialpass", "password_confirm": "initialpass"})
    signed_in = client.get("/login?next=/%09/evil.example")
    with client.session_transaction() as sess:
        sess.clear()
    posted = client.post("/login", data={"password": "initialpass", "next": "/\t/evil.example"})
    for resp in (signed_in, posted):
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/settings")
