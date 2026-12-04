"""How often a display wakes is the display's to say (#629).

From #144 a dashboard could declare its own ``sleep_interval_s`` and a
sleeping display showing it woke on that instead. One dashboard can be on
several displays, each with its own interval and limits, so the override
was retired (#625).

What these pin: the resolution order (always-on, the device's stored
interval, the kind default) with a dashboard that still carries a stored
value on the glass, and that every surface that used to set the field now
accepts and ignores it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from flask import Flask

from app.main import REPO_ROOT, create_app
from app.state.page_store import Page

# A profile whose schema declares min 5 / max 604800 for the wake interval.
KIND = "esp32_client"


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


def _register(app: Flask, client, device_id: str) -> str:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    code = app.config["PAIRING_STORE"].issue(note="test").code
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": device_id, "kind": KIND, "panel_w": 800, "panel_h": 480}),
    )
    assert resp.status_code == 201
    return resp.get_json()["device_token"]


def _show(app: Flask, device_id: str, page: Page) -> None:
    """Put a page on the device's glass: save it, and point the latest
    render at it, which is what names the displayed page."""
    app.config["PAGE_STORE"].save(page)
    app.config["PUSH_MANAGER"]._latest_renders[device_id] = {
        "digest": "abc",
        "ext": "bin",
        "filename": "abc.bin",
        "page_id": page.id,
        "timestamp": time.time(),
    }


def _next_poll_s(client, token: str, device_id: str) -> int:
    resp = client.post(
        f"/api/v1/device/{device_id}/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({}),
    )
    assert resp.status_code == 200
    return int(resp.get_json()["next_poll_s"])


def test_a_dashboard_no_longer_changes_how_long_its_display_sleeps(app: Flask) -> None:
    """The #144 override, gone: a dashboard that still has a stored interval
    (longer or shorter) leaves the display on its own."""
    client = app.test_client()
    token = _register(app, client, "panel")
    app.config["SETTINGS_STORE"].update_section("devices", {"panel": {"sleep_interval_s": 300}})
    assert _next_poll_s(client, token, "panel") == 300

    _show(app, "panel", Page(id="agenda", name="Agenda", sleep_interval_s=86400))
    assert _next_poll_s(client, token, "panel") == 300
    _show(app, "panel", Page(id="transit", name="Transit", sleep_interval_s=120))
    assert _next_poll_s(client, token, "panel") == 300


def test_the_order_is_always_on_then_the_device_then_the_kind_default(app: Flask) -> None:
    client = app.test_client()
    token = _register(app, client, "panel")
    _show(app, "panel", Page(id="agenda", name="Agenda", sleep_interval_s=86400))
    default = (
        app.config["DEVICE_REGISTRY"].get("panel").config_schema["sleep_interval_s"]["default"]
    )
    # 3. nothing stored: the kind's default.
    assert _next_poll_s(client, token, "panel") == default
    # 2. the device's stored interval.
    app.config["SETTINGS_STORE"].update_section("devices", {"panel": {"sleep_interval_s": 1800}})
    assert _next_poll_s(client, token, "panel") == 1800
    # 1. always on: its awake cadence, whatever the sleep interval says.
    app.config["SETTINGS_STORE"].update_section(
        "devices", {"panel": {"sleep_interval_s": 1800, "always_on": True, "awake_poll_s": 10}}
    )
    assert _next_poll_s(client, token, "panel") == 10


def test_the_checkin_gap_ignores_the_dashboard_too(app: Flask) -> None:
    """``next_update`` steps a sleeper's check-ins by the same interval the
    device is told to sleep."""
    from app import next_update

    client = app.test_client()
    _register(app, client, "panel")
    _show(app, "panel", Page(id="agenda", name="Agenda", sleep_interval_s=86400))
    device = app.config["DEVICE_REGISTRY"].get("panel")
    with app.app_context():
        assert next_update._checkin_gap_s(device, None, {"sleep_interval_s": 900}) == 900.0


def test_nothing_resolves_a_wake_from_a_dashboard() -> None:
    from app import page_cadence

    assert not hasattr(page_cadence, "page_sleep_interval_s")


# -- the surfaces that used to set it ------------------------------------


def test_the_dashboards_form_ignores_the_field(app: Flask) -> None:
    """A form from a page loaded before the upgrade still posts it."""
    client = app.test_client()
    _register(app, client, "panel")
    app.config["PAGE_STORE"].save(Page(id="agenda", name="Agenda"))
    resp = client.post("/pages/agenda", data={"sleep_interval_s": "86400", "refresh_minutes": "15"})
    assert resp.status_code in (200, 302)
    page = app.config["PAGE_STORE"].get("agenda")
    assert page.sleep_interval_s is None
    assert page.refresh_minutes == 15

    # A value stored before the upgrade is kept as it was, not cleared.
    app.config["PAGE_STORE"].save(Page(id="old", name="Old", sleep_interval_s=3600))
    client.post("/pages/old", data={"sleep_interval_s": "", "refresh_minutes": "5"})
    assert app.config["PAGE_STORE"].get("old").sleep_interval_s == 3600


def test_an_agent_setting_the_interval_is_accepted_and_ignored(app: Flask) -> None:
    client = app.test_client()
    app.config["SETTINGS_STORE"].patch_section("experiments", {"mcp": True, "composer": True})
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})
    created = client.post("/api/mcp/pages", json={"name": "Agenda", "w": 800, "h": 480})
    assert created.status_code in (200, 201)
    page_id = created.get_json()["id"]

    # An older tesserae-mcp sends it with other fields: those still apply.
    patched = client.patch(
        f"/api/mcp/pages/{page_id}/canvas", json={"sleep_interval_s": 86400, "name": "Daily"}
    )
    assert patched.status_code == 200
    page = app.config["PAGE_STORE"].get(page_id)
    assert page.name == "Daily" and page.sleep_interval_s is None
    # What used to be refused as nonsense is ignored like any other value.
    for value in (None, "daily", 0, True):
        resp = client.patch(f"/api/mcp/pages/{page_id}/canvas", json={"sleep_interval_s": value})
        assert resp.status_code == 200, value
    assert app.config["PAGE_STORE"].get(page_id).sleep_interval_s is None

    # And it is no longer read back.
    assert "sleep_interval_s" not in client.get(f"/api/mcp/pages/{page_id}/canvas").get_json()
    listed = client.get("/api/mcp/pages").get_json()["pages"]
    assert all("sleep_interval_s" not in p for p in listed)


def test_the_kind_bounds_are_read_for_the_trmnl_kind_too(app: Flask) -> None:
    """The TRMNL kind declares its wake bounds under ``refresh_rate_s``."""
    from app import page_cadence

    kind = app.config["DEVICE_REGISTRY"].get("trmnl_client")
    assert kind is not None
    assert page_cadence.schema_bounds(kind) == (5, 86400)


# -- what #144 was for ----------------------------------------------------


def test_a_daily_lineup_on_a_long_sleeper_wakes_it_once_per_change(app: Flask) -> None:
    """#144's case, answered without the dashboard field: a once-daily
    dashboard used to collect 304s on a panel that woke every few minutes.
    The panel's own interval is set long, and the lineup's next change caps
    the sleep (#625, #649), so it wakes just after the change and not before.
    Real scheduler, no stub."""
    from datetime import datetime, timedelta

    from app.state.deck_model import Deck, DeckPage
    from app.tz_resolve import app_timezone

    client = app.test_client()
    token = _register(app, client, "panel")
    app.config["SETTINGS_STORE"].update_section(
        "devices", {"panel": {"sleep_interval_s": 86400, "always_on": False}}
    )
    app.config["PAGE_STORE"].save(Page(id="agenda", name="Agenda", device_ids=["panel"]))
    assert _next_poll_s(client, token, "panel") == 86400  # nothing scheduled: its own day

    with app.app_context():
        fires = datetime.now(app_timezone()) + timedelta(hours=3)
    app.config["DECK_STORE"].upsert(
        Deck(
            id="morning",
            name="Morning",
            device_ids=["panel"],
            pages=[DeckPage(page_id="agenda")],
            advance="timer",
            advance_trigger="daily",
            advance_fires_at=fires.strftime("%H:%M"),
        )
    )
    # Three hours (to the minute) plus the render margin, not the full day.
    assert 3 * 3600 - 60 <= _next_poll_s(client, token, "panel") <= 3 * 3600 + 120
