"""The one "next update" a display shows: when the server pushes, weighed
against when the display can receive (connected now, or its next check-in),
and held by quiet hours / pauses."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import next_update as nu
from app import visionect
from app.main import REPO_ROOT, create_app
from app.state.page_store import Page
from app.state.rotation_model import Rotation, RotationStep

NOW = 1_900_000_000.0
MIN = 60.0


def _compute(push: float | None, reach: nu.Reach, hold: nu.Hold | None = None) -> nu.NextUpdate:
    return nu.compute_next_update(push, reach, now=NOW, hold=hold)


@pytest.mark.parametrize("kind", ["meural", "samsung_frame"])
def test_always_on_kind_is_reachable_without_settings_or_telemetry(app: Flask, kind: str) -> None:
    device = app.config["DEVICE_REGISTRY"].get(kind)
    with app.app_context():
        reach = nu.reach_for_device(device, now=NOW)
    assert reach.mode == nu.MODE_CONNECTED
    assert not reach.live


@pytest.mark.parametrize("kind", ["meural", "samsung_frame", "esp32_client"])
@pytest.mark.parametrize("due", [False, True])
def test_lineups_header_counts_page_refresh_inside_two_hour_step(
    app: Flask, monkeypatch: pytest.MonkeyPatch, kind: str, due: bool
) -> None:
    from datetime import timedelta

    import app.deck_routes as routes
    from app.state.deck_model import Deck, DeckPage

    now = datetime(2026, 11, 17, 12, 11, 10, 500000, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return now.astimezone(tz)

    monkeypatch.setattr(routes, "datetime", Clock)
    app.config["SETTINGS_STORE"].patch_section("app", {"timezone": "UTC"})
    c = app.test_client()
    _sign_in(c)
    code = app.config["PAIRING_STORE"].issue(note="test").code
    assert (
        c.post(
            "/api/v1/device/register",
            headers={"X-Pairing-Code": code},
            json={"device_id": "panel", "kind": kind},
        ).status_code
        == 201
    )
    app.config["PAGE_STORE"].save(
        Page(id="kitchen", name="Kitchen", device_ids=["panel"], refresh_minutes=15)
    )
    app.config["DECK_STORE"].upsert(
        Deck(
            id="loop",
            name="Loop",
            device_ids=["panel"],
            pages=[DeckPage(page_id="kitchen"), DeckPage(page_id="hall")],
            advance="timer",
            advance_interval_minutes=120,
            advance_anchor="11:00",
            advance_end_at="23:00",
            advance_smart_sync=False,
        )
    )
    app.config["DECK_NAV_STORE"].set("panel", "loop", "kitchen")
    sched = app.config["SCHEDULER"]
    monkeypatch.setattr(sched, "_tz_provider", lambda: UTC)
    start = now.replace(hour=11, minute=0, second=0, microsecond=0).timestamp()
    sched._rotation_last_step["loop"] = 0
    sched._rotation_last_pushed_at["loop"] = start
    sched._rotation_last_window_start["loop"] = start
    sched._page_last_refresh["kitchen"] = (now - timedelta(minutes=20) if due else now).timestamp()
    monkeypatch.setattr(
        app.config["PUSH_MANAGER"],
        "latest_render_for",
        lambda _id: {
            "page_id": "kitchen",
            "timestamp": start,
            "digest": "same-picture",
        },
    )
    monkeypatch.setattr(
        app.config["PUSH_MANAGER"],
        "last_served_render_for",
        lambda _id: {
            "page_id": "kitchen",
            "served_at": start,
            "digest": "same-picture",
        },
    )
    if kind == "esp32_client":
        app.config["DEVICE_TELEMETRY"].record_heartbeat(
            "panel",
            received_at=now.timestamp(),
            parsed={"sleep_until": now.timestamp() + 600},
            configured_sleep_s=900,
        )

    panel = c.get("/decks/view.json?display=panel").get_json()["displays"][0]
    update = panel["next_update"]
    ticks = [t for s in panel["day"]["segments"] for t in s["ticks"] if t["next"]]
    # The always-on bar follows the header's refresh, including a due repaint.
    # Sleepers keep their existing next-lineup-step marker.
    assert len(ticks) == 1
    assert ticks[0]["minute"] == (
        (12 * 60 + 11 if due else 12 * 60 + 15) if kind != "esp32_client" else 13 * 60
    )
    if kind != "esp32_client":
        assert ticks[0]["in_sec"] == (0 if due else 229)
    if kind == "esp32_client" and due:
        # Existing sleeper behavior skips a repaint already due on the same page.
        assert update["dashboard_id"] == "hall"
        assert update["push_at_label"] == "13:00"
    else:
        assert update["dashboard_id"] == "kitchen"
        assert update["push_at_label"] == ("12:11" if due else "12:15")
        if kind != "esp32_client":
            assert update["at_epoch"] == (
                now.timestamp()
                if due
                else now.replace(minute=15, second=0, microsecond=0).timestamp()
            )
            assert panel["next_line"]["before"] == "Kitchen refreshes every 15 min · Hall at"
            assert panel["next_line"]["at"] == "13:00"
            assert panel["refreshes_today"] == 27  # six steps + seven refreshes per Kitchen visit
            if not due:
                body = c.get("/decks").get_data(as_text=True)
                status = re.search(r'<p class="lu-show .*?</p>', body).group(0)
                timing = re.search(r'<p class="lu-nextl".*?</p>', body).group(0)
                assert '<a href="/pages/kitchen">Kitchen</a>' in status
                assert '<a href="/decks/loop/edit">Loop</a>' in status
                assert '<a href="/pages/kitchen">Kitchen</a>' in timing
                assert '<a href="/pages/hall">Hall</a>' in timing
                assert "Kitchen refreshes every 15 min" in body
                assert (
                    "27 scheduled updates today: lineup steps and dashboard refresh attempts"
                    in body
                )
                assert "<span>Checked in</span>" not in body


# -- the computation ------------------------------------------------------


def test_connected_frame_gets_the_push_the_moment_it_happens() -> None:
    reach = nu.Reach(nu.MODE_CONNECTED, live=True)
    r = _compute(NOW + 20 * MIN, reach)
    assert r.at == NOW + 20 * MIN


def test_sleeping_frame_waits_for_the_first_checkin_after_the_push() -> None:
    # Check-ins every 15 min starting in 24: 24, 39, 54...
    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW + 24 * MIN, gap_s=15 * MIN)
    # Push before the next check-in: it waits for that check-in.
    assert _compute(NOW + 1 * MIN, reach).at == NOW + 24 * MIN
    # Push between two check-ins: it waits for the later one.
    assert _compute(NOW + 30 * MIN, reach).at == NOW + 39 * MIN
    # Push exactly on a check-in: that one.
    assert _compute(NOW + 39 * MIN, reach).at == NOW + 39 * MIN


def test_an_overdue_checkin_is_rolled_forward_by_the_gap() -> None:
    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW - 5 * MIN, gap_s=15 * MIN)
    assert _compute(None, reach).checkin_at == NOW + 10 * MIN


def test_sleeping_frame_without_a_checkin_estimate_gets_the_push_time() -> None:
    assert _compute(NOW + 10 * MIN, nu.Reach(nu.MODE_SLEEPS)).at == NOW + 10 * MIN
    assert _compute(NOW + 10 * MIN, nu.Reach(nu.MODE_UNKNOWN)).at == NOW + 10 * MIN


def test_nothing_scheduled_still_reports_the_next_checkin() -> None:
    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW + 24 * MIN, gap_s=15 * MIN)
    r = _compute(None, reach)
    assert r.at is None and r.checkin_at == NOW + 24 * MIN


def test_a_push_inside_a_hold_waits_for_its_end_and_then_the_checkin() -> None:
    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW + 10 * MIN, gap_s=30 * MIN)
    hold = nu.Hold(NOW + 100 * MIN, "quiet hours")
    r = _compute(NOW + 20 * MIN, reach, hold)
    assert r.held_until == NOW + 100 * MIN
    assert r.push_at == NOW + 100 * MIN
    assert r.at == NOW + 100 * MIN  # 10, 40, 70, 100: a check-in lands on the end
    connected = _compute(NOW + 20 * MIN, nu.Reach(nu.MODE_CONNECTED, live=True), hold)
    assert connected.at == NOW + 100 * MIN


def test_a_hold_with_no_end_means_no_automatic_update() -> None:
    r = _compute(NOW + 20 * MIN, nu.Reach(nu.MODE_CONNECTED), nu.Hold(None, "a pause"))
    assert r.at is None and r.held_indefinitely


def test_a_lapsed_hold_is_ignored() -> None:
    r = _compute(NOW + 20 * MIN, nu.Reach(nu.MODE_CONNECTED), nu.Hold(NOW - 5, "quiet hours"))
    assert r.at == NOW + 20 * MIN and r.held_until is None


def test_checkins_on_a_wake_alignment_grid_use_the_grid_not_a_fixed_gap() -> None:
    grid = [NOW + 10 * MIN, NOW + 20 * MIN, NOW + 50 * MIN, NOW + 60 * MIN]

    def step(after: float) -> float | None:
        return next((g for g in grid if g > after), None)

    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=grid[0], gap_s=10 * MIN, step=step)
    assert _compute(NOW + 25 * MIN, reach).at == NOW + 50 * MIN


def _tz() -> tzinfo:
    return UTC


def _say(push: float | None, reach: nu.Reach, hold: nu.Hold | None = None) -> dict[str, Any]:
    r = _compute(push, reach, hold)
    return nu.describe(r, reach, tz=_tz(), now=NOW)


def test_wording_for_connected_and_sleeping_frames() -> None:
    now = datetime.fromtimestamp(NOW, UTC)
    push = NOW + 30 * MIN
    hhmm = datetime.fromtimestamp(push, UTC).strftime("%H:%M")
    same_day = datetime.fromtimestamp(push, UTC).date() == now.date()
    prefix = "" if same_day else datetime.fromtimestamp(push, UTC).strftime("%a ")
    said = _say(push, nu.Reach(nu.MODE_CONNECTED, live=True))
    assert said["text"] == f"Next update ~{prefix}{hhmm} (frame connected, arrives right away)"
    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW + 40 * MIN, gap_s=15 * MIN)
    said = _say(push, reach)
    at = datetime.fromtimestamp(NOW + 40 * MIN, UTC)
    stamp = at.strftime("%H:%M") if at.date() == now.date() else at.strftime("%a %H:%M")
    assert said["text"] == f"Next update ~{stamp} (frame sleeps; next check-in ~{stamp})"
    assert said["when"] == f"~{stamp}"


def test_wording_when_held_and_when_nothing_is_scheduled() -> None:
    reach = nu.Reach(nu.MODE_CONNECTED, live=True)
    said = _say(NOW + 5 * MIN, reach, nu.Hold(NOW + 60 * MIN, "quiet hours"))
    assert "held until " in said["detail"] and "by quiet hours" in said["detail"]
    assert said["held"] is True
    said = _say(None, nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW + 9 * MIN, gap_s=600))
    assert said["text"].startswith("No update scheduled (frame sleeps; next check-in ~")
    assert said["when"] == ""
    said = _say(NOW + 5 * MIN, reach, nu.Hold(None, "a pause"))
    assert said["text"] == (
        "No update scheduled (automation is paused · frame connected, arrives right away)"
    )
    said = _say(NOW + 5 * MIN, reach, nu.Hold(None, "quiet hours"))
    assert said["detail"].startswith("quiet hours all week")


# -- Visionect: the observed check-in gap ---------------------------------


def test_observed_status_gap_is_the_median_of_the_recent_gaps() -> None:
    t = 1_000.0
    assert visionect.observed_status_gap_s([]) is None
    assert visionect.observed_status_gap_s([t]) is None
    # A real 32" configured for 30 min that reports every ~15.1 min.
    times = [t, t + 905, t + 1815, t + 2720]
    assert visionect.observed_status_gap_s(times) == pytest.approx(905, abs=10)
    # A reconnect's second status (a few seconds apart) is not a cadence.
    assert visionect.observed_status_gap_s([t, t + 4]) is None
    assert visionect.observed_status_gap_s([t, t + 4, t + 910]) == pytest.approx(906)


def test_status_heartbeat_prefers_the_observed_gap_to_the_configured_interval() -> None:
    from pyvisionect.packets import StatusPacket

    fields = StatusPacket(records=[(27, 30)], sentinel=0).fields()  # NextStatus 30 min
    beat = visionect.status_heartbeat(
        fields, uuid="u", connect_reason="heartbeat", interval_min=30, observed_gap_s=905.0
    )
    assert beat["next_sleep_s"] == 905  # not the configured 1800
    # Nothing observed yet: the configured interval stands.
    beat = visionect.status_heartbeat(fields, uuid="u", connect_reason="heartbeat", interval_min=30)
    assert beat["next_sleep_s"] == 1800
    # A sleep Tesserae ordered, or a frame that stays awake, still outrank it.
    ordered = visionect.status_heartbeat(
        fields, uuid="u", connect_reason="x", sleep_until=1.9e9, observed_gap_s=905.0
    )
    assert ordered["sleep_until"] == 1.9e9 and "next_sleep_s" not in ordered


# -- UI: Devices page, device page, Lineups page ---------------------------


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
    # 24-hour labels, whatever the host's locale (the Lineups page follows it).
    a.config["SETTINGS_STORE"].patch_section("app", {"locale": "en-GB"})
    for pid in ("kitchen", "hall"):
        a.config["PAGE_STORE"].save(Page(id=pid, name=pid.title()))
    return a


def _sign_in(client: Any) -> None:
    client.post("/setup", data={"password": "abcdefgh", "password_confirm": "abcdefgh"})


def _register(app: Flask, client: Any, device_id: str) -> None:
    code = app.config["PAIRING_STORE"].issue(note="test").code
    resp = client.post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": device_id, "kind": "esp32_client"}),
    )
    assert resp.status_code == 201


def _beat(app: Flask, device_id: str, *, wake_in_s: float, sleep_s: int = 900) -> None:
    now = time.time()
    app.config["DEVICE_TELEMETRY"].record_heartbeat(
        device_id,
        received_at=now,
        parsed={"sleep_until": now + wake_in_s},
        configured_sleep_s=sleep_s,
    )


def _seed_loop(app: Flask, device_id: str) -> None:
    app.config["ROTATION_STORE"].upsert(
        Rotation(
            id="loop",
            name="Kitchen loop",
            device_ids=[device_id],
            steps=[
                RotationStep(page_id="kitchen", dwell_minutes=15),
                RotationStep(page_id="hall", dwell_minutes=15),
            ],
        )
    )


def _device_page(client: Any, device_id: str) -> str:
    resp = client.get(f"/settings/devices/{device_id}")
    assert resp.status_code == 200
    return str(resp.get_data(as_text=True))


@pytest.mark.parametrize("design", ["classic", "paper"])
def test_device_page_says_when_a_sleeping_frame_gets_its_next_update(
    app: Flask, design: str
) -> None:
    app.config["SETTINGS_STORE"].update_section("app", {"ui_design": design})
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=40 * 60)  # next check-in far past the next step
    body = _device_page(client, "panel")
    assert "Next update ~" in body  # the Smart sync card's sentence
    assert "frame sleeps; next check-in ~" in body
    assert '<span class="dx-vital-k">Next update</span>' in body  # the rail's vital sign


def test_device_page_says_connected_for_a_frame_with_a_live_connection(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=24 * 60)
    monkeypatch.setattr(
        nu, "reach_for_device", lambda d, now=None: nu.Reach(nu.MODE_CONNECTED, live=True)
    )
    body = _device_page(client, "panel")
    assert "frame connected, arrives right away" in body
    assert "in 24 min" not in body  # no bogus countdown to a wake
    assert "frame sleeps" not in body


def test_lineups_page_adds_the_next_update_to_the_next_advance(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=3 * 3600)
    body = client.get("/decks").get_data(as_text=True)
    # The display header's next line says when the queued step lands: at the
    # next check-in, approximately, with the reason on hover.
    line = re.search(r'<p class="lu-nextl" title="([^"]*)">(.*?)</p>', body)
    assert line
    assert "sleeps" in line.group(1) and "check-in" in line.group(1)
    # Three hours can cross midnight. The weekday is part of that label.
    assert re.search(r"<b>~(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) )?\d\d:\d\d</b>", line.group(2))
    embedded = re.search(r'<script type="application/json" data-lu-vm>(.*?)</script>', body, re.S)
    assert embedded
    label = json.loads(embedded.group(1))["displays"][0]["next_line"]["at"]
    assert f"<b>{label}</b>" in line.group(2)
    assert re.search(r"<span>Wakes (?:at|\w{3}) ", body)


def test_lineups_card_for_a_connected_frame_arrives_right_away(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=24 * 60)
    device = app.config["DEVICE_REGISTRY"].devices["panel"]
    monkeypatch.setattr(
        nu,
        "reach_for_device",
        lambda d, now=None: (
            nu.Reach(nu.MODE_CONNECTED, live=True) if d is device else nu.Reach(nu.MODE_UNKNOWN)
        ),
    )
    body = client.get("/decks").get_data(as_text=True)
    line = re.search(r'<p class="lu-nextl" title="([^"]*)">(.*?)</p>', body)
    assert line and "connected, so it lands right away" in line.group(1)
    assert re.search(r"next at <b>\d\d:\d\d</b>", line.group(2))  # no ~: lands on time
    assert "<span>Online</span>" in body


def test_quiet_hours_hold_the_lineups_card_until_they_end(app: Flask) -> None:
    from datetime import datetime, timedelta

    now = datetime.now()
    app.config["SETTINGS_STORE"].update_section(
        "app",
        {
            "quiet_hours_enabled": True,
            "quiet_hours_start": (now - timedelta(hours=1)).strftime("%H:%M"),
            "quiet_hours_end": (now + timedelta(hours=1)).strftime("%H:%M"),
            "timezone": "system",
        },
    )
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=5 * 60)
    device = app.config["DEVICE_REGISTRY"].devices["panel"]
    with app.test_request_context("/"):
        timing = nu.DeviceTiming(device)
        assert timing.hold is not None and timing.hold.reason == "quiet hours"
        said = timing.view(time.time() + 5 * 60)
    assert said["held"] is True
    assert "held until " in said["text"] and "by quiet hours" in said["text"]
    # The update lands no earlier than the end of quiet hours.
    assert said["at"] >= timing.hold.until


def test_scheduler_reports_a_display_pause_and_the_global_pause() -> None:
    from datetime import timedelta
    from types import SimpleNamespace

    from app.scheduler import Scheduler

    now = datetime.now(UTC)
    until = now + timedelta(minutes=30)
    sched = Scheduler.__new__(Scheduler)
    sched._paused_provider = None
    sched._rotation_state_store = SimpleNamespace(
        all=lambda: {
            "a": SimpleNamespace(device_id="a", automation_pause_until=until),
            "b": SimpleNamespace(device_id="b", automation_pause_until=now - timedelta(hours=1)),
        }
    )
    assert sched.pause_hold_for_device("a", now) == (True, until)
    assert sched.pause_hold_for_device("b", now) == (False, None)
    assert sched.pause_hold_for_device("c", now) == (False, None)
    sched._paused_provider = lambda: True
    assert sched.pause_hold_for_device("c", now) == (True, None)


# -- Home Assistant: Next update + Next wake sensors -------------------------


def test_reason_phrases() -> None:
    sleepy = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW + 5 * MIN, gap_s=15 * MIN)
    live = nu.Reach(nu.MODE_CONNECTED, live=True)
    assert nu.reason_for(_compute(NOW + MIN, sleepy), sleepy) == "check-in"
    assert nu.reason_for(_compute(NOW + MIN, live), live) == "connected"
    held = _compute(NOW + MIN, live, nu.Hold(NOW + 30 * MIN, "quiet hours"))
    assert nu.reason_for(held, live) == "held by quiet hours"
    paused = _compute(NOW + MIN, live, nu.Hold(None, "a pause"))
    assert nu.reason_for(paused, live) == "held by the automation pause"
    quiet_week = _compute(NOW + MIN, live, nu.Hold(None, "quiet hours"))
    assert nu.reason_for(quiet_week, live) == "held by quiet hours"


def test_ha_state_for_a_sleeping_frame_has_a_checkin_and_a_check_in_reason(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=40 * 60)
    from app.ha_hooks import build_ha_hooks

    hooks = build_ha_hooks(app)
    assert hooks.next_update_fn is not None
    state = hooks.next_update_fn("panel")
    assert state is not None
    assert state["reason"] == "check-in" and state["mode"] == nu.MODE_SLEEPS
    assert state["checkin_at"] == pytest.approx(time.time() + 40 * 60, abs=5)
    assert state["at"] >= state["checkin_at"]  # arrives on a check-in


def test_ha_state_for_a_connected_visionect_sign_has_no_wake(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=24 * 60)  # the bogus telemetry prediction
    monkeypatch.setattr(
        nu, "reach_for_device", lambda d, now=None: nu.Reach(nu.MODE_CONNECTED, live=True)
    )
    from app.ha_hooks import build_ha_hooks

    hooks = build_ha_hooks(app)
    assert hooks.next_update_fn is not None
    state = hooks.next_update_fn("panel")
    assert state is not None
    assert state["checkin_at"] is None
    assert state["reason"] == "connected"
    assert state["at"] is not None  # the scheduled push time, not a wake


def test_ha_state_is_held_by_pause_hours(app: Flask) -> None:
    from datetime import datetime, timedelta

    now = datetime.now()
    app.config["SETTINGS_STORE"].update_section(
        "app",
        {
            "quiet_hours_enabled": True,
            "quiet_hours_start": (now - timedelta(hours=1)).strftime("%H:%M"),
            "quiet_hours_end": (now + timedelta(hours=1)).strftime("%H:%M"),
            "timezone": "system",
        },
    )
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    _beat(app, "panel", wake_in_s=5 * 60)
    from app.ha_hooks import build_ha_hooks

    hooks = build_ha_hooks(app)
    assert hooks.next_update_fn is not None
    state = hooks.next_update_fn("panel")
    assert state is not None
    assert state["reason"] == "held by quiet hours" and state["held"] is True


def test_ha_hook_is_none_for_an_unknown_display(app: Flask) -> None:
    from app.ha_hooks import build_ha_hooks

    hooks = build_ha_hooks(app)
    assert hooks.next_update_fn is not None
    assert hooks.next_update_fn("ghost") is None


def test_the_checkin_gap_is_the_cadence_not_the_last_sleep_through_quiet_hours() -> None:
    """A frame that sleeps 9.5 h through quiet hours still checks in every 30
    minutes after it wakes: stepping by the long sleep put the check-in after
    a 9:01 AM wake at 6:31 PM."""
    from types import SimpleNamespace

    import app.next_update as nu

    overnight = SimpleNamespace(last_sleep_interval_s=34203)
    plain = SimpleNamespace(config_schema={})
    defaulted = SimpleNamespace(config_schema={"sleep_interval_s": {"default": 60}})
    # What the operator set wins over the last sleep...
    assert nu._checkin_gap_s(plain, overnight, {"sleep_interval_s": 1800}) == 1800.0
    # ...then the kind's default...
    assert nu._checkin_gap_s(defaulted, overnight, {}) == 60.0
    # ...a sign's measured cadence comes first (it sets its own)...
    assert nu._checkin_gap_s(plain, overnight, {}, {"checkin_gap_s": 900.0}) == 900.0
    # ...and the last sleep only when nothing else is known.
    assert nu._checkin_gap_s(plain, overnight, None) == 34203.0
    assert nu._checkin_gap_s(plain, SimpleNamespace(), {"sleep_interval_s": True}) is None

    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=1000.0, gap_s=1800.0)
    assert nu.compute_next_update(1500.0, reach, now=0.0).at == 2800.0


def test_first_daytime_checkin_steps_by_the_cadence_after_an_overnight_hold(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    morning = datetime(2026, 1, 15, 8, 8, 30, tzinfo=UTC).timestamp()
    telemetry = app.config["DEVICE_TELEMETRY"]
    telemetry.record_heartbeat(
        "panel",
        received_at=morning - 28800,
        parsed={"next_sleep_s": 28800},
        configured_sleep_s=3600,
    )
    telemetry.note_server_directive("panel", wake_at=morning, interval_s=28800)
    app.config["SETTINGS_STORE"].patch_section("devices", {"panel": {"sleep_interval_s": 3600}})
    with app.app_context():
        reach = nu.reach_for_device(app.config["DEVICE_REGISTRY"].get("panel"), now=morning)
    assert reach.next_checkin_at == morning
    assert reach.gap_s == 3600
    # Content due after the morning wake lands on the next hourly wake.
    update = nu.compute_next_update(morning + 60, reach, now=morning)
    assert update.at == morning + 3600


def test_checkin_gap_is_the_devices_own_interval_whatever_is_on_its_glass() -> None:
    """#629: the dashboard on the glass has no say. The order is a sign's
    measured cadence, the device's stored interval, the kind default."""
    from types import SimpleNamespace

    import app.next_update as nu

    device = SimpleNamespace(id="desk", config_schema={"sleep_interval_s": {"default": 300}})
    assert nu._checkin_gap_s(device, None, {"sleep_interval_s": 900}) == 900.0
    assert nu._checkin_gap_s(device, None, {}, {"checkin_gap_s": 600.0}) == 600.0
    assert nu._checkin_gap_s(device, None, {}) == 300.0
    assert not hasattr(nu, "_page_cadence_s")


def test_a_change_after_the_next_checkin_names_both_checkins() -> None:
    # #625: a daily frame checks in tonight, the lineup fires tomorrow morning,
    # so the change arrives tomorrow night. The headline is that later
    # check-in; the detail must not call it the *next* check-in.
    day = 24 * 60 * MIN
    reach = nu.Reach(nu.MODE_SLEEPS, next_checkin_at=NOW + 11 * 60 * MIN, gap_s=day)
    push = NOW + 23 * 60 * MIN
    r = _compute(push, reach)
    assert r.next_checkin_at == NOW + 11 * 60 * MIN
    assert r.checkin_at == r.at == NOW + 11 * 60 * MIN + day

    def clock(t: float) -> str:
        return nu._clock(t, UTC, NOW)

    said = nu.describe(r, reach, tz=UTC, now=NOW)
    assert said["when"] == f"~{clock(r.at)}"
    assert said["detail"] == (
        f"frame sleeps; next check-in ~{clock(r.next_checkin_at)}, "
        f"the {clock(push)} change arrives at the check-in after it"
    )
    # A change the next check-in does collect keeps the short wording.
    soon = _compute(NOW + MIN, reach)
    assert soon.next_checkin_at == soon.checkin_at
    assert "after it" not in nu.describe(soon, reach, tz=UTC, now=NOW)["detail"]
    # Nothing scheduled: the next check-in is still the one reported.
    assert _compute(None, reach).next_checkin_at == NOW + 11 * 60 * MIN


# -- a display's own hold (#663) ---------------------------------------------


def test_next_update_names_the_end_of_a_sent_hold(app: Flask) -> None:
    """A picture sent with "Hold for" keeps the lineup off the display, and
    the display goes back to its lineup when the hold ends: that moment is
    the next update, not the step the lineup takes in the meantime."""
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")  # steps every 15 minutes
    device = app.config["DEVICE_REGISTRY"].devices["panel"]
    until = app.config["SCHEDULER"].hold_sent("panel", 90)
    with app.test_request_context("/"):
        timing = nu.DeviceTiming(device)
        assert timing.hold is not None
        assert timing.hold.reason == nu.REASON_MANUAL_HOLD and timing.hold.rejoins
        assert timing.hold.until == pytest.approx(until.timestamp())
        said = timing.view()
    assert said["held"] is True
    assert said["reason"] == "held by a manual hold"
    assert "held until " in said["text"] and "by a manual hold" in said["text"]
    # The lineup's next step is at most 15 minutes off; the update is not.
    assert said["at"] >= until.timestamp()


def test_next_update_is_unchanged_once_the_hold_is_released(app: Flask) -> None:
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    device = app.config["DEVICE_REGISTRY"].devices["panel"]
    app.config["SCHEDULER"].hold_sent("panel", 90)
    app.config["SCHEDULER"].clear_sent_hold("panel")
    with app.test_request_context("/"):
        timing = nu.DeviceTiming(device)
        assert timing.hold is None
        assert timing.view()["held"] is False


def test_a_button_hold_reads_the_same_as_a_sent_one(app: Flask) -> None:
    from datetime import timedelta

    from app.state.device_rotation_state_model import DeviceRotationState

    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    device = app.config["DEVICE_REGISTRY"].devices["panel"]
    until = datetime.now(UTC) + timedelta(minutes=40)
    app.config["DEVICE_ROTATION_STATE_STORE"].upsert(
        DeviceRotationState(device_id="panel", rotation_id="loop", override_until=until)
    )
    with app.test_request_context("/"):
        said = nu.DeviceTiming(device).view()
    assert said["reason"] == "held by a manual hold"
    assert said["at"] >= until.timestamp() - 1


def test_a_hold_waiting_for_a_sleeping_display_ends_after_its_check_in(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The display has not collected the frame, so the hold will be counted
    again from when it does: its end is told from the next check-in."""
    client = app.test_client()
    _sign_in(client)
    _register(app, client, "panel")
    _seed_loop(app, "panel")
    device = app.config["DEVICE_REGISTRY"].devices["panel"]
    now = time.time()
    checkin = now + 3 * 3600
    monkeypatch.setattr(
        nu,
        "reach_for_device",
        lambda d, now=None: nu.Reach(nu.MODE_SLEEPS, next_checkin_at=checkin, gap_s=4 * 3600),
    )
    app.config["SCHEDULER"].hold_sent("panel", 60, awaiting_digest="abc123")
    with app.test_request_context("/"):
        hold = nu.hold_for_device(device, now=now)
    assert hold is not None and hold.reason == nu.REASON_MANUAL_HOLD
    # Sixty minutes from the check-in, not from the push.
    assert hold.until == pytest.approx(checkin + 3600)


def test_the_longest_hold_still_wins() -> None:
    reach = nu.Reach(nu.MODE_CONNECTED, live=True)
    said = _say(NOW + 5 * MIN, reach, nu.Hold(NOW + 30 * MIN, nu.REASON_MANUAL_HOLD, rejoins=True))
    assert said["at"] == NOW + 30 * MIN
    assert said["held"] is True and said["reason"] == "held by a manual hold"
