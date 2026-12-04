"""REST deck-cache sync endpoint tests: the manifest + frame-by-digest
endpoints, the /status deck version envelope + capability ingestion,
and displayed-page report handling on /status and /frame.

Warmed renders are injected straight into the real PushManager's deck
cache (with matching artifact files under RENDERS_DIR) so no Playwright
render runs; the warm-on-demand path itself is unit-tested against a
fake source in tests/test_deck_sync.py."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.state.deck_model import Deck, DeckLink, DeckPage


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


def _sign_in(client) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


def _register_esp32(app: Flask, client, device_id: str) -> str:
    _sign_in(client)
    code = app.config["PAIRING_STORE"].issue(note="test").code
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": device_id, "kind": "esp32_client"}),
    )
    assert resp.status_code == 201
    return resp.get_json()["device_token"]


def _bind_deck(app: Flask, device_id: str) -> Deck:
    deck = Deck(
        id="kitchen",
        name="Kitchen",
        device_ids=[device_id],
        refresh_interval_minutes=15,
        pages=[
            DeckPage(
                page_id="overview", links=[DeckLink(target_page_id="weather", button="right")]
            ),
            DeckPage(page_id="weather", links=[DeckLink(target_page_id="overview", button="left")]),
        ],
    )
    app.config["DECK_STORE"].upsert(deck)
    return deck


def _warm(app: Flask, device_id: str, page_id: str, payload: bytes) -> str:
    """Inject a warmed deck render + its artifact file, no Playwright."""
    digest = hashlib.sha256(payload).hexdigest()[:16]
    filename = f"{digest}.bin"
    (app.config["RENDERS_DIR"] / filename).write_bytes(payload)
    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._deck_renders.setdefault(device_id, {})[page_id] = {
        "digest": digest,
        "ext": "bin",
        "filename": filename,
    }
    return digest


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _post_status(client, device_id: str, token: str, body: dict[str, Any]):
    return client.post(
        f"/api/v1/device/{device_id}/status", headers=_auth(token), data=json.dumps(body)
    )


CAP = {"deck_cache": {"schema": 1, "capacity_bytes": 7_900_000}}


# -- manifest ------------------------------------------------------------


def test_deck_manifest_requires_token(app: Flask) -> None:
    client = app.test_client()
    _register_esp32(app, client, "frame01")
    resp = client.get("/api/v1/device/frame01/deck")
    assert resp.status_code == 401


def test_deck_manifest_204_when_no_deck_bound(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    resp = client.get("/api/v1/device/frame01/deck", headers=_auth(token))
    assert resp.status_code == 204


def test_deck_manifest_returns_pages_digests_and_links(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    _bind_deck(app, "frame01")
    d_overview = _warm(app, "frame01", "overview", b"frame-overview")
    d_weather = _warm(app, "frame01", "weather", b"frame-weather")

    resp = client.get("/api/v1/device/frame01/deck", headers=_auth(token))
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["deck_id"] == "kitchen"
    assert body["entry_page_id"] == "overview"
    assert len(body["version"]) == 16
    pages = {p["page_id"]: p for p in body["pages"]}
    assert pages["overview"]["digest"] == d_overview
    assert pages["overview"]["bytes"] == len(b"frame-overview")
    assert pages["overview"]["ttl_s"] == 900
    assert pages["overview"]["links"] == [
        {"button": "right", "zone": None, "target_page_id": "weather"},
        # Default prev-in-order fill for the silent "left" (2 pages, wraps).
        {"button": "left", "zone": None, "target_page_id": "weather"},
        # Swipe mirror of the explicit right link + the paging default.
        {"swipe": "right", "zone": None, "target_page_id": "weather"},
        {"swipe": "left", "zone": None, "target_page_id": "weather"},
    ]
    assert pages["weather"]["digest"] == d_weather


# -- frame by digest -------------------------------------------------------


def test_deck_frame_serves_bytes_by_digest(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    _bind_deck(app, "frame01")
    digest = _warm(app, "frame01", "overview", b"frame-overview")

    resp = client.get(f"/api/v1/device/frame01/deck/frame/{digest}", headers=_auth(token))
    assert resp.status_code == 200
    assert resp.data == b"frame-overview"
    assert resp.headers["ETag"] == f'"{digest}"'
    assert "immutable" in resp.headers.get("Cache-Control", "")
    # send_file keeps the artifact handle open until the response is
    # closed; the test client never closes it for us, and the suite
    # escalates the ResourceWarning to an error.
    resp.close()


def test_deck_frame_404_on_unknown_digest(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    _bind_deck(app, "frame01")
    _warm(app, "frame01", "overview", b"frame-overview")

    resp = client.get(f"/api/v1/device/frame01/deck/frame/{'0' * 16}", headers=_auth(token))
    assert resp.status_code == 404


def test_deck_frame_404_when_no_deck(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    resp = client.get(f"/api/v1/device/frame01/deck/frame/{'0' * 16}", headers=_auth(token))
    assert resp.status_code == 404


# -- /status envelope + capability ------------------------------------------


def test_status_carries_deck_version_for_capable_device(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    _bind_deck(app, "frame01")
    _warm(app, "frame01", "overview", b"frame-overview")
    _warm(app, "frame01", "weather", b"frame-weather")

    resp = _post_status(client, "frame01", token, {**CAP, "battery_mv": 4000})
    assert resp.status_code == 200
    version = resp.get_json()["deck"]["version"]

    manifest = client.get("/api/v1/device/frame01/deck", headers=_auth(token)).get_json()
    assert manifest["version"] == version


def test_status_omits_deck_without_capability_or_deck(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    # Capability but no deck bound.
    assert "deck" not in _post_status(client, "frame01", token, dict(CAP)).get_json()
    # Deck bound but no capability on this beat.
    _bind_deck(app, "frame01")
    assert "deck" not in _post_status(client, "frame01", token, {"battery_mv": 1}).get_json()


def test_capability_is_current_state_not_sticky(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")

    _post_status(client, "frame01", token, dict(CAP))
    entry = app.config["DEVICE_STATUS"]["frame01"]
    assert entry["deck_cache"] == {"schema": 1, "capacity_bytes": 7_900_000}

    # Next beat omits it (card pulled): capability disappears.
    _post_status(client, "frame01", token, {"battery_mv": 4000})
    assert "deck_cache" not in app.config["DEVICE_STATUS"]["frame01"]


# -- displayed-page reports ---------------------------------------------------


def test_status_deck_page_report_updates_nav_position(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    deck = _bind_deck(app, "frame01")

    resp = _post_status(client, "frame01", token, {**CAP, "deck_page_id": "weather"})
    assert resp.status_code == 200
    nav = app.config["DECK_NAV_STORE"].get("frame01")
    assert nav is not None
    assert (nav["deck_id"], nav["page_id"]) == (deck.id, "weather")


def test_deck_page_report_ignores_unknown_page(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    _bind_deck(app, "frame01")

    _post_status(client, "frame01", token, {**CAP, "deck_page_id": "not_in_deck"})
    assert app.config["DECK_NAV_STORE"].get("frame01") is None


def test_frame_query_deck_page_report_updates_nav_position(app: Flask) -> None:
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    deck = _bind_deck(app, "frame01")

    # No frame pushed yet -> 204, but the report must still land.
    resp = client.get(
        "/api/v1/device/frame01/frame?deck_page_id=weather",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 204
    nav = app.config["DECK_NAV_STORE"].get("frame01")
    assert nav is not None
    assert (nav["deck_id"], nav["page_id"]) == (deck.id, "weather")


def test_frame_wake_serves_ready_frame_and_queues_priority_change(app: Flask):
    from datetime import UTC, datetime

    from app.state.conditions import Condition
    from app.state.page_store import Page

    app.config["SCHEDULER"].stop()
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    for pid in ("print", "photos"):
        app.config["PAGE_STORE"].save(Page(id=pid, name=pid, device_ids=["frame01"]))
    app.config["DECK_STORE"].upsert(
        Deck(
            id="printer",
            name="Printer",
            device_ids=["frame01"],
            advance="timer",
            advance_mode="priority",
            advance_min_hold_minutes=30,
            advance_smart_sync=True,
            pages=[
                DeckPage(
                    page_id="print",
                    conditions=[
                        Condition(
                            source_kind="ha_entity",
                            source_id="sensor.printer",
                            operator="==",
                            value="running",
                        )
                    ],
                ),
                DeckPage(page_id="photos"),
            ],
        )
    )
    _warm(app, "frame01", "photos", b"photos")
    print_digest = _warm(app, "frame01", "print", b"print")
    manager = app.config["PUSH_MANAGER"]
    assert manager.promote_deck_page("frame01", "photos")
    app.config["DECK_NAV_STORE"].set("frame01", "printer", "photos")
    app.config["CONDITION_EVALUATOR"]._ha_get_states = lambda: [
        {"entity_id": "sensor.printer", "state": "running"}
    ]
    response = client.get("/api/v1/device/frame01/frame", headers=_auth(token))
    assert response.status_code == 200
    assert app.config["DECK_NAV_STORE"].current_page("frame01", "printer") == "photos"
    app.config["SCHEDULER"]._priority_pass(datetime.now(UTC))
    response = client.get("/api/v1/device/frame01/frame", headers=_auth(token))
    assert response.get_json()["render_id"] == print_digest
    assert app.config["DECK_NAV_STORE"].current_page("frame01", "printer") == "print"


# -- local-nav reconciliation (touch/poll against deck-painted frames) --------


def _bind_deck_with_regions(app: Flask, device_id: str) -> str:
    """Deck bound to the device with page p2 warmed, its composition
    carrying one touch region. Returns p2's frame digest."""
    _bind_deck(app, device_id)  # pages: overview, weather
    digest = _warm(app, device_id, "weather", b"deck-frame-weather")
    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._deck_renders[device_id]["weather"]["composition_digest"] = "e" * 16
    from app.touch_regions import save_regions

    save_regions(
        app.config["RENDERS_DIR"],
        "e" * 16,
        [{"x": 10, "y": 10, "w": 200, "h": 100, "tap": "refresh", "invalid": [], "dangling": []}],
    )
    return digest


def test_touch_on_deck_painted_frame_dispatches_not_stale(app: Flask) -> None:
    """Deck local nav: the panel shows an SD-painted frame the server
    never served via /frame. A touch echoing that digest must hit-test
    against it (and promote it), not drop as stale."""
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    # A live frame exists from an earlier push, digest differs from glass.
    app.config["PUSH_MANAGER"]._latest_renders["frame01"] = {
        "digest": "0" * 16,
        "ext": "bin",
        "filename": "old.bin",
        "composition_digest": "f" * 16,
    }
    deck_digest = _bind_deck_with_regions(app, "frame01")

    resp = client.get(
        f"/api/v1/device/frame01/frame?touch_x0=20&touch_y0=20&touch_digest={deck_digest}"
        "&touch_event_id=5",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code in (200, 304)
    # The stroke landed: the live slot is now the deck frame (promoted),
    # and the nav store points at the page on glass.
    latest = app.config["PUSH_MANAGER"].latest_render_for("frame01")
    assert latest is not None and latest["digest"] == deck_digest
    nav = app.config["DECK_NAV_STORE"].get("frame01")
    assert nav is not None and nav["page_id"] == "weather"


def test_deck_report_promotes_so_poll_304s(app: Flask) -> None:
    """After local nav + report, a routine conditional poll must 304
    against the deck frame instead of serving the stale pre-nav frame
    (which would repaint the panel backwards)."""
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    app.config["PUSH_MANAGER"]._latest_renders["frame01"] = {
        "digest": "0" * 16,
        "ext": "bin",
        "filename": "old.bin",
        "composition_digest": "f" * 16,
    }
    deck_digest = _bind_deck_with_regions(app, "frame01")

    resp = _post_status(client, "frame01", token, {"deck_page_id": "weather"})
    assert resp.status_code == 200
    latest = app.config["PUSH_MANAGER"].latest_render_for("frame01")
    assert latest is not None and latest["digest"] == deck_digest

    poll = client.get(
        "/api/v1/device/frame01/frame",
        headers={
            "Authorization": f"Bearer {token}",
            "If-None-Match": f'"{deck_digest}"',
        },
    )
    assert poll.status_code == 304


def test_unknown_digest_still_stale(app: Flask) -> None:
    """A digest matching neither the live slot nor any deck render is
    still dropped as stale (the original guard stands)."""
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    app.config["PUSH_MANAGER"]._latest_renders["frame01"] = {
        "digest": "0" * 16,
        "ext": "bin",
        "filename": "old.bin",
        "composition_digest": "f" * 16,
    }
    _bind_deck_with_regions(app, "frame01")

    resp = client.get(
        f"/api/v1/device/frame01/frame?touch_x0=20&touch_y0=20&touch_digest={'9' * 16}"
        "&touch_event_id=6",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code in (200, 304)
    # Live slot untouched: the stroke was stale, nothing promoted.
    latest = app.config["PUSH_MANAGER"].latest_render_for("frame01")
    assert latest is not None and latest["digest"] == "0" * 16


def test_deck_report_never_reverts_a_fresh_push(app: Flask) -> None:
    """The race that ate pushed dashboards: push a new frame, then the
    deck-bound panel heartbeats deck_page_id for the OLD page still on
    its glass. The report must record nav position but NOT promote the
    older deck frame over the pending push."""
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    deck_digest = _bind_deck_with_regions(app, "frame01")
    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._deck_renders["frame01"]["weather"]["timestamp"] = 1000.0
    # A fresh push lands AFTER the deck frame was warmed.
    push_mgr._latest_renders["frame01"] = {
        "digest": "1" * 16,
        "ext": "bin",
        "filename": "new.bin",
        "composition_digest": "f" * 16,
        "timestamp": 2000.0,
    }

    resp = _post_status(client, "frame01", token, {"deck_page_id": "weather"})
    assert resp.status_code == 200
    # Nav position recorded, but the push survives in the live slot.
    assert app.config["DECK_NAV_STORE"].get("frame01")["page_id"] == "weather"
    latest = push_mgr.latest_render_for("frame01")
    assert latest["digest"] == "1" * 16

    # And a touch on the stale glass still dispatches (hit-tests the
    # deck frame) without reverting the pending push either.
    touch = client.get(
        f"/api/v1/device/frame01/frame?touch_x0=20&touch_y0=20&touch_digest={deck_digest}"
        "&touch_event_id=9",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert touch.status_code in (200, 304)
    assert push_mgr.latest_render_for("frame01")["digest"] == "1" * 16


def test_deck_report_still_promotes_when_not_older(app: Flask) -> None:
    """Steady state (local nav, no pending push): the reported deck
    frame is newer than the live slot and promotion proceeds."""
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    deck_digest = _bind_deck_with_regions(app, "frame01")
    push_mgr = app.config["PUSH_MANAGER"]
    push_mgr._deck_renders["frame01"]["weather"]["timestamp"] = 3000.0
    push_mgr._latest_renders["frame01"] = {
        "digest": "1" * 16,
        "ext": "bin",
        "filename": "old.bin",
        "composition_digest": "f" * 16,
        "timestamp": 2000.0,
    }
    _post_status(client, "frame01", token, {"deck_page_id": "weather"})
    assert push_mgr.latest_render_for("frame01")["digest"] == deck_digest


# -- "When requested" (#642) ---------------------------------------------


def _bind_on_request_deck(app: Flask, device_id: str) -> Deck:
    deck = _bind_deck(app, device_id).model_copy(
        update={"refresh_interval_minutes": 0, "render_on_request": True}
    )
    app.config["DECK_STORE"].upsert(deck)
    return deck


def test_a_lineup_drawn_when_requested_is_not_offered_for_caching(app: Flask, monkeypatch) -> None:
    """Its presses must reach the server, so a caching device gets no deck:
    no version on /status, 204 from the manifest, and nothing is rendered."""
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    _bind_on_request_deck(app, "frame01")
    warmed: list[str] = []
    monkeypatch.setattr(
        app.config["PUSH_MANAGER"],
        "warm_deck_page",
        lambda page_id, device_id, **_kw: warmed.append(page_id) or False,
    )

    resp = _post_status(client, "frame01", token, {**CAP, "battery_mv": 4000})
    assert "deck" not in resp.get_json()
    assert client.get("/api/v1/device/frame01/deck", headers=_auth(token)).status_code == 204
    assert warmed == []


def test_a_device_still_painting_from_an_old_cache_is_told_to_drop_it(app: Flask) -> None:
    """A device that synced the lineup before it was set to "When requested"
    reports the page it painted locally; that beat carries a deck version so
    it fetches the manifest and meets the 204."""
    client = app.test_client()
    token = _register_esp32(app, client, "frame01")
    _bind_on_request_deck(app, "frame01")

    resp = _post_status(
        client, "frame01", token, {**CAP, "battery_mv": 4000, "deck_page_id": "weather"}
    )
    assert resp.get_json()["deck"]["version"]
    assert client.get("/api/v1/device/frame01/deck", headers=_auth(token)).status_code == 204
