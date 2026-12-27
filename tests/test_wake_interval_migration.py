"""The one-time move of a dashboard's retired wake interval onto displays
(#629, ``app/wake_interval_migration.py``).

The rule under test: **no display wakes more often than it did before the
upgrade.** A display the override reached is given the longest interval it
had been sleeping on across the dashboards it shows; a display on its kind's
default may also come down to that, an interval the operator set never does;
the dashboards' own values stay in ``pages.json`` and what each display was
on before is recorded, so the change can be undone; and a second run does
nothing.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import device_service, wake_interval_migration
from app.main import REPO_ROOT, create_app
from app.state.deck_model import Deck, DeckPage
from app.state.page_store import Page
from app.wake_interval_migration import FAILED, KEPT, LOWERED, MARKER_KEY, RAISED

# esp32_client: sleep_interval_s default 60, min 5, max 604800.
DEFAULT = 60
DAY = 86400


def _create(tmp_path: Path) -> Flask:
    a = create_app(
        testing=True,
        data_root=tmp_path,
        plugins_dir=REPO_ROOT / "plugins",
        renderers_dir=REPO_ROOT / "renderers",
        devices_dir=REPO_ROOT / "devices",
    )
    store = a.config["SETTINGS_STORE"]
    store.patch_section("app", {"onboarded": True})
    store.patch_section("auth", {"disabled": True})
    return a


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    return _create(tmp_path)


def _rest(app: Flask, device_id: str, **stored: Any) -> str:
    """A display that asks the server when to wake (REST), which is where
    the dashboard override applied. Returns its token."""
    code = app.config["PAIRING_STORE"].issue(note="t").code
    resp = app.test_client().post(
        "/api/v1/device/register",
        headers={"X-Pairing-Code": code, "Content-Type": "application/json"},
        data=json.dumps({"device_id": device_id, "kind": "esp32_client"}),
    )
    assert resp.status_code == 201
    if stored:
        app.config["SETTINGS_STORE"].patch_section("devices", {device_id: stored})
    return str(resp.get_json()["device_token"])


def _instance(app: Flask, device_id: str, kind: str) -> Any:
    with app.app_context():
        result = device_service.create_instance(
            devices=app.config["DEVICE_REGISTRY"],
            renderers=app.config["RENDERER_REGISTRY"],
            data_root=app.config["DATA_ROOT"],
            instance_id=device_id,
            kind_id=kind,
            name=device_id.capitalize(),
        )
    assert result.ok, result.error
    return result.device


def _page(app: Flask, page_id: str, interval: int | None, *device_ids: str) -> None:
    app.config["PAGE_STORE"].save(
        Page(
            id=page_id,
            name=page_id.capitalize(),
            sleep_interval_s=interval,
            device_ids=list(device_ids),
        )
    )


def _on_glass(app: Flask, device_id: str, page_id: str) -> None:
    app.config["PUSH_MANAGER"]._latest_renders[device_id] = {
        "digest": "abc",
        "ext": "bin",
        "filename": "abc.bin",
        "page_id": page_id,
        "timestamp": time.time(),
    }


def _stored(app: Flask, device_id: str, field: str = "sleep_interval_s") -> Any:
    section = app.config["SETTINGS_STORE"].get_section("devices") or {}
    return (section.get(device_id) or {}).get(field)


def _entry(record: dict[str, Any] | None, device_id: str) -> dict[str, Any] | None:
    assert record is not None
    return next((d for d in record["devices"] if d["id"] == device_id), None)


def _next_poll_s(app: Flask, token: str, device_id: str) -> int:
    resp = app.test_client().post(
        f"/api/v1/device/{device_id}/status",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps({}),
    )
    assert resp.status_code == 200
    return int(resp.get_json()["next_poll_s"])


# -- the cases of the rule ------------------------------------------------------


def test_a_default_display_takes_its_dashboards_longer_interval(app: Flask) -> None:
    """The #144 case: a once-daily dashboard on a display left on its
    one-minute default. It slept a day at a time and still does."""
    token = _rest(app, "door")
    _page(app, "agenda", DAY, "door")

    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and entry["action"] == RAISED
    assert (entry["from_s"], entry["to_s"], entry["was_default"]) == (DEFAULT, DAY, True)
    assert entry["previous"] is None  # nothing was stored: undo is "remove the key"
    assert [d["id"] for d in entry["dashboards"]] == ["agenda"]
    assert _stored(app, "door") == DAY
    assert _next_poll_s(app, token, "door") == DAY


def test_a_default_display_comes_down_to_what_it_was_already_doing(app: Flask) -> None:
    """Its only dashboard asked for less than the default, so the display
    was already waking that often: the same, not more."""
    _rest(app, "door")
    _page(app, "transit", 30, "door")

    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and entry["action"] == LOWERED
    assert (entry["from_s"], entry["to_s"]) == (DEFAULT, 30)
    assert _stored(app, "door") == 30


def test_a_stored_value_equal_to_the_default_counts_as_the_default(app: Flask) -> None:
    """Saving anything on the device card stores every field, so a stored
    default is not a choice of the operator's."""
    _rest(app, "door", sleep_interval_s=DEFAULT)
    _page(app, "transit", 30, "door")
    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and entry["action"] == LOWERED and entry["previous"] == DEFAULT


def test_a_shorter_dashboard_does_not_speed_up_a_display_that_shows_others(app: Flask) -> None:
    """Two dashboards on one display, one asking for 30 s and one asking for
    nothing. Under the second it slept its own minute; 30 s for both would
    wake it more often than before, so it stays, and the notice names the
    dashboard that is now shown less fresh."""
    _rest(app, "door")
    _page(app, "transit", 30, "door")
    _page(app, "plain", None, "door")

    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and entry["action"] == KEPT
    assert entry["to_s"] == DEFAULT and _stored(app, "door") is None
    assert [d["id"] for d in entry["less_fresh"]] == ["transit"]


def test_an_interval_the_operator_set_is_never_shortened(app: Flask) -> None:
    _rest(app, "door", sleep_interval_s=3600)
    _page(app, "transit", 120, "door")

    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and entry["action"] == KEPT and not entry["was_default"]
    assert _stored(app, "door") == 3600
    assert [d["id"] for d in entry["less_fresh"]] == ["transit"]


def test_an_interval_the_operator_set_is_still_raised_to_what_it_slept(app: Flask) -> None:
    """Flagged for sign-off in the PR: the device was set to five minutes
    and its dashboard to a day, so it woke daily. Left at five minutes it
    would wake 288 times more often than the day before the upgrade."""
    token = _rest(app, "door", sleep_interval_s=300)
    _page(app, "agenda", DAY, "door")

    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and entry["action"] == RAISED and not entry["was_default"]
    assert (entry["previous"], entry["from_s"], entry["to_s"]) == (300, 300, DAY)
    assert _next_poll_s(app, token, "door") == DAY


def test_a_dashboard_on_several_displays_decides_each_by_itself(app: Flask) -> None:
    _rest(app, "door")
    _rest(app, "hall", sleep_interval_s=7200)
    _rest(app, "desk", sleep_interval_s=900)
    _page(app, "hourly", 3600, "door", "hall", "desk")

    record = wake_interval_migration.run(app)
    door, hall, desk = (_entry(record, d) for d in ("door", "hall", "desk"))
    assert door is not None and (door["action"], door["to_s"]) == (RAISED, 3600)
    # Already sleeps longer than the dashboard asked, and the operator said so.
    assert hall is not None and (hall["action"], hall["to_s"]) == (KEPT, 7200)
    assert desk is not None and (desk["action"], desk["to_s"]) == (RAISED, 3600)
    assert [_stored(app, d) for d in ("door", "hall", "desk")] == [3600, 7200, 3600]


def test_a_display_with_several_dashboards_takes_the_longest(app: Flask) -> None:
    """A lineup's members with different intervals: the conservative one."""
    _rest(app, "door")
    _page(app, "daily", DAY, "door")
    _page(app, "hourly", 3600)
    _page(app, "quick", 120)
    app.config["DECK_STORE"].upsert(
        Deck(
            id="loop",
            name="Loop",
            device_ids=["door"],
            pages=[DeckPage(page_id="hourly"), DeckPage(page_id="quick")],
        )
    )
    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and (entry["action"], entry["to_s"]) == (RAISED, DAY)
    assert [d["id"] for d in entry["dashboards"]] == ["daily"]
    assert sorted(d["id"] for d in entry["less_fresh"]) == ["hourly", "quick"]
    assert _stored(app, "door") == DAY


def test_the_dashboard_on_the_glass_counts_though_bound_to_nothing(app: Flask) -> None:
    """A dashboard sent by hand: the display was sleeping on its interval."""
    _rest(app, "door")
    _page(app, "agenda", DAY)
    _on_glass(app, "door", "agenda")
    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and (entry["action"], entry["to_s"]) == (RAISED, DAY)


def test_an_archived_dashboard_only_counts_while_it_is_on_the_glass(app: Flask) -> None:
    _rest(app, "door")
    app.config["PAGE_STORE"].save(
        Page(id="old", name="Old", sleep_interval_s=DAY, device_ids=["door"], archived=True)
    )
    record = wake_interval_migration.run(app)
    assert record is not None and _entry(record, "door") is None
    assert _stored(app, "door") is None


def test_the_interval_is_the_one_the_display_really_slept(app: Flask) -> None:
    """A dashboard asking for one second was clamped to the kind's five."""
    _rest(app, "door")
    _page(app, "hot", 1, "door")
    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and (entry["action"], entry["to_s"]) == (LOWERED, 5)
    assert _stored(app, "door") == 5


# -- displays the override never reached ----------------------------------------


def test_displays_the_override_never_reached_are_left_alone(app: Flask) -> None:
    """An MQTT display takes its interval from its own config and never
    asked the server; an always-on one is not on the sleep grid. Both wake
    exactly as before with nothing done."""
    _instance(app, "mq", "esp32_client")  # MQTT is the default transport
    _rest(app, "tv", always_on=True, awake_poll_s=10)
    _page(app, "agenda", DAY, "mq", "tv")

    record = wake_interval_migration.run(app)
    assert record is not None and record["devices"] == []
    assert _stored(app, "mq") is None and _stored(app, "tv") is None
    # The dashboards are still told about, once.
    assert [d["id"] for d in record["dashboards"]] == ["agenda"]


def test_a_trmnl_display_is_set_through_its_own_field(app: Flask) -> None:
    device = _instance(app, "trmnl", "trmnl_client")
    default = device.config_schema["refresh_rate_s"]["default"]
    _page(app, "agenda", 21600, "trmnl")
    entry = _entry(wake_interval_migration.run(app), "trmnl")
    assert entry is not None and entry["field"] == "refresh_rate_s"
    assert (entry["action"], entry["from_s"], entry["to_s"]) == (RAISED, default, 21600)
    assert _stored(app, "trmnl", "refresh_rate_s") == 21600


def test_a_fraimic_frame_takes_the_next_interval_it_offers(app: Flask) -> None:
    """A frame's interval is one of a list, in minutes. It gets the first
    entry long enough: five hours asked, six hours set."""
    _instance(app, "hall", "fraimic")
    _page(app, "agenda", 5 * 3600, "hall")
    entry = _entry(wake_interval_migration.run(app), "hall")
    assert entry is not None and entry["field"] == "wake_interval_minutes"
    assert (entry["action"], entry["from_s"], entry["to_s"]) == (RAISED, 3600, 6 * 3600)
    assert not entry["short"]
    assert str(_stored(app, "hall", "wake_interval_minutes")) == "360"


def test_a_fraimic_frame_asked_for_longer_than_it_offers_is_flagged(app: Flask) -> None:
    """A week has no entry: the frame gets its longest, a day, and the
    record says it may wake more often than before."""
    _instance(app, "hall", "fraimic")
    _page(app, "weekly", 7 * DAY, "hall")
    entry = _entry(wake_interval_migration.run(app), "hall")
    assert entry is not None and (entry["action"], entry["to_s"]) == (RAISED, DAY)
    assert entry["short"] is True


def test_a_fraimic_frame_on_set_times_was_never_overridden(app: Flask) -> None:
    _instance(app, "hall", "fraimic")
    app.config["SETTINGS_STORE"].patch_section(
        "devices", {"hall": {"wake_mode": "times", "wake_times": "06:00"}}
    )
    _page(app, "agenda", DAY, "hall")
    record = wake_interval_migration.run(app)
    assert record is not None and record["devices"] == []


def test_a_display_whose_config_refuses_the_value_is_reported(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import ha_hooks

    _rest(app, "door")
    _page(app, "agenda", DAY, "door")
    monkeypatch.setattr(ha_hooks, "_set_device_config", lambda *_a, **_k: "Invalid config: no")
    entry = _entry(wake_interval_migration.run(app), "door")
    assert entry is not None and entry["action"] == FAILED
    assert (entry["to_s"], entry["wanted_s"]) == (DEFAULT, DAY)
    assert "Invalid config" in entry["error"]


# -- reversible, idempotent, told once ------------------------------------------


def test_nothing_is_destroyed(app: Flask, tmp_path: Path) -> None:
    _rest(app, "door", sleep_interval_s=300)
    _page(app, "agenda", DAY, "door")
    wake_interval_migration.run(app)

    # The dashboard's value is still in pages.json, and survives a save.
    page = app.config["PAGE_STORE"].get("agenda")
    assert page.sleep_interval_s == DAY
    app.config["PAGE_STORE"].save(page.model_copy(update={"name": "Renamed"}))
    on_disk = json.loads((tmp_path / "core" / "pages.json").read_text())
    stored_pages = on_disk["pages"] if isinstance(on_disk, dict) and "pages" in on_disk else on_disk
    flat = json.dumps(stored_pages)
    assert '"sleep_interval_s": 86400' in flat
    # And what the display was on before is on record.
    record = app.config["SETTINGS_STORE"].get_section("app")[MARKER_KEY]
    assert record["devices"][0]["previous"] == 300
    assert record["dashboards"] == [
        {"id": "agenda", "name": "Agenda", "interval_s": DAY, "device_ids": ["door"]}
    ]


def test_a_second_run_does_nothing(app: Flask) -> None:
    _rest(app, "door")
    _page(app, "agenda", DAY, "door")
    first = wake_interval_migration.run(app)
    assert first is not None and _stored(app, "door") == DAY

    # The operator then picks their own interval; it must stick.
    app.config["SETTINGS_STORE"].patch_section("devices", {"door": {"sleep_interval_s": 600}})
    assert wake_interval_migration.run(app) is None
    assert _stored(app, "door") == 600
    assert app.config["SETTINGS_STORE"].get_section("app")[MARKER_KEY]["at"] == first["at"]


def test_no_dashboard_with_an_interval_means_nothing_is_written(app: Flask) -> None:
    _rest(app, "door")
    _page(app, "plain", None, "door")
    assert wake_interval_migration.run(app) is None
    assert MARKER_KEY not in app.config["SETTINGS_STORE"].get_section("app")


def test_it_runs_at_startup_and_only_once(tmp_path: Path) -> None:
    """The upgrade itself: data written by the old version, then a start."""
    old = _create(tmp_path)
    token = _rest(old, "door")
    _page(old, "agenda", DAY, "door")
    assert MARKER_KEY not in old.config["SETTINGS_STORE"].get_section("app")

    upgraded = _create(tmp_path)
    record = upgraded.config["SETTINGS_STORE"].get_section("app")[MARKER_KEY]
    assert record["devices"][0]["action"] == RAISED
    assert _stored(upgraded, "door") == DAY
    assert _next_poll_s(upgraded, token, "door") == DAY

    upgraded.config["SETTINGS_STORE"].patch_section("devices", {"door": {"sleep_interval_s": 900}})
    again = _create(tmp_path)
    assert _stored(again, "door") == 900
    assert again.config["SETTINGS_STORE"].get_section("app")[MARKER_KEY]["at"] == record["at"]


def test_the_operator_is_told_once_on_the_dashboards_page(app: Flask) -> None:
    _rest(app, "door", sleep_interval_s=300)
    _rest(app, "hall", sleep_interval_s=7200)
    _page(app, "agenda", 3600, "door", "hall")
    wake_interval_migration.run(app)

    client = app.test_client()
    assert "data-wake-interval-notice" in client.get("/pages/library/").get_data(as_text=True)
    html = client.get("/pages").get_data(as_text=True)
    assert "data-wake-interval-notice" in html
    assert "now set on the display only" in html
    assert 'data-wake-notice-device="door" data-wake-notice-action="raised"' in html
    assert "now wakes every hour (was every 5 min, which you had set)" in html
    assert 'data-wake-notice-device="hall" data-wake-notice-action="kept"' in html
    assert "/settings/devices/door#timing" in html

    assert client.post("/pages/wake-interval-notice/dismiss").status_code == 302
    assert "data-wake-interval-notice" not in client.get("/pages").get_data(as_text=True)
    # Dismissing hides the note; the record stays.
    record = app.config["SETTINGS_STORE"].get_section("app")[MARKER_KEY]
    assert record["notice_dismissed"] is True and len(record["devices"]) == 2


def test_no_notice_on_an_install_that_never_used_the_field(app: Flask) -> None:
    _page(app, "plain", None)
    assert "data-wake-interval-notice" not in app.test_client().get("/pages").get_data(as_text=True)
