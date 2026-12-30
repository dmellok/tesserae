"""The self-hosted home, navigation and explicitly targeted dashboard sends."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from flask import Flask

from app.lineups_view import SAMPLE_NOW, build_view, sample_inputs
from app.main import create_app
from app.state.page_store import Cell, Page


@pytest.fixture
def app(tmp_path: Path) -> Flask:
    return create_app(testing=True, data_root=tmp_path)


def register(app: Flask, *ids: str) -> None:
    client = app.test_client()
    for did in ids:
        response = client.post(
            "/settings/devices/add",
            data={
                "kind": "esp32_client",
                "id": did,
                "name": did.title(),
                "panel_preset": "inky_13_3",
            },
        )
        assert response.status_code == 302
        assert app.config["DEVICE_REGISTRY"].get(did)


def test_empty_home_and_management_links_under_ingress(app: Flask) -> None:
    client = app.test_client()
    prefix = "/api/hassio_ingress/demo"
    for path, links in [
        (
            "/displays",
            [
                "/settings/devices?add=1#add-device-panel",
                "/settings/devices/usb",
                "/pages/library/",
                "/history",
                "/decks",
            ],
        ),
        ("/pages/library/", ["/pages/library/?create=1", "/pages?tab=archived", "/pages"]),
        ("/settings/find", ["/settings/system#backups", "/settings/system#authentication"]),
        ("/send?dashboard=", ["/pages/library/?create=1"]),
    ]:
        resp = client.get(path, environ_overrides={"SCRIPT_NAME": prefix})
        assert resp.status_code == 200
        for link in links:
            assert f'href="{prefix}{link}"' in resp.text
        assert "maximum-scale=1" not in resp.text
    app.config["SETTINGS_STORE"].patch_section("app", {"mobile_zoom_lock": True})
    assert "maximum-scale=1" in client.get("/displays").text


def test_managers_and_library_coexist(app: Flask) -> None:
    register(app, "office", "desk")
    store = app.config["PAGE_STORE"]
    store.save(
        Page(
            id="news",
            name="Daily news",
            device_ids=["office", "desk"],
            cells=[Cell(id="clock", plugin="clock", x=0, y=0, w=1, h=1)],
        )
    )
    store.save(Page(id="archived", name="Archived copy", archived=True))
    client = app.test_client()
    home = client.get("/displays").text
    assert home.count('class="cx-item"') == 2
    assert 'href="/send?device=desk"' in home
    assert 'href="/settings/devices/office"' in home
    assert "Never seen" in home
    library = client.get("/pages/library/").text
    assert library.count('class="cx-item"') == 1
    assert "Daily news" in library and "Archived copy" not in library
    assert "clock" in library.lower() and 'href="/send?dashboard=news"' in library
    for body in [home, library]:
        assert 'data-layout="list"' in body and 'data-layout="grid"' in body
    manager = client.get("/pages?view=groups").text
    assert "data-dashtable" in manager and "/pages/library/?create=1" in manager
    assert "Archived copy" in client.get("/pages?tab=archived").text
    assert "data-add-panel" in client.get("/settings/devices").text


def test_review_sends_only_selected_linked_displays(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    register(app, "office", "desk", "hall")
    store = app.config["PAGE_STORE"]
    page = Page(id="news", name="Daily news", device_ids=["office", "desk"])
    store.save(page)
    client = app.test_client()
    review = client.get("/send?dashboard=news&device=desk").text
    assert 'name="device_id" value="desk" checked' in review
    assert 'name="device_id" value="office" checked' not in review
    assert 'name="device_id" value="hall"' not in review
    push = MagicMock()
    monkeypatch.setattr(app.config["PUSH_MANAGER"], "push", push)
    resp = client.post("/send/dashboard", data={"page_id": "news", "device_id": "desk"})
    assert resp.location == "/history"
    push.assert_called_once_with(
        "news", device_ids={"desk"}, bypass_coalesce=True, force_publish=True
    )
    assert store.get("news").device_ids == ["office", "desk"]
    push.reset_mock()
    for ids in [[], ["desk", "hall"], ["unknown"], [""]]:
        resp = client.post("/send/dashboard", data={"page_id": "news", "device_id": ids})
        assert resp.location == "/send?dashboard=news"
    for changes in [{"device_ids": ["office"]}, {"archived": True}, {"device_ids": []}]:
        store.save(page.model_copy(update=changes))
        client.post("/send/dashboard", data={"page_id": "news", "device_id": "desk"})
        assert (
            'name="device_id" value="office" checked'
            not in client.get("/send?dashboard=news&device=desk").text
        )
    push.assert_not_called()


def test_unassigned_lineups_do_not_claim_delivery() -> None:
    displays, dashboards = sample_inputs()
    schedules = [lineup for display in displays for lineup in display.lineups if lineup.enabled]
    view = build_view([], dashboards, now=SAMPLE_NOW, unassigned=schedules)
    assert view.unassigned
    for row in view.unassigned:
        assert row.status_label == "Unassigned"
        assert not row.live_now and not row.progress and not row.holding and not row.next_run
        assert all(
            not (step.queued or step.on_screen or step.current or step.next) for step in row.steps
        )


@pytest.mark.parametrize("design", ["paper", "classic"])
@pytest.mark.parametrize(
    ("settings", "offer"),
    [
        ({}, True),
        ({"online_features": False}, True),
        ({"online_features": True}, False),
        ({"online_features": "on"}, False),
        ({"check_firmware_updates": True}, False),
        ({"check_firmware_updates": True, "online_features": False}, True),
        ({"online_features": False, "online_features_prompt_dismissed": True}, False),
    ],
)
def test_invitations_respect_the_effective_install_preference(
    app: Flask, monkeypatch: pytest.MonkeyPatch, design: str, settings: dict, offer: bool
) -> None:
    monkeypatch.setattr("app.online.is_ephemeral", lambda: False)
    store = app.config["SETTINGS_STORE"]
    store.patch_section("app", {"ui_design": design, "onboarded": True, **settings})
    client = app.test_client()
    home = client.get("/displays").text
    assert ("Count me in" in home) is offer
    assert ("nav-sharing-phone" in home) is (offer and design == "paper")
    welcome = client.get("/onboarding/welcome").text
    assert ('href="/onboarding/share"' in welcome) is offer
    assert "topbar-optin" not in welcome
    share = client.get("/onboarding/share")
    if offer:
        assert "Yes, count me in" in share.text
        assert "topbar-optin" not in share.text
    else:
        assert share.location == "/onboarding/timezone"


def test_decline_persists_and_settings_still_work(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.online.is_ephemeral", lambda: False)
    kick = MagicMock()
    monkeypatch.setattr("app.heartbeat.kick", kick)
    client = app.test_client()
    client.post("/onboarding/skip")
    assert "Count me in" in client.get("/displays").text
    path = "/settings/system/online-features/toggle"
    client.post(path, data={"online_features": "0", "from_prompt": "1", "next": "/displays"})
    assert "Count me in" not in app.test_client().get("/displays").text
    client.post(path, data={"online_features": "1", "from_prompt": "1"})
    kick.assert_not_called()
    client.post(path, data={"online_features": "1"})
    kick.assert_called_once()
    assert "Count me in" not in client.get("/settings/system").text
    client.post(path, data={"online_features": "0", "from_prompt": "1"})
    assert app.config["SETTINGS_STORE"].get_section("app")["online_features"] is True


def test_list_rename_does_not_rewrite_device_config(app: Flask) -> None:
    register(app, "office")
    client = app.test_client()
    device = app.config["DEVICE_REGISTRY"].get("office")
    url = "/settings/devices/office/rename"
    before = device.manifest.copy()
    for invalid in (" ", "x" * 65):
        assert not client.post(url, data={"device_name": invalid}).get_json()["ok"]
        assert device.manifest == before
    assert (
        client.post("/settings/devices/unknown/rename", data={"device_name": "Desk"}).status_code
        == 404
    )
    response = client.post(url, data={"device_name": " Desk ", "panel_w": "123"})
    assert response.get_json() == {"name": "Desk", "ok": True}
    assert device.manifest == {**before, "name": "Desk"}


def test_editor_usage_excludes_redirects_errors_and_identifiers(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import heartbeat, online

    monkeypatch.setattr(online, "online_enabled", lambda _: True)
    client = app.test_client()
    assert client.get("/pages/library/").status_code == 200
    assert client.get("/decks/new").status_code == 200
    assert client.get("/pages/missing").status_code == 404
    assert client.head("/agent").status_code == 200
    assert heartbeat._pending(app) == {"dashboard_library", "lineup_editor"}


def test_queued_frame_is_not_the_last_fetched_dashboard(app: Flask) -> None:
    from types import SimpleNamespace

    from app.page_routes import _dashboard_frames

    device = SimpleNamespace(id="reader", kind_of="client", transport="rest", display_name="Reader")
    devices = SimpleNamespace(all=lambda: [device])
    push = MagicMock()
    app.config["PUSH_MANAGER"] = push
    push.latest_render_for.return_value = {"page_id": "new", "digest": "b"}
    push.last_served_render_for.return_value = None
    with app.app_context():
        states, shown = _dashboard_frames(devices)
        assert not shown and states["reader"]["queued_page_id"] == "new"
        push.last_served_render_for.return_value = {"digest": "a", "page_id": "old"}
        states, shown = _dashboard_frames(devices)
        assert shown == {"old": ["Reader"]}
        assert states["reader"]["queued_page_id"] == "new"
        push.last_served_render_for.return_value = {"digest": "b"}
        states, shown = _dashboard_frames(devices)
        assert shown == {"new": ["Reader"]}
        assert states["reader"]["queued_page_id"] is None
